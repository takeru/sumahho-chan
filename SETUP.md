# 楽天ハンド（P710）エージェント化 初日セットアップ

頭脳は Claude API 中心（2026-11-18 決定）。ローカルLLMは後の実験枠。

## 0. 実機の確認（5分）
- 設定 → デバイス情報：Androidバージョンをメモ
- バッテリーの膨張がないか目視（背面が浮いていたら常時給電は中止して相談）
- Wi-Fi に接続、充電しながら作業

## 1. Termux を入れる（Play ストア版は古いので使わない）
- ブラウザで F-Droid（https://f-droid.org）を開き、F-Droid アプリをインストール
  （提供元不明アプリの許可が要る）
- F-Droid から **Termux** と **Termux:API**、ついでに **Termux:Boot**（フェーズ2で使う）を入れる
  ※ Termux 本体とアドオンは同じ配布元（F-Droid）で揃えること。混ぜると動かない
  ※ Termux の導入時に Play プロテクトの確認が出ることがある。内容を読んで判断する（2026-11-29 の実機では一度拒否された）

## 2. Termux の初期設定
Termux を開いて順に実行：
```
pkg update
pkg install python termux-api
termux-setup-storage
```
※ `termux-speech-to-text` は確認に使わない。Termux:API 0.53.0 の音声認識は言語が英語（en-US）に固定されていて、
  日本語は聞き取れない（2026-11-29 に実機とソースで確認）。聞き取りは Chrome の顔ページが受け持つ（下の 3 と 4）
```
termux-tts-speak "テストです"
```
→ 声が出ればTTS OK（日本語の声が出ない場合は、設定 → 言語と入力 → テキスト読み上げ で日本語音声を有効化）

## 3. エージェント本体を入れる
- リポジトリの `agent/` にある agent.py・face.html・keys.sh を、端末の同じフォルダに持ってくる（USB転送、または自宅LAN/Tailscale経由のコピー）
- APIキーは**端末上でのみ**入力する（チャットやメモに貼らない）。`keys.sh` は、入力した文字を画面に出さずに環境変数へ入れる：
```
. ./keys.sh save     # 使うサービスのキーだけ入力（ほかは Enter で飛ばす）。ホームのファイルに自分だけ読める形で保存される
python agent.py
```
  次回からは `. ./keys.sh load` で読み込める。保存したくなければ `. ./keys.sh`（そのシェルの中だけ）。bash か zsh で読み込むこと（Termux の既定は bash）。
  `export ANTHROPIC_API_KEY=…` と直接打ってもよいが、キーが画面と履歴に残る
- Chrome で http://127.0.0.1:8765/ を開く → 顔をタップ → 話す → Claude が短く返事して読み上げ、まで一周したら MVP 完了
  （初回は Chrome がマイクの許可を求める。聞き取りにはネット接続が要る）

### 顔を出して使う
- Chrome で http://127.0.0.1:8765/ を開くと顔が出る。**顔をタップすると聞き取りが始まる**。
  話し終わると自動で止まる。もう一度タップしても止められる。返事の最中のタップは受け付けない
- 顔のページは前面に出したままにする。Chrome が背面に回ったり画面が消えたりすると、ページが止まって首も動かない
  （ページ側で画面を点けたままにしているが、省電力モードでは効かないことがある）
- 「首とつなぐ (BLE)」で機器を探すには、Android の位置情報をオンにして Chrome に許可する（Android 10 で確認）
- agent.py は Termux を背面に回しても動く。長時間動かすなら、Termux で `termux-wake-lock` を実行しておく

## 4. 耳と頭脳を差し替える
何も設定しなければ、耳は Chrome の音声認識（顔ページ）、頭脳は Claude API。環境変数で替えられる。
キーやトークンは、どれも**端末上でのみ**入力する。

### 頭脳（`AGENT_BRAIN`）
| 値 | つなぐ先 | 必要な環境変数 | 既定のモデル |
|---|---|---|---|
| `claude`（既定） | Claude API | `ANTHROPIC_API_KEY` | `claude-haiku-4-5` |
| `sakura` | さくらの AI Engine | `SAKURA_AI_TOKEN` | `gpt-oss-120b` |
| `local` | OpenAI 互換のサーバ（Ollama など） | `AGENT_MODEL`（必須） | なし |

```
export AGENT_BRAIN=sakura
export SAKURA_AI_TOKEN=（コントロールパネルで発行したアカウントトークン）
python agent.py
```
- `AGENT_MODEL` でモデルを替えられる（例：`preview/Qwen3.6-35B-A3B`）
- `AGENT_MAX_TOKENS` で返事の長さの上限を替えられる（既定は claude / local が 300、sakura が 1000）
- `AGENT_BRAIN_EXTRA` にリクエストへ足す指定を JSON で書ける。モデルごとに使える指定が違うので、`AGENT_MODEL` と組で指定する：
```
export AGENT_MODEL=preview/Qwen3.6-35B-A3B
export AGENT_BRAIN_EXTRA='{"reasoning_effort": "none"}'
```
- `gpt-oss-120b` は考える過程（reasoning）を止められず（`"none"` を送るとエラー）、その分も上限に数えられる。
  既定では `reasoning_effort: "low"` を送る。`AGENT_MODEL` で替えたときは送らない（モデルによってはエラーになるため）
- `local` の接続先は既定で `http://127.0.0.1:11434/v1/chat/completions`（その端末自身）。
  PC で動かしているサーバにつなぐなら `AGENT_BRAIN_URL=http://（PCのアドレス）:11434/v1/chat/completions`

