"""台帳・ログイン・送り直し・読み取りの上限の試験（2026-12-27）。OCR や生成AI は動かさない。

  .venv/bin/python tests/test_ledger.py
"""
import base64
import importlib
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
N = 0


def ok(cond, msg):
    global N
    if not cond:
        raise SystemExit('NG: ' + msg)
    N += 1


def load(**env):
    """環境変数を変えて config・store・app を読み直す。"""
    for k in [k for k in os.environ if k.startswith('KOCR_')]:
        del os.environ[k]
    os.environ['KOCR_DB'] = tempfile.mktemp(suffix='.sqlite')
    os.environ.update(env)
    import kocrwork.config as C
    importlib.reload(C)
    import kocrwork.store as S
    importlib.reload(S)
    return C, S


ORDER = {'order_no': 'A-1', 'buyer_company': '架空商事', 'items': [{'code': 'X1', 'qty': '2'}]}

# 1. 既定（viewer）: 見る人ごとに分かれる・MCP は別
C, S = load()
ok(C.LEDGER == 'viewer' and C.RATE_PER_HOUR == 30, '既定の設定')
a = S.register(ORDER, sid='aaa'); S.register(ORDER, sid='bbb'); S.register(ORDER, sid='mcp', by='AI（MCP）')
ok(len(S.list_orders(50, 'aaa')) == 1 and len(S.list_orders(50, 'mcp')) == 1, '既定は見る人ごとに分かれる')

# 2. shared: 画面と MCP が同じ台帳
C, S = load(KOCR_LEDGER='shared')
S.register(ORDER, sid='aaa', by='佐藤'); S.register(ORDER, sid='mcp', by='AI（MCP）')
rows = S.list_orders(50, 'zzz')
ok(len(rows) == 2, 'shared は全員で1つの台帳')
ok({r['created_by'] for r in rows} == {'佐藤', 'AI（MCP）'}, '登録した人が残る')

# 3. 消すと行は残り、日時と人が記録される
oid = rows[0]['id']
ok(S.delete(oid, 'x', by='鈴木') is True, '消せる')
ok(len(S.list_orders(50, 'x')) == 1, '一覧から外れる')
d = S.deleted_orders('x')
ok(len(d) == 1 and d[0]['deleted_by'] == '鈴木' and d[0]['deleted'], '消した記録が残る')
ok(S.delete(oid, 'x') is False, '二度は消えない')
ok('鈴木' not in S.to_csv('x') and S.to_csv('x').count('A-1') == 1, 'CSV は消したものを除く')

# 4. CSV は全部（1000件で切らない）・limit=0 は全部
C, S = load(KOCR_LEDGER='shared')
for i in range(1005):
    with S.db() as c:
        c.execute("INSERT INTO orders(created,source,profile,engine,llm,data,webhook,sid) VALUES('t','','order','','','{\"order_no\":\"N\"}','','shared')")
ok(len(S.list_orders(0, 'x')) == 1005, 'limit=0 で全部')
ok(S.to_csv('x').count('\nN') == 0 and S.to_csv('x').count(',N,') == 1005, 'CSV に1005件')

# 5. 送り先: 失敗したら送り直し、記録が残る・resend
C, S = load(KOCR_LEDGER='shared', KOCR_WEBHOOK='http://example.invalid/hook', KOCR_WEBHOOK_TRIES='3')
calls = []


class R:
    def __init__(self, code): self.status_code = code


def fake_fail(url, json=None, timeout=0):
    calls.append(1); raise OSError('down')


S.httpx.post = fake_fail
S.time.sleep = lambda s: None
r = S.register(ORDER, sid='a')
ok(len(calls) == 3 and r['webhook_ok'] == 0 and '3回' in r['webhook'], '3回試して失敗を記録')
ok(len(S.list_orders(50, 'a', failed_only=True)) == 1, '失敗した受注を拾える')
seq = [500, 200]
S.httpx.post = lambda url, json=None, timeout=0: R(seq.pop(0))
rr = S.resend(r['id'], 'a')
ok(rr['ok'] and '2回目' in rr['webhook'], '送り直しで成功（500 のあと 200）')
ok(len(S.list_orders(50, 'a', failed_only=True)) == 0, '成功したら失敗の一覧から外れる')

# 6. 画面と API: ログイン・上限の設定
from fastapi.testclient import TestClient

C, S = load(KOCR_USERS='sato:pw1,suzuki:pw2', KOCR_LEDGER='shared', KOCR_RATE_PER_HOUR='0')
import kocrwork.app as A
importlib.reload(A)
cl = TestClient(A.app)
ok(cl.get('/api/orders').status_code == 401, 'ログインしないと 401')
bad = {'Authorization': 'Basic ' + base64.b64encode(b'sato:xx').decode()}
ok(cl.get('/api/orders', headers=bad).status_code == 401, 'パスワード違いは 401')
h = {'Authorization': 'Basic ' + base64.b64encode(b'sato:pw1').decode()}
j = cl.post('/api/orders', json={'data': ORDER}, headers=h).json()
ok(j['id'] > 0, 'ログインして登録できる')
lst = cl.get('/api/orders', headers=h).json()
ok(lst['orders'][0]['created_by'] == 'sato' and lst['ledger'] == 'shared', '登録した人が sato')
h2 = {'Authorization': 'Basic ' + base64.b64encode(b'suzuki:pw2').decode()}
ok(cl.delete(f"/api/orders/{j['id']}", headers=h2).json()['ok'], '別の人が消せる')
ok(cl.get('/api/orders/deleted', headers=h2).json()['orders'][0]['deleted_by'] == 'suzuki', '消した人が suzuki')
ok(C.RATE_PER_HOUR == 0, '上限なしの設定が読める')

