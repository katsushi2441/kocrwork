"""受注の台帳（SQLite）。登録したら、設定があれば基幹システムなどへ JSON を送る（webhook）。

客先のデモでは「読み取り → 人が確認・修正 → 受注登録 → 一覧・CSV・基幹へ送信」までを見せる。

台帳の分け方（config.LEDGER）:
- viewer（既定・公開デモ用）: 見る人（ブラウザの cookie）ごとに分ける。ほかの人の登録は見えない
- shared（社内で使うとき）: 全員で1つの台帳。MCP から登録した受注も同じ台帳に入る

消した受注は行を残し、消した日時と人を記録する（一覧と CSV からは外れる）。
中身まで消す（purge）と、読み取った内容と元のファイル名を空にし、いつ・誰が中身を消したかだけを残す（キャンペーンが終わった個人データを消すとき）。
送り先への送信は KOCR_WEBHOOK_TRIES 回まで送り直し、結果を台帳に残す。失敗した受注は resend() で送り直せる。
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import time

import httpx

from . import config as C

SHARED = 'shared'
_COLS = {'created_by': 'TEXT', 'deleted': 'TEXT', 'deleted_by': 'TEXT', 'hook_ok': 'INTEGER', 'purged': 'TEXT', 'purged_by': 'TEXT'}


def db():
    c = sqlite3.connect(C.DB)
    c.row_factory = sqlite3.Row
    c.execute('''CREATE TABLE IF NOT EXISTS orders(
        id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, source TEXT, profile TEXT,
        engine TEXT, llm TEXT, data TEXT, webhook TEXT, sid TEXT DEFAULT 'local')''')
    have = {r[1] for r in c.execute('PRAGMA table_info(orders)')}
    for k, t in _COLS.items():          # 前の版の台帳にも列を足す（データはそのまま）
        if k not in have:
            c.execute(f'ALTER TABLE orders ADD COLUMN {k} {t}')
    return c


def ledger(sid: str) -> str:
    """どの台帳に入れるか。shared の設定なら、見る人や MCP にかかわらず1つ。"""
    return SHARED if C.LEDGER == 'shared' else (sid or 'anon')


def _send(created: str, source: str, data: dict) -> tuple[str, int | None]:
    if not C.WEBHOOK:
        return '', None
    last = ''
    for i in range(C.WEBHOOK_TRIES):
        try:
            r = httpx.post(C.WEBHOOK, json={'created': created, 'source': source, 'order': data}, timeout=15)
            if 200 <= r.status_code < 300:
                return f'送信 {r.status_code}' + (f'（{i + 1}回目）' if i else ''), 1
            last = f'送信失敗 {r.status_code}'
        except Exception as e:
            last = f'送信失敗 {e.__class__.__name__}'
        if i + 1 < C.WEBHOOK_TRIES:
            time.sleep(min(2 ** i, 8))
    return f'{last}（{C.WEBHOOK_TRIES}回試した）', 0


def register(data: dict, source='', profile='order', engine='', llm='', sid='local', by='') -> dict:
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    hook, ok = _send(now, source, data)
    with db() as c:
        cur = c.execute('INSERT INTO orders(created,source,profile,engine,llm,data,webhook,sid,created_by,hook_ok) '
                        'VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (now, source, profile, engine, llm, json.dumps(data, ensure_ascii=False), hook, ledger(sid), by, ok))
        oid = cur.lastrowid
    return {'id': oid, 'created': now, 'webhook': hook or '外部への送信なし', 'webhook_ok': ok}


def resend(oid: int, sid='local') -> dict:
    """送り先への送信に失敗した受注を送り直す（成功していても、もう一度送る）。"""
    with db() as c:
        r = c.execute('SELECT * FROM orders WHERE id=? AND sid=? AND deleted IS NULL', (oid, ledger(sid))).fetchone()
    if not r:
        return {'ok': False, 'error': 'その受注はありません'}
    if not C.WEBHOOK:
        return {'ok': False, 'error': '送り先（KOCR_WEBHOOK）が設定されていません'}
    hook, ok = _send(r['created'], r['source'], json.loads(r['data']))
    with db() as c:
        c.execute('UPDATE orders SET webhook=?, hook_ok=? WHERE id=?', (hook, ok, oid))
    return {'ok': bool(ok), 'id': oid, 'webhook': hook}


def list_orders(limit=50, sid='local', failed_only=False) -> list[dict]:
    """台帳の受注（新しい順・消したものは外す）。limit=0 で全部。"""
    q = 'SELECT * FROM orders WHERE sid=? AND deleted IS NULL' + (' AND hook_ok=0' if failed_only else '') + ' ORDER BY id DESC'
    args: list = [ledger(sid)]
    if limit:
        q += ' LIMIT ?'; args.append(int(limit))
    with db() as c:
        rows = c.execute(q, args).fetchall()
    out = []
    for r in rows:
        d = dict(r); d['data'] = json.loads(d['data']); out.append(d)
    return out


def delete(oid: int, sid='local', by='') -> bool:
    """消す。行は残し、消した日時と人を記録する（あとで何が消えたか分かるように）。"""
    with db() as c:
        cur = c.execute('UPDATE orders SET deleted=?, deleted_by=? WHERE id=? AND sid=? AND deleted IS NULL',
                        (time.strftime('%Y-%m-%d %H:%M:%S'), by, oid, ledger(sid)))
        return cur.rowcount > 0


def purge(sid='local', by='', ids=None, profile='', before='') -> int:
    """中身まで消す。読み取った内容（data）と元のファイル名（source）を空にし、消した記録（日時・人）だけを残す。
    ids（受注IDの並び）か profile（書類の種類）の少なくとも1つで絞る。before（'YYYY-MM-DD'）を付けると、その日より前の登録だけ。
    まだ消していない受注も、消したことにしてから中身を消す。戻せない。消した件数を返す。"""
    if not ids and not profile:
        raise ValueError('ids か profile で絞ってください')
    q = 'SELECT id FROM orders WHERE sid=? AND purged IS NULL'
    args: list = [ledger(sid)]
    if ids:
        ids = [int(i) for i in ids][:10000]
        q += ' AND id IN (' + ','.join('?' * len(ids)) + ')'; args += ids
    if profile:
        q += ' AND profile=?'; args.append(profile)
    if before:
        q += ' AND created < ?'; args.append(str(before)[:10])
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    with db() as c:
        hit = [r[0] for r in c.execute(q, args).fetchall()]
        for oid in hit:
            c.execute("UPDATE orders SET data='{}', source='', purged=?, purged_by=?, "
                      "deleted=COALESCE(deleted, ?), deleted_by=COALESCE(deleted_by, ?) WHERE id=?", (now, by, now, by, oid))
    return len(hit)


def deleted_orders(sid='local', limit=200) -> list[dict]:
    with db() as c:
        rows = c.execute('SELECT id,created,profile,created_by,deleted,deleted_by,purged,purged_by,data FROM orders WHERE sid=? AND deleted IS NOT NULL '
                         'ORDER BY deleted DESC LIMIT ?', (ledger(sid), limit)).fetchall()
    return [dict(r, data=json.loads(r['data'])) for r in rows]


def to_csv_profile(profile: str, sid='local') -> str:
    """書類の種類（profiles/*.json）ごとの CSV。列はその種類の項目と明細の列（アンケートはがき・申込書など、注文書でない書類用）。
    明細の無い種類は1件を1行に、明細のある種類は明細1行を1行にする。台帳の全部（消したものを除く）のうち、その種類で登録したものだけ。"""
    from .pipeline import profiles
    p = profiles().get(profile)
    if not p:
        raise KeyError(profile)
    fs, its = p.get('fields') or [], p.get('items') or []
    b = io.StringIO()
    w = csv.writer(b)
    w.writerow(['登録ID', '登録日時'] + [f['label'] for f in fs] + [i['label'] for i in its] + ['登録した人', '送り先への送信'])
    for o in reversed(list_orders(0, sid)):
        if (o.get('profile') or 'order') != profile:
            continue
        d = o['data']
        head = [o['id'], o['created']] + [d.get(f['key']) for f in fs]
        tail = [o.get('created_by') or '', o.get('webhook') or '']
        for it in ((d.get('items') or [{}]) if its else [{}]):
            w.writerow(head + [it.get(i['key']) for i in its] + tail)
    return '\ufeff' + b.getvalue()


def to_csv(sid='local') -> str:
    """明細1行を1行にした CSV（基幹への取り込み用）。台帳の全部（消したものを除く）。"""
    b = io.StringIO()
    w = csv.writer(b)
    w.writerow(['受注ID', '登録日時', '注文番号', '注文日', '発注者', '担当', '納品先', '希望納期',
                '品番', '品名', '数量', '単位', '単価', '金額', '合計', '登録した人', '送り先への送信'])
    for o in reversed(list_orders(0, sid)):
        d = o['data']
        items = d.get('items') or [{}]
        for it in items:
            w.writerow([o['id'], o['created'], d.get('order_no'), d.get('order_date'), d.get('buyer_company'),
                        d.get('buyer_person'), d.get('ship_to'), d.get('due_date'),
                        it.get('code'), it.get('name'), it.get('qty'), it.get('unit'), it.get('price'),
                        it.get('amount'), d.get('total'), o.get('created_by') or '', o.get('webhook') or ''])
    return '﻿' + b.getvalue()   # Excel で文字化けしないよう BOM 付き
