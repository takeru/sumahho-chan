#!/usr/bin/env python3
"""スマッホチャンの書き出しスクリプト。

正本は SolidCraft の設計 cad/sumahho.json (寸法はユーザパラメータ、形は機能の履歴)。アプリか CLI で直し、
このスクリプトで次を書き出す (設計そのものは変えない):
  - cad/parts/*.stl (印刷部品。組立の座標) と cad/print/*.stl (印刷の向き)、cad/print/fit-gauge-servo.stl
  - simulator.html / showcase.html の GENERATED ブロック (P と PART_META と DERIVED)
  - MECHANISM.md の GENERATED ブロック (主要寸法表)
  - mechanism.svg
  - viewer-mesh.js (印刷部品の CAD メッシュをビューア用に間引いたもの。viewer_mesh.py を uv で実行)

使い方: python3 build.py            (最後に check_assembly.py の組立チェックも走る)
        python3 build.py --no-check  (書き出しだけ)
SolidCraft CLI はアプリに入っているもの (/Applications/SolidCraft.app) だけを使う。アプリで開くファイルと版を揃えるため。
"""
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
SC = "/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli"
DESIGN = os.environ.get("SUMAHHO_DESIGN") or os.path.join(ROOT, "cad", "sumahho.json")   # 試しの設計を見るときだけ環境変数で替える


def sc(args):
    """SolidCraft CLI を実行。失敗 (終了コード非0) は例外にして、古い出力を黙って使い回さない"""
    if not os.path.exists(SC):
        raise RuntimeError(f"SolidCraft アプリが無い ({SC})")
    out = subprocess.run([SC] + args, capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"solidcraft-cli {' '.join(args[:2])} が失敗: {out.stderr.strip()[-600:]}")
    return out.stdout


ANGLE_UNITS = {"deg", "°", "rad", "grad", "gon", "turn", "arcmin", "arcsec"}


def evaluate(design=DESIGN):
    """設計を評価して (パラメータの値, ボディ) を返す。値は長さ mm・角度 deg・それ以外はそのまま"""
    with tempfile.TemporaryDirectory(prefix="sumahho-eval-") as tmp:
        out = os.path.join(tmp, "eval.json")
        sc(["eval", design, "--json-out", out, "--quiet"])
        d = json.load(open(out))
    bad = [(t["name"], t["error"]) for t in d["timeline"] if t.get("error")]
    assert not bad, f"設計の組み直しに失敗した機能がある: {bad}"
    values = {}
    for p in d["params"]:
        if p.get("model"):
            continue
        assert p.get("error") is None, f"パラメータ {p['name']}: {p['error']}"
        v = p["value"]
        if p["unit"] in ANGLE_UNITS:              # 角度は表示の単位 (deg・rad など) によらず値がラジアンで来る
            v = math.degrees(v)
        v = round(v, 9) + 0.0
        values[p["name"]] = int(v) if v.is_integer() else v      # 104.0 でなく 104 と書く
    return values, {b["name"]: b for b in d["bodies"]}, d["params"]


# ---- パラメータを元の入れ子の形 (P) に戻す。ページの JS と派生値の計算が使う ----
# 名前: design の鍵はそのまま、ほかのグループは接頭辞つき。配列は 1 始まりの添字 (ring_tabs_1、saddle_walls_1_2)
PREFIX = {"phone": "phone_", "servo": "sv_", "motion_base": "mb_", "atom": "atom_", "gauge": "gauge_"}


