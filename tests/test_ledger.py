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
print(f'OK（{N} 件）')
