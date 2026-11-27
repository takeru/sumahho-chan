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

## 2. Termux の初期設定
Termux を開いて順に実行：
```
pkg update
pkg install python termux-api
termux-setup-storage
```
マイク許可の確認：
```
termux-speech-to-text
```
→ 何か話して、文字が返れば音声認識OK。
```
termux-tts-speak "テストです"
```
→ 声が出ればTTS OK（日本語の声が出ない場合は、設定 → 言語と入力 → テキスト読み上げ で日本語音声を有効化）

## 3. エージェント本体を入れる
- agent.py を端末に持ってくる（USB転送、または自宅LAN/Tailscale経由のコピー）
- APIキーは**端末上でのみ**入力する（チャットやメモに貼らない）：
```
export ANTHROPIC_API_KEY=（自分のキー）
python agent.py
```
- Enter → 話す → Claude が短く返事して読み上げ、まで一周したら MVP 完了

## 4. 耳と頭脳を差し替える
何も設定しなければ、耳は Android の音声認識、頭脳は Claude API のまま。環境変数で替えられる。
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
| `android`（既定） | Android の音声認識。話し終わりは自動で検出 | Termux:API |
| `amivoice` | 録音して AmiVoice API に送る。Enter で録音開始、もう一度 Enter で終了 | `AMIVOICE_APPKEY`、Android 10 以上 |
| `keyboard` | 文字で入力 | なし（PC でも動く） |

```
export AGENT_EAR=amivoice
export AMIVOICE_APPKEY=（マイページの接続情報にある APPKEY）
python agent.py
```
- `AMIVOICE_ENGINE` で音声認識エンジンを替えられる（既定は `-a-general`）
- `AMIVOICE_WORDS` で単語登録を替えられる。書式は `表記 読み|表記 読み`（既定は `スマッホチャン すまっほちゃん`）
- 音声はログ保存なしの接続先に送っている
- 録音は 30 秒で自動的に止まるが、認識に進むには Enter が要る

### PC で頭脳だけ試す
Termux が無くても、文字入力・表示だけで会話ループを動かせる。
```
AGENT_EAR=keyboard AGENT_BRAIN=sakura python agent.py
```

## 5. うまくいかないとき
- 音声認識が空振りする：静かな場所で、端末から30cmくらいで話す。Googleアプリの音声入力が有効か確認
- TTSが英語になる：テキスト読み上げの優先エンジンと言語を日本語に
- APIエラー：キーの綴りと、端末の日時設定（自動）が合っているか確認
- `HTTP 429`：利用枠かレート制限。さくらの無償枠は月 3,000 リクエストで、枠内でも混雑時に返ることがある。数分待つか、コントロールパネルの「利用量」を確認
- 「本文が空」と出る：考える過程だけで上限を使い切っている可能性がある。`AGENT_MAX_TOKENS` を増やして試す
- `AmiVoice エラー +`：音声の形式が合っていない。Android 10 未満では録音が別の形式になり、AmiVoice が受け付けない
- `AmiVoice エラー -`：APPKEY かエンジン名の誤り

## 次のフェーズ（別途）
- 顔UI（単一HTML）＋キオスク常駐、Termux:Boot で起動時オートスタート
- 定時で自分から話しかける（朝の挨拶など）