def nest(params, values):
    """ユーザパラメータを名前と添字で P に入れる (値は評価済みのもの。式で書き直したパラメータもそのまま入る)。
    deck_top のような派生値も入るが、ページの JS は元の鍵だけを読む"""
    P = {"design": {}, **{g: {} for g in PREFIX}}
    arrays = {}
    for p in params:
        name = p["name"]
        if p.get("model"):
            continue
        group, key = "design", name
        for g, pre in PREFIX.items():
            if name.startswith(pre):
                group, key = g, name[len(pre):]
        m = re.fullmatch(r"(.+?)_(\d+)(?:_(\d+))?", key)
        if m:
            arrays.setdefault((group, m.group(1)), {})[(int(m.group(2)), int(m.group(3) or 0))] = values[name]
        else:
            P[group][key] = values[name]
    for (group, key), items in arrays.items():
        rows = sorted({i for i, _ in items})
        if all(j == 0 for _, j in items):
            P[group][key] = [items[(i, 0)] for i in rows]
        else:
            P[group][key] = [[items[(i, j)] for j in sorted(j for ii, j in items if ii == i)] for i in rows]
    return P


V, BODIES, PARAMS = evaluate()
P = nest(PARAMS, V)
PH, SV, MB, AT, D, G = P["phone"], P["servo"], P["motion_base"], P["atom"], P["design"], P["gauge"]

# ---- 派生値 (設計のパラメータ。名前は設計と同じ小文字) ----
DECK_BOTTOM, DECK_TOP, HUB_H = V["deck_bottom"], V["deck_top"], V["hub_h"]
SERVO_CX, PAN_SERVO_BOTTOM, PAN_HORN_TOP = V["servo_cx"], V["pan_servo_bottom"], V["pan_horn_top"]
AXIS_FB = V["axis_fb"]
AX = [0, AXIS_FB, D["axis_h"]]
PHONE_BACK, PHONE_FRONT, DECK_Z = V["phone_back"], V["phone_front"], V["deck_z"]
NECK_A = math.radians(D["neck_ang"])
TILT_BODY_X0, TILT_BODY_X1, TILT_FLANGE_X, TILT_ZC = V["tilt_body_x0"], V["tilt_body_x1"], V["tilt_flange_x"], V["tilt_zc"]
HORN_TOP_X, EAR_R_X0, EAR_R_X1 = V["horn_top_x"], V["ear_r_x0"], V["ear_r_x1"]
COVER_X1, COVER_X0, EAR_L_X1, EAR_L_X0 = V["cover_x1"], V["cover_x0"], V["ear_l_x1"], V["ear_l_x0"]
NECK_X1, POCKET_X1, FLANGE_HALF, NECK_TOP, NECK_LEN = V["neck_x1"], V["pocket_x1"], V["flange_half"], V["neck_top"], V["neck_len"]
JAW_IN, JAW_OUT, CLIP_Y0, CLIP_Y1, CLIP_Z0 = V["jaw_in"], V["jaw_out"], V["clip_y0"], V["clip_y1"], V["clip_z0"]
FOOT_Y0, FOOT_Y1, FOOT_X0, FOOT_X1 = V["foot_y0"], V["foot_y1"], V["foot_x0"], V["foot_x1"]
FOOT_SCREWS = [(V["neck_bolt_x1"], V["neck_bolt_y"]), (V["neck_bolt_x2"], V["neck_bolt_y"])]   # 首をデッキに留める M3 (デッキの裏から真上へ)
WIRE_X, WIRE_EXIT_Y = V["wire_x"], V["wire_exit_y"]

# ---- 部品の対応 (設計のボディ名、書き出すファイル名、動きのグループ、ローカル原点の組立の位置) ----
# group: base=固定 / pan=パンで回る / tilt=チルトでも回る。ローカル原点は質量の重心やビューアをチルト軸まわりで扱うのに使う
PLACEMENTS = {
    "base-shell": {"body": "BaseShell", "group": "base", "at": [0, 0, 0]},
    "bottom-plate": {"body": "BottomPlate", "group": "base", "at": [0, 0, 0]},
    "pan-deck": {"body": "PanDeck", "group": "pan", "at": [0, 0, DECK_BOTTOM]},
    "neck": {"body": "Neck", "group": "pan", "at": AX},
    "neck-cover": {"body": "NeckCover", "group": "pan", "at": AX},
    "clip": {"body": "Clip", "group": "tilt", "at": AX},
    "pivot-pin": {"body": "PivotPin", "group": "tilt", "at": [EAR_L_X0, AX[1], AX[2]]},
}
PART_NAMES = list(PLACEMENTS)
GAUGE_BODY = "FitGauge"