### 耳（`AGENT_EAR`）
| 値 | 聞き取りの方法 | 必要なもの |
|---|---|---|
| `browser`（既定） | 顔ページが Chrome の音声認識（日本語）で聞き取る。顔のタップで開始 | 顔ページを前面に、マイクの許可、ネット接続 |
| `android` | Termux:API の音声認識。**英語固定で日本語は聞き取れない**。Enter か顔のタップで開始 | Termux:API |
| `amivoice` | 録音して AmiVoice API に送る。Enter か顔のタップで録音開始、もう一度で終了 | `AMIVOICE_APPKEY`、Android 10 以上 |
| `keyboard` | 文字で入力 | なし（PC でも動く） |

```
export AGENT_EAR=amivoice
export AMIVOICE_APPKEY=（マイページの接続情報にある APPKEY）
python agent.py
```
- `AMIVOICE_ENGINE` で音声認識エンジンを替えられる（既定は `-a-general`）
- `AMIVOICE_WORDS` で単語登録を替えられる。書式は `表記 読み|表記 読み`（既定は `スマッホチャン すまっほちゃん`）
- 音声はログ保存なしの接続先に送っている
- 録音は 30 秒で自動的に止まり、そのまま認識に進む

### PC で頭脳だけ試す
Termux が無くても、文字入力・表示だけで会話ループを動かせる（リポジトリのルートで実行）。
```
AGENT_EAR=keyboard AGENT_BRAIN=sakura python3 agent/agent.py
```
- 顔サーバのポート（既定 8765）がほかで使われているときは `AGENT_PORT=18765` のように替える。
  顔ページのアドレスは、起動時に表示される「顔UI: http://127.0.0.1:…」のものを開く

### API キーなしで経路だけ確かめる
`tools/fake_brain.py` は、何を言っても同じ返事を返す確認用の頭脳。聞く → 返事 → 首、の流れだけを見たいときに使う。
```
python3 tools/fake_brain.py                                   # PC で起動（127.0.0.1:11434）
adb reverse tcp:11434 tcp:11434                               # スマホの 11434 番を PC につなぐ（USB デバッグが有効なとき）
# スマホの Termux で（前の手順で export した耳や接続先が残っていても、この経路になるように全部指定する）
AGENT_EAR=browser AGENT_BRAIN=local AGENT_MODEL=test \
  AGENT_BRAIN_URL=http://127.0.0.1:11434/v1/chat/completions python agent.py
```

## 5. 速さを測る
`AGENT_LOG` にファイルの場所を指定すると、1 往復ごとに各段の所要時間を 1 行の JSON で追記する。発話と返事の本文は書かない（`AGENT_LOG_TEXT=1` のときだけ書く）。
```
AGENT_LOG=turns.jsonl AGENT_CASE=baseline python agent.py
```
- `AGENT_CASE` は、あとで見分けるための実験ラベル（例：`baseline`、`stream`）。集計は (ラベル, 耳, 頭脳, モデル, 読み上げ) の組ごとに分かれる
- 端末にも毎往復 1 行出る：`(聞き取り結果まで 0.3s / 考える 1.9s / 読み上げ要求まで 2.2s)`
- 測っている区間と、その限界：
  - 「話し終わり」は、Chrome が話し終わりを**通知**した時刻。実際に声が止まった時刻より遅れる。耳が `browser` のときだけ取れる
  - 「読み上げ要求」は、読み上げコマンドを呼んだ時刻。実際に音が出始めた時刻ではない
  - 取れなかった区間は記録しない（0 で埋めたり、別の起点で代用したりしない）
- PC に取り出して表にする（USB デバッグが有効なとき）：
```
adb forward tcp:18765 tcp:8765
# agent.py は自分のアドレス宛ての要求だけ受けるので、Host を合わせる。-f は、拒否されたときにエラーページを保存しないため
curl -fsS -H 'Host: 127.0.0.1:8765' http://127.0.0.1:18765/log > turns.jsonl      # その起動で書いた行だけが返る
python3 tools/latency_report.py turns.jsonl            # 構成ごとの中央値 / 90 パーセンタイルの表 (Markdown)
```

## 6. うまくいかないとき
- 音声認識が空振りする：静かな場所で、端末から30cmくらいで話す。顔ページの下に「音声認識: not-allowed」と出たら Chrome のマイクの許可、
  「network」と出たらネット接続を確認
- TTSが英語になる：テキスト読み上げの優先エンジンと言語を日本語に
- APIエラー：キーの綴りと、端末の日時設定（自動）が合っているか確認
- `HTTP 429`：利用枠かレート制限。さくらの無償枠は月 3,000 リクエストで、枠内でも混雑時に返ることがある。数分待つか、コントロールパネルの「利用量」を確認
- 「本文が空」と出る：考える過程だけで上限を使い切っている可能性がある。`AGENT_MAX_TOKENS` を増やして試す
- `AmiVoice エラー +`：音声の形式が合っていない。Android 10 未満では録音が別の形式になり、AmiVoice が受け付けない
- `AmiVoice エラー -`：APPKEY かエンジン名の誤り
- 「首とつなぐ」で機器が出ない：位置情報がオフだと探せない。首の電源と、ほかの端末が首につなぎっぱなしでないかも確認
- 顔をタップしても反応しない：顔のページを agent.py が配っているか（起動時に表示された「顔UI」のアドレスか。既定は `127.0.0.1:8765`）を確認

## 次のフェーズ（別途）
- 顔UI（単一HTML）＋キオスク常駐、Termux:Boot で起動時オートスタート
- 定時で自分から話しかける（朝の挨拶など）