C, S = load()
importlib.reload(A)
cl = TestClient(A.app)
ok(cl.get('/api/orders').status_code == 200, '既定はログインなし（公開デモ）')
# 7. 書類の種類ごとの CSV（アンケートはがきなど注文書でない書類・2026-12-27）
C, S = load(KOCR_LEDGER='shared')
S.register({'receipt_no': 'R-1', 'name': '架空 太郎', 'q1': '5', 'q3': 'とても良い', 'items': []}, profile='enquete_hagaki', sid='a', by='佐藤')
S.register(ORDER, sid='a')
csv_e = S.to_csv_profile('enquete_hagaki', 'a')
head = csv_e.lstrip('\ufeff').splitlines()[0]
ok(head.startswith('登録ID,登録日時,受付番号') and '設問1（満足度）' in head and head.endswith('登録した人,送り先への送信'), 'アンケートの項目が列になる')
ok(csv_e.count('R-1') == 1 and 'A-1' not in csv_e and '佐藤' in csv_e, 'その種類で登録したものだけ')
ok('A-1' in S.to_csv('a'), '既定の CSV は注文書の形のまま')
try:
    S.to_csv_profile('nai', 'a'); ok(False, '無い種類')
except KeyError:
    ok(True, '無い種類は KeyError')
importlib.reload(A)
cl = TestClient(A.app)
r = cl.get('/api/orders.csv?profile=enquete_hagaki')
ok(r.status_code == 200 and 'kocrwork-enquete_hagaki.csv' in r.headers['content-disposition'] and 'R-1' in r.text, 'API で種類ごとの CSV')
ok(cl.get('/api/orders.csv?profile=../x').status_code == 404, '無い種類は 404')
m = {p['key']: p['csv'] for p in cl.get('/api/meta').json()['profiles']}
ok(m['order'] == 'api/orders.csv' and m['fax_hand'] == 'api/orders.csv' and m['enquete_hagaki'] == 'api/orders.csv?profile=enquete_hagaki', '画面の CSV のリンクが種類に合う')
# 8. 中身まで消す（キャンペーンが終わった個人データ・2026-12-27）
C, S = load(KOCR_LEDGER='shared')
e1 = S.register({'name': '架空 花子', 'address': '架空県1-2', 'items': []}, profile='enquete_hagaki', source='hagaki1.png', sid='a', by='佐藤')
e2 = S.register({'name': '架空 次郎', 'items': []}, profile='enquete_hagaki', sid='a')
o1 = S.register(ORDER, sid='a')
try:
    S.purge('a'); ok(False, '絞らずに消せてはいけない')
except ValueError:
    ok(True, '絞らないと消さない')
ok(S.purge('a', by='鈴木', profile='enquete_hagaki') == 2, '種類で絞って中身を消す')
ok('架空' not in S.to_csv_profile('enquete_hagaki', 'a') and len(S.list_orders(0, 'a')) == 1, '一覧と CSV から外れる')
d = {r['id']: r for r in S.deleted_orders('a')}
ok(d[e1['id']]['data'] == {} and d[e1['id']]['purged_by'] == '鈴木' and d[e1['id']]['deleted_by'] == '鈴木', '中身は空・消した人が残る')
with S.db() as c:
    ok(c.execute('SELECT source FROM orders WHERE id=?', (e1['id'],)).fetchone()[0] == '', '元のファイル名も消える')
ok(S.purge('a', profile='enquete_hagaki') == 0, '二度は数えない')
ok(S.purge('a', ids=[o1['id']], before='2000-01-01') == 0, 'before より新しいものは消さない')
importlib.reload(A)
cl = TestClient(A.app)
ok(cl.post('/api/orders/purge', json={}).status_code == 400, 'API: 絞らないと 400')
ok(cl.post('/api/orders/purge', json={'profile': 'nai'}).status_code == 404, 'API: 無い種類は 404')
ok(cl.post('/api/orders/purge', json={'ids': [o1['id']]}).json()['purged'] == 1, 'API: ID で中身を消す')

# 9. MCP の登録に書類の種類を渡せる
import kocrwork.mcp_server as M
importlib.reload(M)
r = M.register_order({'name': '架空', 'items': []}, profile='enquete_hagaki')
ok(r.get('id') and 'R' not in str(r.get('error', '')), 'MCP: アンケートはがきとして登録')
ok([o for o in S.list_orders(0, 'x') if o['id'] == r['id']][0]['profile'] == 'enquete_hagaki', 'MCP: 種類が残る')
ok('error' in M.register_order({'items': []}, profile='../nai'), 'MCP: 無い種類は登録しない')
print(f'OK（{N} 件）')