# 印刷の向き: 組立の座標から (回転軸, 角度) だけ回すと、ベッドに置く面が -Z を向く (MECHANISM.md「印刷の向き」)
PRINT_POSES = {
    "base-shell": ("X", 180),     # 天面を下 (逆さ)
    "bottom-plate": None,         # 下面を下
    "pan-deck": ("X", 180),       # 上面を下
    "neck": ("Y", 90),            # 右面 (+X、ボスの穴の側) を下に寝かせる。ポケット・線の溝・ナットの横穴が上を向き、前後の曲げに強い層の向き
    "neck-cover": ("Y", -90),     # 外面 (-X) を下、舌が上
    "clip": ("X", 180),           # 上端を下 (逆さ)。バーと顎の上端がベッドに着き、耳の斜めの辺はサポートなし
    "pivot-pin": ("Y", -90),      # 頭の外面 (-X) を下、軸が上
}

# 以前の設計・生成の出力。残っていたら消す
OBSOLETE_FILES = ["cad/assembly.sc", "cad/fit-gauge-servo.stl", "cad/fit-gauge-servo.sc"] + [
    f"cad/parts/{n}.sc" for n in PART_NAMES]


def fmt_dim(v):
    return ("%g" % round(v, 6))


def body_meta(name, at=(0, 0, 0)):
    """ボディの体積・外形・重心 (重心は at を原点にした座標)"""
    b = BODIES[name]
    assert b["closed"] and b["volume_mm3"] > 0, f"{name} が閉じていないか体積が 0"
    lo, hi = b["bbox"]["min"], b["bbox"]["max"]
    return {"vol": round(b["volume_mm3"] / 1000.0, 1), "dims": "×".join(fmt_dim(round(hi[i] - lo[i], 2)) for i in range(3)),
            "vol_mm3": round(b["volume_mm3"]), "com": [round(b["center_of_mass"][i] - at[i], 2) + 0.0 for i in range(3)]}


def export_stls(dest=os.path.join(ROOT, "cad", "parts"), design=DESIGN):
    """印刷部品とゲージを、組立の座標の STL に書き出す (1 回の run でまとめて)"""
    cmds, paths = [], {}
    os.makedirs(dest, exist_ok=True)                # cad/parts は git に無い (新しい checkout には無い)
    for name, p in PLACEMENTS.items():
        paths[name] = os.path.join(dest, name + ".stl")
        cmds.append({"command": "file.export", "params": {"path": paths[name], "bodies": [p["body"]]}})
    gauge = os.path.join(dest, "fit-gauge-servo.stl")
    cmds.append({"command": "file.export", "params": {"path": gauge, "bodies": [GAUGE_BODY]}})
    for f in list(paths.values()) + [gauge]:
        if os.path.exists(f):
            os.remove(f)
    with tempfile.TemporaryDirectory(prefix="sumahho-export-") as tmp:
        script = os.path.join(tmp, "export.json")
        json.dump({"commands": cmds}, open(script, "w"))
        sc(["run", script, "--in", design, "--quiet"])
    for f in list(paths.values()) + [gauge]:
        assert os.path.exists(f) and os.path.getsize(f) > 84, f"{f} が書けていない"
    return paths, gauge


