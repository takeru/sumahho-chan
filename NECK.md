# 首（AIが制御できる台座）の作り方

方針（2026-11-18 決定）：既製品の追尾スタンドはAIから命令できないので、
首は自作する。楽天ハンド＝顔と頭脳、サーボ2個＝首。

## コントローラ
- **ATOM Lite / ATOM Matrix（手持ち）。サーボは ATOM に直接つなぐか、ATOMIC Motion Base v1.2（¥1,606、電力モニター付き）経由**
  - ファーム：`neck/neck-atom/neck-atom.ino`（Arduino。BLE は ESP32 コア標準、LED は Adafruit NeoPixel。
    M5Atomic-Motion ライブラリは Motion Base 版をビルドするときだけ要る）
  - 書き込み：`arduino-cli compile --fqbn esp32:esp32:m5stack_atom neck/neck-atom` でコンパイルし、
    `arduino-cli upload --fqbn esp32:esp32:m5stack_atom -p （シリアルポート） neck/neck-atom` で書き込む。
    シリアル（115200bps）に、接続・切断と受け取ったコマンドが出る
  - LED：ATOM Matrix では、首のいまの向きを 5×5 の LED の点で表示する（横がパン、縦がチルト、中央が正面。USB 端子を下にして見る）。
    色は、橙＝スマホとつながっていない／水色＝つながっている／黄緑＝うなずき・首振りの最中。
    サーボをつながなくても動きを確かめられる（2026-11-29 に実機で向きを確認）。ATOM Lite ではスケッチの `LED_COUNT` を 1 にすると色だけ出る
  - 接続：**BLE UART**（2026-11-18 に Wi-Fi/HTTP から変更）。スマホ側は face.html が
    Web Bluetooth で中継する（Nordic UART Service）。デバイス名は `HandAgent-Neck`
  - Wi-Fi を使わないので SSID/パスワード設定は不要。消費電力も下がる
  - ペアリングは Just Works（認証なし）。家庭内利用の前提
  - **サーボの出し先はビルド時の設定で選ぶ**（スケッチ冒頭の「ビルド時の設定」。`-D` で渡してもよい）
    - `USE_MOTION_BASE=0`（既定）：ATOM のピンから直接サーボ用の PWM（50Hz）を出す。
      配線は、パンの信号→G22、チルトの信号→G19（底面のピンソケット。`PAN_PIN` / `TILT_PIN` で変えられる）、
      サーボの電源（赤）→5V、GND（茶/黒）→GND。
      USB の 5V はサーボ 2 個を力いっぱい動かすには足りないことがある。動きが怪しければ、サーボの電源を別の 5V から取り、GND だけ共通にする
    - `USE_MOTION_BASE=1`：Motion Base 経由。パン→サーボch1、チルト→サーボch2。サーボ電源は Motion Base 側
      （電池 18350 900mAh / USB 給電）から供給される
    - 例：`arduino-cli compile --fqbn esp32:esp32:m5stack_atom --build-property "compiler.cpp.extra_flags=-DUSE_MOTION_BASE=1" neck/neck-atom`
  - **直接 PWM のパルス幅は調整できる**：`PAN_PULSE_0` / `PAN_PULSE_180` / `TILT_PULSE_0` / `TILT_PULSE_180`（マイクロ秒。既定は 500 と 2500）。
    角度 0 度と 180 度のときの幅で、あいだは直線でつなぐ。動きが足りなければ広げ、端で唸るなら狭める。0 と 180 の値を入れ替えると向きが逆になる。
    起動時のシリアルに、設定と、ピンで実測したパルス幅（既定なら正面で約 1500us）が出る。
    LED の点は指令の角度を表すので、パルス幅で向きを逆にしても点の動く向きは変わらない
  - 在庫メモ：旧版 A090 は売り切れ・キット K053 は販売終了。買うのは v1.2（A090-V12）
- micro:bit を使う案（MakeCode 版）は 2026-11-29 に削除した。実機で動かしたことがなく、micro:bit の標準の BLE UART は
  書き込み先の UUID が逆で、今の face.html からはつながらない見込みだったため。必要になったら git の履歴（`neck-microbit.ts`）から戻せる

