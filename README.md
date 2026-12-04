# スマッホチャン (sumahho-chan)

楽天ハンド (Rakuten Hand P710) を頭脳と顔にした、机の上に住む小さなAIエージェント。
首はパン・チルトだけの2軸で、AIから BLE 経由で向きを命令できる。

**開発日記 (GitHub Pages)**: https://takeru.github.io/sumahho-chan/
（機構シミュレーターもそこで動かせます）

## 構成

- **頭脳**: 楽天ハンド (P710) + Termux + Python (`agent/agent.py`)
  - 聞く: Chrome の音声認識 (顔ページ) / 考える: Claude API / 話す: Android TTS
  - 聞く・考えるは環境変数で差し替えられる (AmiVoice、さくらの AI Engine、手元の OpenAI 互換サーバ)
  - 顔は単一HTMLのフルスクリーンUI (`agent/face.html`)。顔のタップで話しかけ、意図キュー経由で首と連動
- **首**: ATOM Lite / ATOM Matrix + サーボ×2 (パン: SG90 / チルト: MG90S)。サーボは ATOM のピンから直接動かすか、ATOMIC Motion Base v1.2 経由 (ビルド時の設定で選ぶ)
  - ファームウェア `neck/neck-atom/neck-atom.ino` は BLE UART ペリフェラル (名前: HandAgent-Neck)
- **土台**: Ø104 の円形ベースにスタックとパンサーボを内蔵 (全高 約202mm)

## どこに何があるか

| 場所 | 中身 |
|---|---|
| `agent/` | スマホで動かすソフト。`agent.py`（会話ループ）と `face.html`（顔）の 2 ファイルを端末の同じフォルダに置けば動く |
| `neck/` | 首のファームウェア（ATOM 用の Arduino スケッチ） |
| `tests/` | `agent.py` のテスト（偽の HTTP サーバと偽の Termux コマンドを使うので、PC だけで動く） |
| `tools/` | 確認用の道具。`fake_brain.py` は決まった返事を返す頭脳で、API キーなしで経路を確かめられる。`latency_report.py` は往復ごとの所要時間のログを構成ごとの表にまとめる。`neck_serial.py` は PC から USB シリアルで首にコマンドを送る（スマホなしでのサーボの動作確認用） |
| ルート直下と `cad/` | 機構の設計（`params.json`、`build.py`、`check_assembly.py`、シミュレーターなど。下の CAD の節） |
| `docs/` | 開発日記（GitHub Pages） |

```sh
python3 -m unittest discover -s tests                                # agent.py のテスト
arduino-cli compile --fqbn esp32:esp32:m5stack_atom neck/neck-atom   # 首のファームウェアのコンパイル確認
```

## ドキュメント

- `SETUP.md` — 端末のセットアップ手順 (Termux 導入から初回会話まで)
- `NECK.md` — 首の配線・BLE プロトコル・コマンド
- `MECHANISM.md` — 機構設計 (寸法・トルク計算・干渉チェック)
- `mechanism.svg` — 機構図
- `simulator.html` — 機構シミュレーター (依存なし単一HTML、ブラウザでそのまま開ける)

## CAD

寸法の正本は `params.json`。`build.py` を実行すると、CAD の JSON と STL・
シミュレーター・部品表・MECHANISM.md の主要寸法表・機構図が全部生成され、最後に組立チェックが走る。
寸法を変えるときは `params.json` だけを直して再実行する（生成物を手で直さない）。

```sh
python3 build.py              # 生成 + 組立チェック
python3 build.py --no-check   # 生成だけ
python3 check_assembly.py     # 組立チェックだけ
```

[SolidCraft](https://github.com/tangency-labs/solidcraft) の CLI（`solidcraft-cli` 0.44.1 で確認）が必要。
PATH にあればそれを使い、別の場所なら環境変数 `SOLIDCRAFT` で指定する。

- `cad/fit-gauge-servo.json` — サーボポケットのクリアランス確認ゲージ（生成物）
- `cad/parts/*.json` — 印刷部品 8 点：土台シェル / 底板 / パンデッキ / 頬板 (右・左) / 背面ボックス / 裏蓋 / 中空ピン（生成物）
- `check_assembly.py` — 部品と購入品のダミーを組立位置に並べ、干渉・隙間・ネジやサーボの通り道・浮いた塊を確認する（MECHANISM.md §8）

STL と `.sc` は `build.py` が `cad/` に出力する（生成物なのでリポジトリには含めていない）。プレビュー画像は:

```sh
solidcraft-cli snapshot cad/parts/base-shell.json --out base-shell.png --view iso
```

サーボ寸法は実在モデルの測定に基づく (出典: Printables の SG90 モデル、
GitHub `ledalert/cadmodel-sg90`)。第三者のモデルファイル自体は再配布しないため
`cad/servo/` は含めていない。

## 状態

設計・シミュレーター・CAD モデルまで完了。

- **実機で確認済み** (2026-11-29、Rakuten Hand P710 / Android 10 と ATOM Matrix):
  端末セットアップ、ファームウェアのコンパイルと書き込み、顔のタップ → 日本語の聞き取り → 返事 → BLE で首へコマンド、まで。
  頭脳は確認用のサーバで代用した
- **実機で確認済み** (2026-12-05、ATOM Matrix にサーボ 1 個を直結): パンの出力 (G22) で 10〜170 度、チルトの出力 (G19) で 40〜140 度の往復。
  指令は PC から USB シリアルで送った
- **未確認**: 本物の頭脳の API と AmiVoice の耳、サーボ 2 個を同時につないだ動き、Motion Base 経由、部品の印刷・組み立て

## ライセンス

MIT