def write_print_stl(src, dst, pose):
    """組立の座標の STL を印刷の向きに回し、最下面を Z=0、XY の外形の中心を原点に置いて書き出す。
    回転は 90° の倍数だけ (三角形の向きが保たれ、丸め誤差も出ない)。ベッドに着く面の面積を返す"""
    raw = open(src, "rb").read()
    n = struct.unpack_from("<I", raw, 80)[0]
    axis, ang = pose or ("Z", 0)
    assert ang % 90 == 0, f"{dst}: 回転は 90° の倍数だけ"
    c, s = [(1, 0), (0, 1), (-1, 0), (0, -1)][(ang // 90) % 4]
    i, j = {"X": (1, 2), "Y": (2, 0), "Z": (0, 1)}[axis]      # 右手系で i→j の向きに回す
    def rot(v):
        v = list(v)
        v[i], v[j] = c * v[i] - s * v[j], s * v[i] + c * v[j]
        return v
    tris = [[rot(struct.unpack_from("<3f", raw, 84 + k * 50 + 12 * m)) for m in range(4)] for k in range(n)]
    lo = [min(t[m][a] for t in tris for m in (1, 2, 3)) for a in range(3)]
    hi = [max(t[m][a] for t in tris for m in (1, 2, 3)) for a in range(3)]
    off = [-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]]
    out, bed = bytearray(raw[:84]), 0.0
    for t in tris:
        p = [[t[m][a] + off[a] for a in range(3)] for m in (1, 2, 3)]
        out += struct.pack("<12fH", *t[0], *p[0], *p[1], *p[2], 0)
        if all(abs(q[2]) < 1e-4 for q in p):
            u = [p[1][a] - p[0][a] for a in range(3)]
            w = [p[2][a] - p[0][a] for a in range(3)]
            bed += abs(u[0] * w[1] - u[1] * w[0]) / 2
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "wb").write(bytes(out))
    return bed


def tilt_sweep(points, fn):
    """チルト ±tilt_check を 0.5° 刻みで回し、ローカル点 (y, z) の世界高さなどを fn で集計する"""
    n = int(D["tilt_check"] * 2)
    out = []
    for i in range(-n, n + 1):
        t = math.radians(i / 2)
        for (y, z) in points:
            out.append(fn(i / 2, -y * math.sin(t) + z * math.cos(t), y * math.cos(t) + z * math.sin(t)))
    return out


def holder_mass(meta):
    """可動部 (クリップ + ピン) の質量の見積もり [g]: CAD 体積 × PLA 密度 × 詰まり具合 + ホーン・ネジ"""
    vol = meta["clip"]["vol"] + meta["pivot-pin"]["vol"]
    return round(vol * 1.24 * D["print_fill"] + D["holder_extra_g"])


