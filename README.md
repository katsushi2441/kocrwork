# Kurage OCR Work（kocrwork）

客先で OCR（AI-OCR）のデモを即興で組むためのフレームワーク。
OCR エンジンと生成AIの使い方を切り替えて、同じ書類を読み比べ、項目を取り出して受注登録まで見せられる。
画面・HTTP API・MCP（AI エージェント）・コマンドが、すべて同じ処理（`kocrwork/pipeline.py`）を通る。

公開デモ: https://proto.exbridge.jp/kocrwork.php/

## 切り替えられるもの

| 何を | 選択肢 | どこで |
|---|---|---|
| OCR エンジン | `tesseract` / `ocrmypdf`（Tesseract＋OCRmyPDF） / `paddleocr` / `docling` / `llm-vision`（生成AIで直接読む） / `mineru`（追加の部品） | 画面・API の `engines` |
| 生成AIの使い方 | `none`（使わない・規則で拾う） / `text`（OCR の文字から項目に） / `vision`（画像を直接見て項目に） | 画面・API の `llm` |
| 生成AIの置き場所 | ローカルの Ollama（既定 gemma4） / OpenAI 互換 API | `.env` の `KOCR_LLM_KIND` ほか |
| 取り出す項目 | `profiles/*.json`（注文書・手書きFAX・アンケートはがきの見本・全文だけ） | ファイルを1つ足す |
| 受注の送り先 | 台帳（SQLite）＋CSV／`KOCR_WEBHOOK` に JSON を POST | `.env` |

## 見本での実測（正解との一致率・2026-10-03）

| 書類 | 読み方 | 一致 |
|---|---|---:|
| 印刷の注文書 | PaddleOCR＋規則（AIなし） | 100% |
| 文字の層がある PDF | Docling＋規則 | 100% |
| スキャンした PDF | Tesseract＋OCRmyPDF＋規則 | 81〜86% |
| 手書きで記入した FAX | PaddleOCR＋規則 | 33% |
| 〃 | PaddleOCR＋生成AI（文字から） | 73% |
| 〃 | PaddleOCR＋生成AI（画像を見て） | 93〜97% |

見本は `samples/make_samples.py` で作る（会社名・品目は架空）。**手書きは手書き風フォント（Yomogi・SIL OFL）で作ったもので、本物の手書きではない。**
客先では、その会社の本物の FAX で試して数字を出し直す。速さは CPU 16コアで PaddleOCR 1ページ約20秒（初回はモデルの読み込みで+20秒）。

## 客先で組み替える手順

1. **書類の種類を足す**: `profiles/order.json` をコピーして `profiles/invoice.json` などにし、`fields`（見出しの語 `rule` つき）と `items`（明細の列）を書き換える。画面の入力欄・生成AIへの指示・規則での拾い方がすべて変わる。`extends` で既存の設定を引き継げる。注文書と項目が違う種類（アンケートはがき・申込書など）は、`api/orders.csv?profile=<key>` でその種類の項目を列にした CSV を書き出せる（画面の「CSVで書き出す」も、選んでいる種類に合わせて切り替わる）。見本は `profiles/enquete_hagaki.json`。画面のボタンや一覧の言葉は「受注」のままなので、言葉を変えるのはカスタマイズ。
2. **合う読み方を探す**: 画面で「全部で読み比べる」を押し、生成AIの使い方を3通り試す。客先の書類の正解を `samples/truth.json` の形で用意すれば一致率も出る。
3. **既定を決める**: プロファイルの `default_engine` / `default_llm` に書く。
4. **受注の送り先をつなぐ**: `.env` に `KOCR_WEBHOOK=https://…` を書くと、登録のたびに `{"created","source","order"}` を POST する。基幹や kintone へは、この JSON を受ける中継を1本書く。送れなかったときは `KOCR_WEBHOOK_TRIES`（既定 3）回まで間をあけて送り直し、結果を台帳に残す。失敗した受注は一覧の「送り直す」か `POST api/orders/{id}/resend` で送り直せる。

## 社内で使うときの設定（2026-12-27）

公開デモの既定のままだと、台帳は見る人（ブラウザ）ごとに分かれ、ログインも無い。社内で受注の仕事に使うときは `.env` に次を書く。

| 設定 | 意味 |
|---|---|
| `KOCR_LEDGER=shared` | 台帳を全員で1つにする（既定 `viewer`＝見る人ごと）。MCP から登録した受注も同じ台帳に入る |
| `KOCR_USERS=sato:パスワード,suzuki:パスワード` | 画面と API の全部に Basic 認証を付ける。誰が登録したか・消したかが台帳と CSV に残る。必ず HTTPS の内側で使う |
| `KOCR_RATE_PER_HOUR=0` | 読み取りの回数の上限（同じ IP から1時間に。既定 30・0 で上限なし） |
| `KOCR_WEBHOOK_TRIES=3` | 送り先へ送る回数 |

