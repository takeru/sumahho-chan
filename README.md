# スマッホチャン (sumahho-chan)

楽天ハンド (Rakuten Hand P710) を頭脳と顔にした、机の上に住む小さなAIエージェント。
首はパン・チルトだけの2軸で、AIから BLE 経由で向きを命令できる。

**開発日記 (GitHub Pages)**: https://takeru.github.io/sumahho-chan/
（機構シミュレーターもそこで動かせます）

## 構成

- **頭脳**: 楽天ハンド (P710) + Termux + Python (`agent.py`)
  - 聞く: Android の音声認識 / 考える: Claude API / 話す: Android TTS
  - 顔は単一HTMLのフルスクリーンUI (`face.html`)、意図キュー経由で首と連動
- **首**: ATOM Lite + ATOMIC Motion Base v1.2 + サーボ×2 (パン・チルトとも SG90 互換)
  - ファームウェア `neck-atom/neck-atom.ino` は BLE UART ペリフェラル (名前: HandAgent-Neck)
  - 旧案の MakeCode 版は `neck-microbit.ts`
- **土台**: Ø104 の円形ベースにスタックとパンサーボを内蔵 (全高 約202mm)

## ドキュメント

- `SETUP.md` — 端末のセットアップ手順 (Termux 導入から初回会話まで)
- `NECK.md` — 首の配線・BLE プロトコル・コマンド
- `MECHANISM.md` — 機構設計 (寸法・トルク計算・干渉チェック)
- `mechanism.svg` — 機構図
- `simulator.html` — 機構シミュレーター
- `showcase.html` — 部品一覧・組み立て手順・首の動作をまとめたページ
  - どちらも外部ライブラリなしで、ブラウザでそのまま開ける。同じフォルダの `viewer3d.js`（WebGL の描画）と `viewer-mesh.js`（印刷部品の CAD 形状、`build.py` が生成）を読む

## CAD

形と寸法の正本は SolidCraft の設計 `cad/sumahho.json`。印刷部品 7 点（土台シェル / 底板 / パンデッキ / 首 / 首の横蓋 / クリップ / ピン）、
購入品のダミー（サーボ・ホーン・スマホ・ATOM・Motion Base など）、サーボポケットのフィットゲージが 1 つの設計に入っている。
寸法はすべてユーザパラメータ（約 220 個）で、部品の機能は式でパラメータを参照する。

**直し方**
- SolidCraft アプリで `cad/sumahho.json` を開き、パラメータ（Change Parameters）を変えるか、機能を直接直して保存する。`.json` のまま保存され、git の差分で何が変わったか読める。
- CLI でも同じことができる: `solidcraft-cli run 変更.json --in cad/sumahho.json --save cad/sumahho.json`（`parameters.change` などのコマンドを並べた JSON）。
- 直したら `python3 build.py` で書き出しと組立チェックをする。

パラメータの名前: 設計寸法はそのまま（`axis_h`、`jaw_t` など）、スマホは `phone_`、サーボは `sv_`、Motion Base は `mb_`、ATOM は `atom_`、ゲージは `gauge_` が付く。
`deck_top` や `jaw_in` のような派生値も式のパラメータとして入っているので、アプリの Parameters で値と式が見える。
ボディはブラウザで「首から上」「首より下」「ゲージ」のグループに、機能は部品ごとの履歴のフォルダに分けてある。

`build.py` は設計を読むだけで、変えない。書き出すものは:
- `cad/parts/*.stl`（印刷部品、組立の座標）と `cad/print/*.stl`（印刷の向き。刷るのはこちら、MECHANISM.md「印刷の向き」）。STL は生成物なのでリポジトリに含めない
- シミュレーター・showcase の寸法と部品表、MECHANISM.md の主要寸法表、機構図、ビューア用のメッシュ（`viewer-mesh.js`）

```sh
python3 build.py              # 書き出し + 組立チェック
python3 build.py --no-check   # 書き出しだけ
python3 check_assembly.py     # 組立チェックだけ
```

[SolidCraft](https://github.com/tangency-labs/solidcraft) のアプリが必要（0.54.1 で確認）。CLI はアプリに入っているもの（`/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli`）だけを使う。
アプリで開くファイルと版を揃えるため。
ビューア用のメッシュは `viewer_mesh.py` が三角形を間引いて作る。numpy と fast-simplification を使うので、`build.py` が `uv run` で呼ぶ（uv がなければ前回のメッシュのまま）。

- `check_assembly.py` — 設計にパン・チルトの姿勢と probe を足して、干渉・隙間・ネジやサーボの通り道・スマホの保持・浮いた塊・寸法どうしの条件を確認する（MECHANISM.md §8）。設計は保存しない

**知っておくこと**
- 辺の丸め・面取りは、作ったときの辺を面の名前で覚えている。パラメータを変えて形のつながり方（位相）が変わると「選び直して」と失敗するので、アプリでその機能の辺を選び直す。
  2026-12-04 時点で、スマホの幅・厚み、顎・耳の厚み、サーボポケット、首の傾き（15° まで）、足の厚みなどは変えても組み直せる。
  土台の直径（`base_d`）は、柱の位置 `shell_boss_r` と底板の直径 `plate_d` も合わせて変えないと位相が変わる。
  軸の高さ・前後位置や首の太さを大きく変えると、首の足の角の丸めが入らなくなることがある（足の上の縁と付け根の丸めは、首を寝かせて刷る形にしたときに 2026-12-04 になくした）。
- 設計の `.json` をアプリで保存すると、隣に `.bak` ができる（無視している）。

サーボ寸法は実在モデルの測定に基づく (出典: Printables の SG90 モデル、
GitHub `ledalert/cadmodel-sg90`)。第三者のモデルファイル自体は再配布しないため
`cad/servo/` は含めていない。

## 状態

設計・シミュレーター・CAD モデルまで完了。**実機では未検証**
(端末セットアップ、ファームウェアのコンパイル確認、部品の印刷・組み立てはこれから)。

## ライセンス

MIT