def derived(meta):
    """設計チェック用の派生値 (MECHANISM.md と画面表示で共有)"""
    gap_flange = (-SV["body_w"] / 2) - (D["stack_z"] + MB["w"] / 2)
    corner_r = math.hypot(MB["l"] / 2, abs(D["stack_z"] - MB["w"] / 2))
    gap_corner = (D["base_d"] / 2 - D["shell_wall"]) - corner_r
    stack_top = D["plate_t"] + MB["h"] + AT["h"]
    gap_top = (D["shell_top"] - D["shell_wall"]) - stack_top
    # チルト範囲の中で、スマホ下端の角と充電プラグの下端がデッキ上面に最も近づくところ (区間の端とは限らない)
    g = D["grip"]
    def bottom_corners(body):      # 設計のボディの外形から、下端の前後の角 (チルトローカル y, z)。アプリで直接直した形も追う
        lo, hi = BODIES[body]["bbox"]["min"], BODIES[body]["bbox"]["max"]
        return [(lo[1] - AXIS_FB, lo[2] - D["axis_h"]), (hi[1] - AXIS_FB, lo[2] - D["axis_h"])]
    phone_pts = bottom_corners("Phone")
    plug_pts = bottom_corners("UsbPlug")
    def low(pts):
        gap, th = min(tilt_sweep(pts, lambda th, z, y: (D["axis_h"] + z - DECK_TOP, th)))
        return round(gap, 1), th
    phone_min, phone_th = low(phone_pts)
    plug_min, plug_th = low(plug_pts)
    # 重力トルク: スマホ (一様な直方体の中心) + クリップ系 (CAD の重心に holder_mass() の質量を置く)
    com = meta["clip"]["com"]
    holder_g = holder_mass(meta)
    masses = [(PH["mass_g"], (D["axis_back"], PH["h"] / 2 - g)), (holder_g, (com[1], com[2]))]
    def torque(th):
        t = math.radians(th)
        return abs(sum(m * (y * math.cos(t) + z * math.sin(t)) for m, (y, z) in masses)) / 10000.0
    n = int(D["tilt_check"] * 2)
    tq = max((torque(i / 2), i / 2) for i in range(-n, n + 1))
    return {
        "deck_top": DECK_TOP,
        "deck_bottom": DECK_BOTTOM,
        "hub_h": round(HUB_H, 2),
        "total_height": D["axis_h"] - g + PH["h"],
        "moving_mass_g": PH["mass_g"] + holder_g, "holder_mass_g": holder_g,
        "phone_bottom_clearance": D["axis_h"] - g - DECK_TOP,
        "phone_bottom_clearance_min": phone_min, "phone_low_angle": phone_th,
        "plug_clearance_min": plug_min, "plug_low_angle": plug_th,
        "phone_back": PHONE_BACK,
        "clip_com": com,
        "gap_flange_mm": round(gap_flange, 1),
        "gap_corner_mm": round(gap_corner, 1),
        "gap_top_mm": round(gap_top, 1),
        "torque_max": round(tq[0], 2), "torque_angle": tq[1],
        "torque0": round(torque(0), 2),
        # ビューア用の形の寸法 (チルトローカル・サーボ座標。build.py の派生値をそのまま渡す)
        "geom": {k: round(v, 3) for k, v in {
            "neck_a": D["neck_ang"], "body_x0": TILT_BODY_X0, "flange_x": TILT_FLANGE_X, "zc": TILT_ZC,
            "cover_x0": COVER_X0, "cover_x1": COVER_X1, "neck_x1": NECK_X1, "neck_top": NECK_TOP,
            "neck_len": NECK_TOP + (D["axis_h"] - DECK_TOP) / math.cos(NECK_A) + D["neck_half_t"] * math.tan(NECK_A),   # 上端からデッキ面 (後ろの縁) まで
            "ear_l_x0": EAR_L_X0, "ear_r_x0": EAR_R_X0, "horn_top_x": HORN_TOP_X,
            "jaw_in": PH["w"] / 2, "jaw_out": PH["w"] / 2 + D["jaw_t"], "clip_y0": CLIP_Y0, "clip_y1": CLIP_Y1, "clip_z0": CLIP_Z0,
            "phone_back": PHONE_BACK, "deck_z": DECK_Z,
            "foot_x0": FOOT_X0, "foot_x1": FOOT_X1, "foot_y0": FOOT_Y0, "foot_y1": FOOT_Y1,
            "wire_x": WIRE_X, "wire_exit_y": WIRE_EXIT_Y,
        }.items()},
    }


# ================= HTML / MD / SVG への注入 =================

GEN_BEGIN = "/* === GENERATED FROM cad/sumahho.json (build.py) — 手で編集しない === */"
GEN_BEGIN_OLD = "/* === GENERATED FROM params.json (build.py) — 手で編集しない === */"
GEN_END = "/* === /GENERATED === */"


def inject_html(fname, meta, drv):
    path = os.path.join(ROOT, fname)
    html = open(path).read()
    if GEN_BEGIN_OLD in html:
        html = html.replace(GEN_BEGIN_OLD, GEN_BEGIN)
    if GEN_BEGIN not in html:
        print(f"  skip {fname}: GENERATED マーカーなし")
        return
    block = (GEN_BEGIN + "\nconst P = " + json.dumps(P, ensure_ascii=False) +
             ";\nconst PART_META = " + json.dumps(meta, ensure_ascii=False) +
             ";\nconst DERIVED = " + json.dumps(drv, ensure_ascii=False) + ";\n" + GEN_END)
    i, j = html.index(GEN_BEGIN), html.index(GEN_END) + len(GEN_END)
    open(path, "w").write(html[:i] + block + html[j:])
    print(f"  injected {fname}")