一覧の「消す」は行を消さず、消した日時と人を残す（`GET api/orders/deleted` で見られる）。CSV は台帳の全部（消したものを除く）で、最後の2列が「登録した人」「送り先への送信」。

## エンジンを足す

`kocrwork/engines.py` に `Engine` を継承したクラスを書いて `ENGINES` に1行足す。`read()` は `OcrResult(text, lines, markdown, files)` を返す。画面・API・MCP に自動で出る。

## 起動

```bash
python3 -m venv --system-site-packages .venv      # PaddleOCR を共有するなら system-site-packages
.venv/bin/pip install docling ocrmypdf pypdfium2 reportlab mcp python-multipart httpx "fastapi>=0.120" uvicorn paddleocr paddlepaddle
.venv/bin/python samples/make_samples.py
.venv/bin/python -m uvicorn kocrwork.app:app --port 18348      # 画面 http://localhost:18348/
.venv/bin/python -m kocrwork samples/order_fax_hand.png --engine paddleocr --llm vision   # コマンド
```

- Tesseract の日本語（`jpn` `jpn_vert`）は `tessdata/` に置く（`KOCR_TESSDATA` で変更可）。
- 生成AIは既定で `http://localhost:11434`（Ollama）の `gemma4:12b-it-qat`（`KOCR_OLLAMA_URL` / `KOCR_TEXT_MODEL` / `KOCR_VISION_MODEL`）。gemma4 は思考型なので `think:false` を付けて呼んでいる。
- PaddleOCR は CPU で動かす（Paddle 3.3 の oneDNN は落ちるので切っている）。

## MCP（AI エージェントから使う）

```json
{"mcpServers":{"kocrwork":{"command":"/path/to/kocrwork/.venv/bin/python","args":["-m","kocrwork.mcp_server"]}}}
```

道具: `list_engines` / `read_document(path, engine, llm, profile)` / `register_order(data, profile)`（profile は書類の種類。アンケートはがきなら `enquete_hagaki`） / `list_orders` / `resend_order(order_id)`。登録した人は「AI（MCP）」と残る。`KOCR_LEDGER=shared` なら画面と同じ台帳

## HTTP API

- `GET api/meta` … エンジン・生成AIの使い方・書類の種類・見本
- `POST api/upload`（multipart `file`）→ `{src}`
- `POST api/run {src, engines[], llm, profile}` → `{job}` → `GET api/job/{job}`（読み取りは時間がかかるので非同期）
- `POST api/orders {data}` / `GET api/orders?limit=50&failed=0` / `GET api/orders.csv`（`?profile=<key>` でその種類の項目を列に） / `DELETE api/orders/{id}`（一覧から外す・記録は残る） / `GET api/orders/deleted` / `POST api/orders/purge {ids:[…] か profile, before:'YYYY-MM-DD'}`（中身まで消す・戻せない。読み取った内容と元のファイル名を空にし、いつ・誰が消したかだけ残す。キャンペーンが終わった個人データを消すとき） / `POST api/orders/{id}/resend`
- 既定（`KOCR_LEDGER=viewer`）では、受注の台帳は見る人（cookie）ごとに分かれる。公開デモで他人の登録は見えない。社内で使うときは上の「社内で使うときの設定」。上げたファイルは24時間で消える。
- 試験: `.venv/bin/python tests/test_ledger.py`（台帳・ログイン・送り直し・上限。OCR は動かさない）

## ライセンス

本体は MIT。同梱・利用している部品: PaddleOCR（Apache-2.0）・Tesseract（Apache-2.0）・OCRmyPDF（MPL-2.0）・Docling（MIT）・pypdfium2（Apache-2.0 / BSD-3-Clause・PDFを画像に）・reportlab（BSD・見本のPDFを作る）・フォント Yomogi / Zen Kurenaido（SIL OFL）。
**MinerU は同梱しない**（一定規模以上の会社には別の商用ライセンスが要る）。使う場合は利用者が自分で入れる。
PyMuPDF（AGPL-3.0／有償の商用ライセンス）は 2026-11-25 に外した。PDF→画像は pypdfium2、見本PDFの作成は reportlab。AGPL の部品を足さないこと。

株式会社エクスブリッジ（名古屋市） https://exbridge.jp/