## 全体像
```
Claude API ⇄ agent.py (Termux/Python, スマホ内)
               │ 意図キュー (http://127.0.0.1:8765/intent)
               ▼
            face.html (スマホの Chrome)
               │ Web Bluetooth (BLE UART)
               ▼
            ATOM (neck-atom.ino)
               │ 直接 PWM（G22=パン / G19=チルト）か、Motion Base のサーボ ch1 / ch2（ビルド時の設定で選ぶ）
               ▼
            サーボ2個 + 台座に載った楽天ハンド
```
- agent は「NOD」「LOOK 60 90」のような**意図だけ**出す
- 角度制限・なめらかな動き・待機中のゆらぎは首側で処理（反射系をクラウドに任せない原則どおり）
- face.html は顔表示と BLE 転送を担当。Web Bluetooth は localhost がセキュアコンテキスト扱いなので、agent.py が配信する http://127.0.0.1:8765/ で開く

## 部品
- サーボ SG90 相当 x2（パン用・チルト用）
- スマホを固定する台座/雲台（パンサーボのホーンに載せる板＋スマホホルダー。3Dプリントでも工作でも可）
- ATOM Lite または ATOM Matrix（手持ち）。サーボは ATOM に直接つなぐか、ATOMIC Motion Base v1.2 を足してそこにつなぐ

## 配線
- 直接つなぐ（`USE_MOTION_BASE=0`）：パンの信号 → G22、チルトの信号 → G19、サーボの電源 → 5V、GND → GND
- Motion Base を使う（`USE_MOTION_BASE=1`）：サーボを Motion Base のサーボ ch1（パン）と ch2（チルト）に挿すだけ

## スマホ側の起動順
1. Termux で `python agent.py`（SETUP.md の手順が済んでいる前提）
2. スマホの Chrome で http://127.0.0.1:8765/ を開く → 顔が出る（`AGENT_PORT` を替えたときは、起動時に表示されるアドレス）
3. 「首とつなぐ (BLE)」ボタンを押して `HandAgent-Neck` を選ぶ（接続時に CENTER が送られ、首は挨拶にうなずく）
4. 「首テスト」ボタンでうなずけば配線OK。本番は会話に連動（返事のときに NOD など）
5. 顔をタップすると聞き取りが始まる（録音する耳では、もう一度タップで話し終わり）

## コンパクト設計目標（2026-11-18 ユーザー希望）
全体を小さくまとめる。目標フットプリントは土台 Ø約80mm、顔（楽天ハンド）を立てて載せる形。

```
        ┌─────────┐
        │ 楽天ハンド │  顔 63×138mm / 134g
        │  (顔)    │
        └────┬────┘
          [チルト軸]  ← サーボch2。スマホの重心を軸の近くに置く
        ┌────┴────┐
        │ パン軸    │  ← サーボch1（縦軸回転）
        │ ATOM Lite │
        │ MotionBase│  24×48mm のスタックがそのまま入る
        └─────────┘
         土台 Ø80mm（中に電源分岐とケーブルを収納）
```
- サーボは SG90 級 x2 で十分（スマホ134g、重心をチルト軸近くに寄せればトルク余裕あり）
- 給電USB-Cは土台から短く引き回してスマホへ（垂れ下がるケーブルをなくす）
- これ以上小さくするなら顔を ATOMS3R（1.28インチ）に替えるスタックチャン実寸（約65mm級）になるが、顔の表現力と引き換え。当面は楽天ハンド案で進める

## コマンド一覧（agent → 首）
| コマンド | 意味 |
|---|---|
| `PAN 0-180` | 左右（90=正面、クランプ 10-170） |
| `TILT 40-140` | 上下（90=水平） |
| `LOOK <pan> <tilt>` | 同時指定 |
| `CENTER` | 正面に戻る |
| `NOD` / `SHAKE` | うなずく / 首を振る |
| `SWAY ON/OFF` | 待機中のゆらぎ（8秒無操作で小さく向きを変える） |

## ハマりどころ
- BLE の接続先に出てこない：ATOM の電源とファーム書き込みを確認（シリアルに "neck ready" が出ているか）。スマホの位置情報がオフでも出てこない
- サーボが震える/弱い：電源不足。5V を別系統から取る
- 顔ページで BLE ボタンが出ない：Chrome で開いているか（Web Bluetooth は Chrome のみ）、URL が 127.0.0.1 かを確認