def inject_md(meta, drv):
    path = os.path.join(ROOT, "MECHANISM.md")
    md = open(path).read()
    begin, end = "<!-- GENERATED:BEGIN -->", "<!-- GENERATED:END -->"
    if begin not in md:
        print("  skip MECHANISM.md: マーカーなし")
        return
    rows = [
        ("土台", f"円 Ø{D['base_d']}、シェル高さ {D['shell_top']}（底板 {D['plate_t']} の上）、壁 {D['shell_wall']}、天面穴 Ø{D['shell_top_hole_d']}"),
        ("デッキ", f"Ø{D['base_d']}×{D['deck_t']}（下面 = 高さ {fmt_dim(drv['deck_bottom'])}、上面 = {fmt_dim(drv['deck_top'])}。シェル天面との間 {fmt_dim(D['pan_gap'])}mm は摺動パッド）、裏のホーン座 Ø{D['hub_d']}×{fmt_dim(drv['hub_h'])}"),
        ("チルト軸", f"高さ {D['axis_h']}、スマホ背面の {fmt_dim(drv['phone_back'])}mm 後ろ（中心面から {D['axis_back']}）、スマホ下端から {D['grip']}mm 上。範囲 ±{D['tilt_check']}°"),
        ("首", f"真下から後ろへ {D['neck_ang']}° 傾けてデッキに立てる。チルトサーボは首の上端に固定（傾かない）"),
        ("スマホ下端とデッキ", f"0° で {fmt_dim(drv['phone_bottom_clearance'])}mm、最小 {drv['phone_bottom_clearance_min']}mm（{drv['phone_low_angle']:+g}°）。充電プラグ（横向き L 字の想定）の下端は最小 {drv['plug_clearance_min']}mm（{drv['plug_low_angle']:+g}°）"),
        ("スマホの保持", f"クリップの顎の内幅 {fmt_dim(2 * JAW_IN)}（外したとき。スマホ幅 {PH['w']} より {fmt_dim(2 * D['clip_squeeze'])} 狭く、しなりで挟む）、前爪 {D['claw_w']}mm、下受け |X| {D['hook_x_in']}〜"),
        ("全体の高さ", f"約 {drv['total_height']}mm"),
        ("可動部質量", f"{drv['moving_mass_g']}g（スマホ {PH['mass_g']} + クリップ系 {drv['holder_mass_g']}。CAD 体積 × 1.24 × {D['print_fill']} + {D['holder_extra_g']}g の概算）"),
        ("チルト保持トルク（最悪）", f"{drv['torque_max']} kg·cm（{drv['torque_angle']:+g}°。0° で {drv['torque0']}。SG90 の公称 {SV['torque_sg90']} に対して約 {round(SV['torque_sg90'] / drv['torque_max'], 1)} 倍）"),
        ("土台内の隙間", f"スタック⇔フランジ {drv['gap_flange_mm']}mm / スタック角⇔内壁 {drv['gap_corner_mm']}mm / スタック上面⇔天面 {drv['gap_top_mm']}mm"),
        ("サーボポケットの内寸", f"{D['pocket_l']}×{D['pocket_w']}（2026-11-19 のフィットゲージで SG90 互換サーボに合わせて決めた。深さ方向の余裕 {D['pocket_top_clr']} は未確認）"),
    ]
    table = "\n".join(f"| {k} | {v} |" for k, v in rows)
    vols = "、".join(f"{n} {meta[n]['vol']}cm³" for n in PART_NAMES)
    block = (begin + "\n\n主要寸法は cad/sumahho.json（SolidCraft の設計）のパラメータから自動生成（build.py）。数値を変えるときは設計のパラメータを直すこと。\n\n"
             "| 項目 | 値 |\n|---|---|\n" + table +
             f"\n\n印刷部品の体積（SolidCraft 実測）: {vols}\n\n" + end)
    i, j = md.index(begin), md.index(end) + len(end)
    open(path, "w").write(md[:i] + block + md[j:])
    print("  injected MECHANISM.md")


def write_svg(drv):
    """正面図 + 上面図の簡易図 (寸法は設計のパラメータ由来)"""
    bd = D["base_d"]
    ph_top = drv["total_height"]
    s = 1.05  # px per mm (正面図)
    ox, gy = 90, 300  # 原点 x / 地面 y
    def X(v): return ox + v * s
    def Y(v): return gy - v * s
    phone_w, phone_h = PH["w"], PH["h"]
    axis = D["axis_h"]
    ph_x0 = X(-phone_w / 2)
    ph_y1 = Y(axis + (phone_h - D["grip"]))
    ph_y0 = Y(axis - D["grip"])
    neck_top = axis + D["ear_r"]
    jaw_y0, jaw_y1 = Y(axis + D["clip_top"]), Y(axis + CLIP_Z0)
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 340" font-family="sans-serif" font-size="11">
<rect width="680" height="340" fill="#fffdf7"/>
<text x="20" y="24" font-size="14" font-weight="bold">スマッホチャン機構図 (cad/sumahho.json から自動生成)</text>
<!-- 正面図 -->
<line x1="30" y1="{gy}" x2="330" y2="{gy}" stroke="#999"/>
<rect x="{X(-bd/2):.0f}" y="{Y(D['shell_top']):.0f}" width="{bd*s:.0f}" height="{(D['shell_top']-D['plate_t'])*s:.0f}" fill="#dfe3e6" stroke="#666"/>
<rect x="{X(-D['plate_d']/2):.0f}" y="{Y(D['plate_t']):.0f}" width="{D['plate_d']*s:.0f}" height="{D['plate_t']*s:.0f}" fill="#9aa4ab" stroke="#666"/>
<rect x="{X(-bd/2):.0f}" y="{Y(DECK_TOP):.0f}" width="{bd*s:.0f}" height="{D['deck_t']*s:.0f}" fill="#dfe3e6" stroke="#666"/>
<rect x="{X(COVER_X0):.0f}" y="{Y(neck_top):.0f}" width="{(NECK_X1 - COVER_X0)*s:.0f}" height="{(neck_top - DECK_TOP)*s:.0f}" fill="#dfe3e6" stroke="#666"/>
<rect x="{X(-JAW_OUT):.0f}" y="{jaw_y0:.0f}" width="{JAW_OUT*2*s:.0f}" height="{jaw_y1 - jaw_y0:.0f}" fill="#f2e3b8" stroke="#666"/>
<rect x="{ph_x0:.0f}" y="{ph_y1:.0f}" width="{phone_w*s:.0f}" height="{phone_h*s:.0f}" fill="#1c2733" stroke="#666"/>
<circle cx="{X(0):.0f}" cy="{Y(axis):.0f}" r="3.5" fill="#e2708a"/>
<line x1="{X(-bd/2)-14:.0f}" y1="{Y(axis):.0f}" x2="{X(bd/2)+14:.0f}" y2="{Y(axis):.0f}" stroke="#e2708a" stroke-dasharray="4 3"/>
<text x="{X(bd/2)+18:.0f}" y="{Y(axis)+4:.0f}" fill="#e2708a">チルト軸 {axis}</text>
<text x="{X(-bd/2):.0f}" y="{gy+16}" fill="#666">土台 Ø{bd}</text>
<text x="{X(phone_w/2)+6:.0f}" y="{ph_y1+4:.0f}" fill="#666">全高 約{ph_top}</text>
<text x="{X(phone_w/2)+6:.0f}" y="{ph_y0:.0f}" fill="#666">軸 下端から {D['grip']}</text>
<!-- 上面図 -->
<circle cx="490" cy="150" r="{bd/2*1.5:.0f}" fill="#dfe3e6" stroke="#666"/>
<circle cx="490" cy="150" r="{(bd/2 - D['shell_wall'])*1.5:.0f}" fill="none" stroke="#bbb" stroke-dasharray="3 3"/>
<rect x="{490 - MB['l']/2*1.5:.0f}" y="{150 + (D['stack_z'] - MB['w']/2)*1.5:.0f}" width="{MB['l']*1.5:.0f}" height="{MB['w']*1.5:.0f}" fill="#f0d9a0" stroke="#666"/>
<rect x="{490 + SERVO_CX*1.5 - SV['body_l']/2*1.5:.0f}" y="{150 - SV['body_w']/2*1.5:.0f}" width="{SV['body_l']*1.5:.0f}" height="{SV['body_w']*1.5:.0f}" fill="#d77a7a" stroke="#666"/>
<circle cx="490" cy="150" r="3" fill="#e2708a"/>
<text x="490" y="{150 + bd/2*1.5 + 18:.0f}" text-anchor="middle" fill="#666">上面: 黄=ATOMスタック (後方 {abs(D['stack_z'])})、赤=パンサーボ</text>
<text x="380" y="40" font-size="12" font-weight="bold">上面図</text>
<text x="30" y="40" font-size="12" font-weight="bold">正面図</text>
</svg>
'''
    open(os.path.join(ROOT, "mechanism.svg"), "w").write(svg)
    print("  wrote mechanism.svg")


def write_viewer_mesh():
    """印刷部品の CAD メッシュをビューア用の viewer-mesh.js にする (docs にも書く)。
    三角形の間引きに numpy と fast-simplification を使うので、viewer_mesh.py は uv で依存ごと動かす"""
    if not shutil.which("uv"):
        print("  skip viewer-mesh.js: uv がない (ビューアの印刷部品は前回のメッシュのまま)")
        return
    subprocess.run(["uv", "run", "-q", os.path.join(ROOT, "viewer_mesh.py")], check=True, cwd=ROOT)


def main():
    print("== 書き出し ==")
    for rel in OBSOLETE_FILES:                              # 以前の生成物を残さない
        f = os.path.join(ROOT, rel)
        if os.path.exists(f):
            os.remove(f)
            print(f"  以前の生成物を削除: {rel}")
    paths, gauge = export_stls()
    meta = {}
    for name, p in PLACEMENTS.items():
        meta[name] = body_meta(p["body"], p["at"])
        bed = write_print_stl(paths[name], os.path.join(ROOT, "cad", "print", name + ".stl"), PRINT_POSES[name])
        assert bed > 50, f"{name}: 印刷の向きでベッドに着く面が {bed:.1f}mm² しかない (PRINT_POSES を確かめる)"
        print(f"  {name}: vol {meta[name]['vol']} cm³, dims {meta[name]['dims']}, 印刷の向きの接地 {bed:.0f}mm²")
    meta["fit-gauge"] = body_meta(GAUGE_BODY, BODIES[GAUGE_BODY]["bbox"]["min"])
    bed = write_print_stl(gauge, os.path.join(ROOT, "cad", "print", "fit-gauge-servo.stl"), None)
    print(f"  fit-gauge: vol {meta['fit-gauge']['vol']} cm³, dims {meta['fit-gauge']['dims']}, 接地 {bed:.0f}mm²")
    drv = derived(meta)
    print("== 注入 ==")
    inject_html("simulator.html", meta, drv)
    inject_html("showcase.html", meta, drv)
    write_viewer_mesh()
    for f in ("simulator.html", "showcase.html", "viewer3d.js"):   # 公開用 (GitHub Pages) のコピーを同期
        shutil.copyfile(os.path.join(ROOT, f), os.path.join(ROOT, "docs", f))
    inject_md(meta, drv)
    write_svg(drv)
    print("== 派生値 ==")
    for k, v in drv.items():
        print(f"  {k}: {v}")
    if "--no-check" in sys.argv:
        return
    print("== 組立チェック ==")
    import check_assembly
    failures = check_assembly.run(verbose=True)
    if failures:
        print(f"組立チェック: {len(failures)} 件の失敗")
        sys.exit(1)
    print("組立チェック: すべて OK")


if __name__ == "__main__":
    main()
