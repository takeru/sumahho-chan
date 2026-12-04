#!/usr/bin/env python3
"""一度きりの移行: params.json と build.py の部品ビルダーから、SolidCraft ネイティブの設計 cad/sumahho.json を作る。

寸法はすべてユーザパラメータにし、機能の数値欄は式 (パラメータ名を含む) で書く。値と式を同時に持つ数 Q (q.py) で
build.py の計算をそのままたどる。辺の pick だけは数値 (SolidCraft は一度解決した辺を面の名前で覚える)。

使い方: python3 tools/native_port/port.py [--out cad/sumahho.json]
移行が済んだらこのフォルダは消す (git の履歴に残る)。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
from q import Q, Registry, expr, val, sin, cos, tan, sqrt, qmax, qabs, radians  # noqa: E402

SC = "/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli"
P = json.load(open(os.path.join(ROOT, "params.json")))

# ---- パラメータ ----
# 名前: design の鍵はそのまま、ほかのグループは接頭辞つき。配列は 1 始まりの添字で平らにする (ring_tabs_1、saddle_walls_1_2)
PREFIX = {"design": "", "phone": "phone_", "servo": "sv_", "motion_base": "mb_", "atom": "atom_", "gauge": "gauge_"}
RENAME = {("design", "phone_clr_front"): "claw_clr"}      # "phone_" で始まると phone グループと見分けられない
ANGLES = {"neck_ang", "ring_tabs", "ring_tab_span", "tilt_check", "pan_check", "pan_stop"}
UNITS = {"phone_mass_g": "g", "holder_extra_g": "g", "print_fill": "", "sv_torque_sg90": "", "sv_torque_mg90s": ""}
COMMENTS = {
    "phone_w": "スマホ: Rakuten Hand (P710)", "sv_body_h": "サーボ (SG90 互換)。" + P["servo"].get("_note", ""),
    "mb_l": "ATOMIC Motion Base v1.2", "atom_l": "ATOM Lite", "gauge_l": P["gauge"].get("_name", ""),
    "sv_torque_sg90": "kg·cm", "sv_torque_mg90s": "kg·cm", "print_fill": "印刷の詰まり具合 (質量の見積もり用)",
    "holder_extra_g": "ホーン・ネジの質量 (見積もり用)", "claw_clr": "スマホの前面と前爪の隙間",
}

reg = Registry()


def add_params():
    out = {}
    for group, items in P.items():
        if not isinstance(items, dict):
            continue
        g = out.setdefault(group, {})
        for key, v in items.items():
            if key.startswith("_"):
                continue
            name = RENAME.get((group, key), PREFIX[group] + key)
            unit = "deg" if key in ANGLES else UNITS.get(name, "mm")
            if isinstance(v, list):
                g[key] = []
                for i, x in enumerate(v, 1):
                    if isinstance(x, list):
                        g[key].append([reg.param(f"{name}_{i}_{j}", y, unit=unit) for j, y in enumerate(x, 1)])
                    else:
                        g[key].append(reg.param(f"{name}_{i}", x, unit=unit))
            else:
                assert not re.search(r"_\d+(_\d+)?$", name), name
                g[key] = reg.param(name, v, unit=unit, comment=COMMENTS.get(name))
    return out


QP = add_params()
PH, SV, MB, AT, D, G = QP["phone"], QP["servo"], QP["motion_base"], QP["atom"], QP["design"], QP["gauge"]
D["claw_clr"] = D.pop("phone_clr_front")
d = reg.define

# ---- 派生値 (build.py と同じ式。高さは世界座標、チルト部はチルト軸原点のローカル座標) ----
DECK_BOTTOM = d("deck_bottom", D["shell_top"] + D["pan_gap"], "デッキ下面の高さ (シェル天面との間は摺動パッド)")
DECK_TOP = d("deck_top", DECK_BOTTOM + D["deck_t"], "デッキ上面の高さ")
SERVO_CX = d("servo_cx", -SV["shaft_offset"], "パンサーボ中心の x")
PAN_SERVO_BOTTOM = d("pan_servo_bottom", D["flange_z"] - SV["flange_from_bottom"], "パンサーボ底面の高さ")
PAN_SHAFT_TIP = d("pan_shaft_tip", PAN_SERVO_BOTTOM + SV["shaft_tip"], "パンサーボ軸の先端の高さ")
PAN_HORN_TOP = d("pan_horn_top", PAN_SHAFT_TIP + D["horn_top_above_tip"], "パンのホーン上面の高さ (実物で要実測)")
HUB_H = d("hub_h", DECK_BOTTOM - PAN_HORN_TOP, "デッキ裏のホーン座の高さ")
AXIS_FB = d("axis_fb", -D["axis_back"], "チルト軸の y (スマホの中心面が y=0)")
AX = [0, AXIS_FB, D["axis_h"]]
PHONE_BACK = d("phone_back", D["axis_back"] - PH["t"] / 2, "チルトローカルでスマホ背面の y")
PHONE_FRONT = d("phone_front", PHONE_BACK + PH["t"], "チルトローカルでスマホ前面の y")
NECK_A = radians(D["neck_ang"])
DECK_Z = d("deck_z", DECK_TOP - D["axis_h"], "チルトローカルでデッキ上面の z")
# 首 (パン側) の「サーボ座標」: 原点 = チルト軸、x = サーボ軸 (+X)、z = 首に沿って上。左右の耳の外面が x=0 について対称
TILT_BODY_X0 = d("tilt_body_x0", (D["servo_wire_space"] + D["cover_t"] + D["cover_gap"] - SV["shaft_tip"]
                                  - D["horn_top_above_tip"] + D["horn_cb_depth"]) / 2, "チルトサーボ底面の x")
TILT_BODY_X1 = d("tilt_body_x1", TILT_BODY_X0 + SV["body_h"], "チルトサーボのボディ上面の x")
TILT_FLANGE_X = d("tilt_flange_x", TILT_BODY_X0 + SV["flange_from_bottom"], "チルトサーボのフランジ下面の x")
TILT_ZC = d("tilt_zc", -SV["shaft_offset"], "チルトサーボのボディ中心の z (首に沿って下へ寄る)")
HORN_TOP_X = d("horn_top_x", TILT_BODY_X0 + SV["shaft_tip"] + D["horn_top_above_tip"], "チルトのホーン上面 = 右の耳の座ぐり底")
EAR_R_X0 = d("ear_r_x0", HORN_TOP_X - D["horn_cb_depth"], "右の耳の内面")
EAR_R_X1 = d("ear_r_x1", EAR_R_X0 + D["ear_t"], "右の耳の外面")
COVER_X1 = d("cover_x1", TILT_BODY_X0 - D["servo_wire_space"], "横蓋の内面 = 首本体の左面")
COVER_X0 = d("cover_x0", COVER_X1 - D["cover_t"], "横蓋の外面")
EAR_L_X1 = d("ear_l_x1", COVER_X0 - D["cover_gap"], "左の耳の内面")
EAR_L_X0 = d("ear_l_x0", EAR_L_X1 - D["ear_t"], "左の耳の外面 (ピン頭の座面)")
NECK_X1 = d("neck_x1", EAR_R_X0 - D["right_wall_gap"], "首の右面")
POCKET_X1 = d("pocket_x1", TILT_BODY_X1 + D["pocket_top_clr"], "サーボポケットの奥 (+X 側)")
FLANGE_HALF = d("flange_half", (SV["flange_l"] + D["recess_clr"]) / 2, "フランジの穴の半長")
NECK_TOP = d("neck_top", TILT_ZC + FLANGE_HALF + D["housing_end_wall"], "首の上端 (サーボ座標の z)")
NECK_LEN = d("neck_len", (D["axis_h"] - DECK_TOP) / cos(NECK_A) + 40, "首の柱を切る前の長さ (デッキより下まで)")
JAW_IN = d("jaw_in", PH["w"] / 2 - D["clip_squeeze"], "顎の内面 (外したとき)")
JAW_OUT = d("jaw_out", JAW_IN + D["jaw_t"], "顎の外面")
CLIP_Y0 = d("clip_y0", PHONE_BACK - D["bar_t"], "背中のバーの後ろ面")
CLIP_Y1 = d("clip_y1", PHONE_FRONT + D["claw_clr"] + D["claw_t"], "前爪の前面")
CLIP_Z0 = d("clip_z0", -D["grip"] - D["hook_t"], "下受けの下面")
FOOT_Y0 = d("foot_y0", DECK_Z * tan(NECK_A) - D["neck_half_t"] / cos(NECK_A) - D["foot_margin"], "首の足の後ろ端")
FOOT_Y1 = d("foot_y1", (DECK_Z + D["foot_t"]) * tan(NECK_A) + D["neck_half_t"] / cos(NECK_A) + D["foot_front_margin"],
            "首の足の前端")
FOOT_X0 = d("foot_x0", COVER_X0 - D["foot_wing"], "首の足の左端")
FOOT_X1 = d("foot_x1", NECK_X1 + D["foot_wing"], "首の足の右端")
FOOT_SCREWS = [((FOOT_X0 + COVER_X0) / 2, (FOOT_Y0 + FOOT_Y1) / 2),     # 足のネジ (チルトローカル x, y)
               ((NECK_X1 + FOOT_X1) / 2, (FOOT_Y0 + FOOT_Y1) / 2)]
WIRE_X = d("wire_x", COVER_X1 + D["wire_ch_w"] / 2, "線の溝の中心 x")
WIRE_EXIT_Y = d("wire_exit_y", DECK_Z * tan(NECK_A), "線の溝がデッキ上面に出る y")
SHELL_BOSSES = [(1, 0), (0, 1), (-1, 0), (0, -1)]

# ---- コマンドのヘルパー (形の欄は式、辺の pick は数値) ----
_names = set()


def named(p, name):
    if name:
        assert name not in _names, f"機能名が重複: {name}"
        _names.add(name)
        p["name"] = name
    return p


def vec(v):
    return [expr(x) for x in v]


def pick(v):
    return [round(val(x), 6) for x in v]


def box(body=None, corner=None, size=None, op=None, name=None):
    p = {"corner": vec(corner), "length": expr(size[0]), "width": expr(size[1]), "height": expr(size[2])}
    if body:
        p["body_name"] = body
    if op:
        p["operation"] = op
    return {"command": "solid.box", "params": named(p, name)}


def cyl(body=None, base=None, dia=None, h=None, axis=None, op=None, name=None):
    p = {"base": vec(base), "diameter": expr(dia), "height": expr(h)}
    if body:
        p["body_name"] = body
    if axis:
        p["axis"] = axis
    if op:
        p["operation"] = op
    return {"command": "solid.cylinder", "params": named(p, name)}


def soften(body, points, size, chamfer=False, chain=True, name=None):
    p = {"body": body, "edges": [pick(pt) for pt in points], ("distance" if chamfer else "radius"): expr(size)}
    if not chain:
        p["tangent_chain"] = False
    return {"command": "solid.chamfer" if chamfer else "solid.fillet", "params": named(p, name)}


def move(bodies, name=None, **params):
    p = {"bodies": list(bodies)}
    for k, v in params.items():
        p[k] = vec(v) if k == "translate" else (expr(v) if k == "angle" else v)
    return {"command": "solid.move", "params": named(p, name)}


def magnitude(v):
    """寸法に入れる大きさ (寸法は符号を持たない)。負の値は式の先頭の - を外して読みやすくする"""
    if not isinstance(v, Q):
        return abs(v)
    if val(v) >= 0:
        return v
    if v.expression.startswith("-") and v._precedence == 3:
        return Q(-v.value, v.expression[1:], v.is_angle)
    return -v


def poly_sketch(plane, offset, pts, name):
    """直線の多角形のスケッチ。頂点ごとに原点からの横・縦の寸法 (式) を付けて dof 0 にする。
    寸法は符号を持たないので、頂点は今の値の側に描き、その側に保たれる"""
    cmds = [{"command": "sketch.create", "params": named({"plane": plane, "offset": expr(offset)}, name)}]
    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        cmds.append({"command": "sketch.line", "params": {"points": [pick(a), pick(b)]}})
    for i, (x, y) in enumerate(pts, 1):
        for kind, v in (("horizontal", x), ("vertical", y)):
            cmds.append({"command": "sketch.dimension",
                         "params": {"entities": ["origin", f"l{i}.start"], "type": kind, "value": expr(magnitude(v))}})
    cmds.append({"command": "sketch.finish", "params": {}})
    return cmds


def script(body, cmds):
    """join も cut も対象ボディを明示する (1 つの設計に全部品を並べても他部品を削らないように)"""
    for c in cmds:
        if c["params"].get("operation") in ("join", "cut"):
            c["params"].setdefault("targets", [body])
    return cmds


def through_depth(r_in, far_edge, margin=1.0):
    """円弧の壁を確実に抜く切り込みの内端 (中心からの距離)。far_edge は開口の端の、中心線からの最大距離"""
    return sqrt(r_in ** 2 - far_edge ** 2) - margin


# ================= 部品 (build.py のビルダーと同じ形。ローカル座標で作り、最後に組立の位置へ動かす) =================

def build_base_shell():
    r_out, r_in = D["base_d"] / 2, D["base_d"] / 2 - D["shell_wall"]
    col_h = D["shell_top"] - D["shell_wall"] - D["plate_t"]      # 天板まで届く柱 (逆さ印刷でサポート不要)
    br, bw = D["shell_boss_r"], D["boss_web_w"]
    cmds = [
        cyl("BaseShell", [0, 0, D["plate_t"]], D["base_d"], D["shell_top"] - D["plate_t"], name="シェル 外形"),
        cyl(base=[0, 0, D["plate_t"]], dia=2 * r_in, h=col_h, op="cut", name="シェル 中を抜く"),
        cyl(base=[0, 0, D["shell_top"] - 5], dia=D["shell_top_hole_d"], h=8, op="cut", name="シェル 天面の穴"),
    ]
    for i, (ux, uy) in enumerate(SHELL_BOSSES, 1):
        cmds.append(cyl(base=[ux * br, uy * br, D["plate_t"]], dia=D["boss_d"], h=col_h, op="join", name=f"シェル 柱{i}"))
        web = r_in + 1 - br                                      # 柱から壁の中まで届くつなぎ
        if ux:
            x0 = br if ux > 0 else -(br + web)
            cmds.append(box(corner=[x0, -bw / 2, D["plate_t"]], size=[web, bw, col_h], op="join", name=f"シェル 柱{i}のつなぎ"))
        else:
            y0 = br if uy > 0 else -(br + web)
            cmds.append(box(corner=[-bw / 2, y0, D["plate_t"]], size=[bw, web, col_h], op="join", name=f"シェル 柱{i}のつなぎ"))
    for i, (ux, uy) in enumerate(SHELL_BOSSES, 1):
        cmds.append(cyl(base=[ux * br, uy * br, 0], dia=D["boss_pilot_d"], h=16, op="cut", name=f"シェル 柱{i}の下穴"))
    # ATOM の USB 開口 (左側面) と予備スロット (背面)。円弧の壁を確実に抜く深さまで切る
    y0, y1 = D["usb_fb_center"] - D["usb_w"] / 2, D["usb_fb_center"] + D["usb_w"] / 2
    x_in = through_depth(r_in, qmax(qabs(y0), qabs(y1)))
    cmds.append(box(corner=[-r_out - 2, y0, D["usb_z"]], size=[r_out + 2 - x_in, D["usb_w"], D["usb_h"]], op="cut",
                    name="シェル USB の開口"))
    sx0, sx1 = D["slot_x"] - D["shell_slot_w"] / 2, D["slot_x"] + D["shell_slot_w"] / 2
    y_in = through_depth(r_in, qmax(qabs(sx0), qabs(sx1)))
    cmds.append(box(corner=[sx0, -r_out - 1, D["slot_z"]], size=[D["shell_slot_w"], r_out + 1 - y_in, D["slot_h"]], op="cut",
                    name="シェル 背面のスロット"))
    # 仕上げ: 柱のつなぎと壁の境目、柱・壁と天井の内角を丸める。天面 (逆さ印刷でベッド側) の外周と穴は面取り
    xw = sqrt(r_in ** 2 - (bw / 2) ** 2)
    seams = [[ux * xw + uy * s * bw / 2, uy * xw + ux * s * bw / 2, D["plate_t"] + col_h / 2]
             for ux, uy in SHELL_BOSSES for s in (1, -1)]
    cmds += [soften("BaseShell", seams, 3, name="シェル つなぎの丸め"),
             soften("BaseShell", [[br - D["boss_d"] / 2, 0, D["plate_t"] + col_h]], 2, name="シェル 天井の内角"),
             soften("BaseShell", [[r_out, 0, D["shell_top"]], [D["shell_top_hole_d"] / 2, 0, D["shell_top"]]], 1, chamfer=True,
                    name="シェル 天面の面取り"),
             soften("BaseShell", [[r_out, 0, D["plate_t"]]], 1, name="シェル 下の縁")]
    return script("BaseShell", cmds)


def build_bottom_plate():
    br = D["shell_boss_r"]
    mb_y0 = D["stack_z"] - MB["w"] / 2
    cmds = [cyl("BottomPlate", [0, 0, 0], D["plate_d"], D["plate_t"], name="底板 外形")]
    for i, (ux, uy) in enumerate(SHELL_BOSSES, 1):
        # ネジ頭の座ぐり。通し穴は座ぐりの天井から 1 層 (plate_cb_membrane) 上で始め、天井を犠牲膜にする
        hole_z = D["plate_cb_depth"] + D["plate_cb_membrane"]
        cmds.append(cyl(base=[ux * br, uy * br, -1], dia=D["plate_cb_d"], h=D["plate_cb_depth"] + 1, op="cut", name=f"底板 座ぐり{i}"))
        cmds.append(cyl(base=[ux * br, uy * br, hole_z], dia=D["plate_hole_d"], h=D["plate_t"] + 2 - hole_z, op="cut",
                        name=f"底板 ネジ穴{i}"))
    # スタックの位置決め: 後ろレール + 両端リップ (前はサドル壁が受ける)。スタックは底板に直置き
    cmds.append(box(corner=[-D["rail_half_l"], mb_y0 - D["stack_clr"] - D["rail_t"], D["plate_t"]],
                    size=[2 * D["rail_half_l"], D["rail_t"], D["lip_h"]], op="join", name="底板 後ろレール"))
    for s, side in ((1, "右"), (-1, "左")):
        x0 = MB["l"] / 2 + D["stack_clr"] if s > 0 else -MB["l"] / 2 - D["stack_clr"] - D["lip_t"]
        cmds.append(box(corner=[x0, mb_y0 + D["lip_inset"], D["plate_t"]],
                        size=[D["lip_t"], MB["w"] - 2 * D["lip_inset"], D["lip_h"]], op="join", name=f"底板 {side}のリップ"))
    # パンサーボのフランジ吊りサドル
    cmds.append(box(corner=[SERVO_CX - D["saddle_base_l"] / 2, -D["saddle_base_w"] / 2, D["plate_t"]],
                    size=[D["saddle_base_l"], D["saddle_base_w"], D["saddle_base_h"]], op="join", name="底板 サドルの台"))
    wall_z = D["plate_t"] + D["saddle_base_h"]
    for i, span in enumerate(D["saddle_walls"], 1):
        cmds.append(box(corner=[SERVO_CX + span[0], -D["saddle_wall_w"] / 2, wall_z],
                        size=[span[1] - span[0], D["saddle_wall_w"], D["flange_z"] - wall_z], op="join", name=f"底板 サドルの壁{i}"))
    for s, side in ((1, "右"), (-1, "左")):
        ear_x = SERVO_CX + s * SV["ear_pitch"] / 2
        cmds.append(box(corner=[ear_x - D["slot_l"] / 2, -D["slot_w"] / 2, D["flange_z"] - D["slot_depth"]],
                        size=[D["slot_l"], D["slot_w"], D["slot_depth"] + 2], op="cut", name=f"底板 サーボの耳のネジ溝 {side}"))
    for i, span in enumerate(D["saddle_walls"], 1):                     # サーボ線の出口 (どちらの端から出ても通るよう両壁)
        cmds.append(box(corner=[SERVO_CX + span[0] - 0.5, -D["saddle_notch_w"] / 2, wall_z],
                        size=[span[1] - span[0] + 1, D["saddle_notch_w"], D["saddle_notch_h"]], op="cut", name=f"底板 線の出口{i}"))
    # シェルの位置決めタブ: シェル内壁に沿う円弧。柱 (0/90/180/270°) とスタックの角を避けた角度に置く
    r_out = D["base_d"] / 2 - D["shell_wall"] - D["ring_clr"]
    r_in = r_out - D["ring_t"]
    cmds.append({"command": "sketch.create", "params": named({"plane": "XY", "offset": expr(D["plate_t"])}, "底板 タブのスケッチ")})

    def pt(r, a):
        return [r * cos(a), r * sin(a)]
    for a in D["ring_tabs"]:
        a0, a1 = a - D["ring_tab_span"] / 2, a + D["ring_tab_span"] / 2
        cmds += [{"command": "sketch.arc.three_point", "params": {"start": vec(pt(r_out, a0)), "through": vec(pt(r_out, a)),
                                                                  "end": vec(pt(r_out, a1))}},
                 {"command": "sketch.arc.three_point", "params": {"start": vec(pt(r_in, a0)), "through": vec(pt(r_in, a)),
                                                                  "end": vec(pt(r_in, a1))}},
                 {"command": "sketch.line", "params": {"points": [pick(pt(r_in, a0)), pick(pt(r_out, a0))]}},
                 {"command": "sketch.line", "params": {"points": [pick(pt(r_in, a1)), pick(pt(r_out, a1))]}}]
    cmds.append({"command": "sketch.finish", "params": {}})
    cmds.append({"command": "solid.extrude", "params": named({"distance": expr(D["ring_h"]), "operation": "join"}, "底板 タブ")})
    cmds.append(soften("BottomPlate", [[r_out * cos(a), r_out * sin(a), D["plate_t"] + D["ring_h"]] for a in D["ring_tabs"]],
                       0.5, chamfer=True, name="底板 タブの入口"))
    r = D["plate_d"] / 2
    cmds += [soften("BottomPlate", [[r, 0, D["plate_t"]]], 1, name="底板 上の縁"),
             soften("BottomPlate", [[r, 0, 0]], 0.6, chamfer=True, name="底板 ベッド側の面取り")]
    return script("BottomPlate", cmds)


def build_pan_deck():
    """ローカル Z=0 がデッキ下面 (世界では deck_bottom)"""
    cmds = [
        cyl("PanDeck", [0, 0, 0], D["base_d"], D["deck_t"], name="デッキ 外形"),
        cyl(base=[0, 0, -HUB_H], dia=D["hub_d"], h=HUB_H, op="join", name="デッキ ホーン座"),
        cyl(base=[0, 0, -HUB_H - 1], dia=D["horn_access_d"], h=D["deck_t"] + HUB_H + 2, op="cut", name="デッキ 中心ネジの工具穴"),
    ]
    hr = D["horn_hole_r"]
    for i, (hx, hy) in enumerate([(hr, 0), (-hr, 0), (0, hr), (0, -hr)], 1):
        cmds.append(cyl(base=[hx, hy, -HUB_H - 1], dia=D["horn_hole_d"], h=6, op="cut", name=f"デッキ ホーンの穴{i}"))
    for i, (fx, fy) in enumerate(FOOT_SCREWS, 1):
        cmds.append(cyl(base=[fx, AXIS_FB + fy, D["deck_t"] - 5], dia=D["neck_pilot_d"], h=6, op="cut", name=f"デッキ 首の足の下穴{i}"))
    wy = AXIS_FB + WIRE_EXIT_Y
    cmds.append(cyl(base=[WIRE_X, wy, -2], dia=D["cable_hole_d"], h=D["deck_t"] + 4, op="cut", name="デッキ 線の穴"))
    # 裏の溝: 穴から中心へ向かって、シェル天面の穴 (半径 39) の内側まで線を逃がす
    cmds.append(box(corner=[WIRE_X - D["groove_w"] / 2, wy, -1], size=[D["groove_w"], D["groove_len"], 1 + D["groove_depth"]],
                    op="cut", name="デッキ 裏の溝"))
    r = D["base_d"] / 2
    cmds += [soften("PanDeck", [[r, 0, D["deck_t"]]], 1, chamfer=True, name="デッキ 上の縁の面取り"),
             soften("PanDeck", [[r, 0, 0]], 1, name="デッキ 下の縁")]
    return script("PanDeck", cmds)


def neck_column(body, x0, x1, outer_x, label):
    """首の柱 (サーボ座標)。上端の 2 辺を丸め、外側 (outer_x の面) の長い 2 辺を面取りする"""
    t = D["neck_half_t"]
    zm = NECK_TOP - NECK_LEN / 2
    return [box(body, [x0, -t, NECK_TOP - NECK_LEN], [x1 - x0, 2 * t, NECK_LEN], name=f"{label} 柱"),
            soften(body, [[(x0 + x1) / 2, t, NECK_TOP], [(x0 + x1) / 2, -t, NECK_TOP]], D["neck_top_r"], name=f"{label} 上端の丸め"),
            soften(body, [[outer_x, t, zm], [outer_x, -t, zm]], D["neck_edge_r"], chamfer=True, name=f"{label} 外側の面取り")]


def tilt_neck(body, label):
    """サーボ座標で作った形を、首の傾きに回す"""
    return move([body], axis=[1, 0, 0], origin=[0, 0, 0], angle=-D["neck_ang"], name=f"{label} 首の傾きに回す")


def build_neck():
    """首 (パン側)。ローカル原点 = チルト軸。サーボを左 (-X) から入れ、フランジを段で受け、横蓋の舌で押さえる"""
    half_l, half_w = D["pocket_l"] / 2, D["pocket_w"] / 2
    fx1 = TILT_FLANGE_X + SV["flange_t"] + D["flange_slot_clr"] / 2
    boss_d = SV["boss_d"] + D["boss_slot_clr"]
    cw, ch = D["wire_ch_w"], D["wire_ch_h"]
    cmds = neck_column("Neck", COVER_X1, NECK_X1, NECK_X1, "首") + [
        box(corner=[COVER_X1 - 1, -half_w, TILT_ZC - FLANGE_HALF], size=[fx1 - COVER_X1 + 1, 2 * half_w, 2 * FLANGE_HALF], op="cut",
            name="首 フランジの穴"),
        box(corner=[COVER_X1 - 1, -half_w, TILT_ZC - half_l], size=[POCKET_X1 - COVER_X1 + 1, 2 * half_w, 2 * half_l], op="cut",
            name="首 サーボポケット"),
        cyl(base=[POCKET_X1 - 0.1, 0, 0], dia=boss_d, h=NECK_X1 - POCKET_X1 + 1.1, axis="X", op="cut", name="首 ボスの穴"),
        box(corner=[COVER_X1 - 1, -ch / 2, NECK_TOP - NECK_LEN - 1], size=[cw + 1, ch, NECK_LEN + TILT_ZC - FLANGE_HALF + 1.5],
            op="cut", name="首 線の溝"),
    ]
    for i, (sz, sy) in enumerate(D["cover_screws"], 1):
        cmds.append(cyl(base=[COVER_X1 - 1, sy, sz], dia=D["cover_pilot_d"], h=D["cover_pilot_depth"] + 1, axis="X", op="cut",
                        name=f"首 横蓋のネジの下穴{i}"))
    cmds.append(tilt_neck("Neck", "首"))
    # ここからチルトローカル (世界と平行)
    cmds += [
        box(corner=[FOOT_X0, FOOT_Y0, DECK_Z], size=[FOOT_X1 - FOOT_X0, FOOT_Y1 - FOOT_Y0, D["foot_t"]], op="join", name="首 足"),
        box(corner=[-60, -80, DECK_Z - 60], size=[120, 160, 60], op="cut", name="首 デッキ上面より下を落とす"),
        box(corner=[COVER_X1 - 1, WIRE_EXIT_Y - ch / 2 / cos(NECK_A) - tan(NECK_A), DECK_Z - 1],
            size=[cw + 1, ch / cos(NECK_A) + (D["foot_t"] + 2) * tan(NECK_A), D["foot_t"] + 2], op="cut", name="首 線の溝の出口"),
    ]
    for i, (fx, fy) in enumerate(FOOT_SCREWS, 1):
        cmds.append(cyl(base=[fx, fy, DECK_Z - 1], dia=D["neck_hole_d"], h=D["foot_t"] + 2, op="cut", name=f"首 足のネジ穴{i}"))
    ft = D["foot_t"] / 2
    cmds.append(soften("Neck", [[FOOT_X0, FOOT_Y0, DECK_Z + ft], [FOOT_X0, FOOT_Y1, DECK_Z + ft],
                                [FOOT_X1, FOOT_Y0, DECK_Z + ft], [FOOT_X1, FOOT_Y1, DECK_Z + ft]], D["foot_corner_r"], name="首 足の角"))
    cmds = script("Neck", cmds)
    # 足の後ろ角をデッキの縁の 1mm 内側で落とす: 足の高さの板から円を抜いた「外側の輪」を作り、首から引く
    r_keep = D["base_d"] / 2 - 1
    cmds += [
        box("FootTrim", [-80, -AXIS_FB - 80, DECK_Z - 1], [160, 160, D["foot_t"] + 2], name="首 足を落とす板"),
        {"command": "solid.cylinder", "params": named({"base": vec([0, -AXIS_FB, DECK_Z - 2]), "diameter": expr(2 * r_keep),
                                                       "height": expr(D["foot_t"] + 4), "operation": "cut", "targets": ["FootTrim"]},
                                                      "首 足を落とす板の内側")},
        {"command": "solid.combine", "params": named({"target": "Neck", "tools": ["FootTrim"], "operation": "cut"}, "首 足の後ろ角を落とす")},
    ]
    top, ym = DECK_Z + D["foot_t"], (FOOT_Y0 + FOOT_Y1) / 2
    yc = top * tan(NECK_A)
    hw = D["neck_half_t"] / cos(NECK_A)
    cmds.append(soften("Neck", [[2, yc + hw, top], [2, yc - hw, top]], D["neck_root_r"], chain=False, name="首 付け根の丸め"))
    cmds.append(soften("Neck", [[FOOT_X0, ym, top], [FOOT_X1, ym, top], [0, FOOT_Y1, top]], D["foot_edge_r"], name="首 足の上の縁"))
    return cmds


def build_neck_cover():
    """首の横蓋 (パン側)。サーボの底を舌で押さえ、左のピンを受ける穴を持つ。ネジ 2 本で首に留める"""
    clr = 0.2
    cmds = neck_column("NeckCover", COVER_X0, COVER_X1, COVER_X0, "横蓋") + [
        box(corner=[COVER_X1, -SV["body_w"] / 2 + clr, TILT_ZC - SV["body_l"] / 2 + clr],
            size=[TILT_BODY_X0 - clr - COVER_X1, SV["body_w"] - 2 * clr, SV["body_l"] - 2 * clr], op="join", name="横蓋 舌"),
        cyl(base=[COVER_X0 - 1, 0, 0], dia=D["cover_hole_d"], h=D["cover_hole_depth"] + 1, axis="X", op="cut", name="横蓋 ピンの軸受け"),
    ]
    for i, (sz, sy) in enumerate(D["cover_screws"], 1):
        cmds.append(cyl(base=[COVER_X0 - 1, sy, sz], dia=D["cover_screw_d"], h=D["cover_t"] + 2, axis="X", op="cut",
                        name=f"横蓋 ネジ穴{i}"))
    cmds.append(tilt_neck("NeckCover", "横蓋"))
    cmds.append(box(corner=[-60, -80, DECK_Z + D["foot_t"] - 60], size=[120, 160, 60], op="cut", name="横蓋 足の上面より下を落とす"))
    return script("NeckCover", cmds)


def ear_web(x0, label):
    """耳の板 (YZ の多角形を X へ ear_t 押し出す)。軸のまわりの円から背中のバーの上端まで斜めに上がる"""
    r, y0, zt = D["ear_r"], CLIP_Y0, D["clip_top"]
    pts = [(-r, 0), (PHONE_BACK, 0), (PHONE_BACK, zt), (y0, zt)]
    return poly_sketch("YZ", x0, pts, f"{label}の板のスケッチ") + [
        {"command": "solid.extrude", "params": named({"distance": expr(D["ear_t"]), "operation": "join"}, f"{label}の板")}]


def build_clip():
    """頭 (チルト側)。スマホを左右の顎で挟むクリップ。ローカル原点 = チルト軸。印刷する形 (締め代 clip_squeeze 込み)"""
    y0, y1, z0, zt = CLIP_Y0, CLIP_Y1, CLIP_Z0, D["clip_top"]
    cmds = [box("Clip", [-JAW_OUT, y0, D["bar_z0"]], [2 * JAW_OUT, PHONE_BACK - y0, zt - D["bar_z0"]], name="クリップ 背中のバー")]
    for s, side in ((1, "右"), (-1, "左")):
        def xs(a, b):                                   # 右側の [a, b] を s で左右に写す
            return (a, b) if s > 0 else (-b, -a)
        jx = xs(JAW_IN, JAW_OUT)
        cx = xs(JAW_IN - D["claw_w"], JAW_IN)
        hx = xs(D["hook_x_in"], JAW_IN)
        cmds += [
            box(corner=[jx[0], y0, z0], size=[jx[1] - jx[0], y1 - y0, zt - z0], op="join", name=f"クリップ {side}の顎"),
            box(corner=[cx[0], y1 - D["claw_t"], z0], size=[cx[1] - cx[0], D["claw_t"], zt - z0], op="join", name=f"クリップ {side}の前爪"),
            box(corner=[hx[0], y0, z0], size=[hx[1] - hx[0], y1 - y0, D["hook_t"]], op="join", name=f"クリップ {side}の下受け"),
        ]
        ex = xs(EAR_R_X0, EAR_R_X1)
        cmds += ear_web(ex[0], f"クリップ {side}の耳")   # 耳の板を先に足す (円柱だけ先だとバーに触れず、途中で 2 つに分かれる)
        cmds.append(cyl(base=[ex[0], 0, 0], dia=2 * D["ear_r"], h=D["ear_t"], axis="X", op="join", name=f"クリップ {side}の耳"))
    cmds += [
        cyl(base=[EAR_R_X0 - 1, 0, 0], dia=D["horn_cb_d"], h=D["horn_cb_depth"] + 1, axis="X", op="cut", name="クリップ ホーンの座ぐり"),
        cyl(base=[EAR_R_X0 - 1, 0, 0], dia=D["horn_screw_access_d"], h=D["ear_t"] + 2, axis="X", op="cut", name="クリップ 中心ネジの工具穴"),
        cyl(base=[EAR_L_X0 - 1, 0, 0], dia=D["ear_pin_hole_d"], h=D["ear_t"] + 2, axis="X", op="cut", name="クリップ ピンの圧入穴"),
    ]
    # ホーンの腕ネジ (M2×4) は耳の外 (+X) から、耳の通し穴を通してホーンの穴へ締める (内側からだとドライバが左の耳に当たる)
    pr = D["horn_pilot_r"]
    for i, (py, pz) in enumerate([(pr, 0), (-pr, 0), (0, pr), (0, -pr)], 1):
        cmds.append(cyl(base=[HORN_TOP_X - 0.5, py, pz], dia=D["horn_screw_hole_d"], h=EAR_R_X1 - HORN_TOP_X + 1.5, axis="X", op="cut",
                        name=f"クリップ ホーンの腕ネジの穴{i}"))
    # 仕上げ: 顎の外側の縦の角と下の縁、前爪の内側の角、耳の外側の縁を丸める。上端は逆さ印刷でベッドに着くので角のまま
    zm, yc = (z0 + zt) / 2, (y0 + y1) / 2
    r = D["clip_edge_r"]
    cmds += [
        soften("Clip", [[s * JAW_OUT, y, zm] for s in (1, -1) for y in (y0, y1)], r, name="クリップ 顎の縦の角"),
        soften("Clip", [[s * JAW_OUT, yc, z0] for s in (1, -1)], r, name="クリップ 顎の下の縁"),
        soften("Clip", [[s * (JAW_IN - D["claw_w"]), y1 - D["claw_t"], zm] for s in (1, -1)], 0.5, name="クリップ 前爪の内側の角"),
        soften("Clip", [[EAR_R_X1, 0, -D["ear_r"]], [EAR_L_X0, 0, -D["ear_r"]]], 1, name="クリップ 耳の外側の縁"),
    ]
    return script("Clip", cmds)


def build_pivot_pin():
    """ローカル X=0 がピン頭の座面 (左の耳の外面)。-X 側が頭、+X 側が軸 (横蓋の穴へ)"""
    return script("PivotPin", [
        cyl("PivotPin", [-D["pin_head_t"], 0, 0], D["pin_head_d"], D["pin_head_t"], axis="X", name="ピン 頭"),
        cyl(base=[0, 0, 0], dia=D["pin_d"], h=D["pin_len"], axis="X", op="join", name="ピン 軸"),
        cyl(base=[-D["pin_head_t"] - 1, 0, 0], dia=D["pin_bore_d"], h=D["pin_head_t"] + D["pin_len"] + 2, axis="X", op="cut",
            name="ピン 中の穴"),
    ])


def build_gauge():
    cmds = [box("FitGauge", [0, 0, 0], [G["l"], G["w"], G["t"]], name="ゲージ 板")]
    for i, (cx, off) in enumerate(zip(G["centers"], G["offsets"]), 1):
        sl, sw = D["pocket_l"] + off, D["pocket_w"] + off         # 採用したポケットの内寸のまわりを振る
        cmds.append(box(corner=[cx - sl / 2, (G["w"] - sw) / 2, -2], size=[sl, sw, 10], op="cut", name=f"ゲージ 穴{i}"))
    return script("FitGauge", cmds)


# ---- 購入品のダミー (check_assembly.py と同じ形) ----

def servo(name, label, tilt=False):
    def b(corner, size, op=None, n=None):
        c = box(name, corner, size, op, name=f"{label} {n}")
        if op:
            c["params"]["targets"] = [name]
        return c

    def c(base, dia, h, axis="Z", op=None, n=None):
        cmd = cyl(name, base, dia, h, axis, op, name=f"{label} {n}")
        if op:
            cmd["params"]["targets"] = [name]
        return cmd
    if tilt:
        x, z = TILT_BODY_X0, TILT_ZC
        return [b([x, -SV["body_w"] / 2, z - SV["body_l"] / 2], [SV["body_h"], SV["body_w"], SV["body_l"]], n="ボディ"),
                b([TILT_FLANGE_X, -SV["body_w"] / 2, z - SV["flange_l"] / 2], [SV["flange_t"], SV["body_w"], SV["flange_l"]], "join", "フランジ"),
                c([x + SV["body_h"], 0, 0], SV["boss_d"], SV["boss_top"] - SV["body_h"], "X", "join", "ボス"),
                c([x + SV["boss_top"], 0, 0], SV["shaft_d"], SV["shaft_tip"] - SV["boss_top"], "X", "join", "軸"),
                tilt_neck(name, label)]
    z, x = PAN_SERVO_BOTTOM, SERVO_CX
    return [b([x - SV["body_l"] / 2, -SV["body_w"] / 2, z], [SV["body_l"], SV["body_w"], SV["body_h"]], n="ボディ"),
            b([x - SV["flange_l"] / 2, -SV["body_w"] / 2, D["flange_z"]], [SV["flange_l"], SV["body_w"], SV["flange_t"]], "join", "フランジ"),
            c([0, 0, z + SV["body_h"]], SV["boss_d"], SV["boss_top"] - SV["body_h"], op="join", n="ボス"),
            c([0, 0, z + SV["boss_top"]], SV["shaft_d"], SV["shaft_tip"] - SV["boss_top"], op="join", n="軸")]


def horn(name, label, top, disk_d, axis):
    def p(v):
        return [v, 0, 0] if axis == "X" else [0, 0, v]
    out = [cyl(name, p(top - D["horn_h"]), 7, D["horn_h"], axis, name=f"{label} 筒"),
           cyl(name, p(top - 1.5), disk_d, 1.5, axis, "join", name=f"{label} 円板"),
           cyl(name, p(top - D["horn_h"] - 1), SV["shaft_d"], D["horn_h"] + 2, axis, "cut", name=f"{label} 軸の穴")]
    for c in out[1:]:
        c["params"]["targets"] = [name]
    return out


def purchased():
    """(ボディ名, 組立の位置 (ローカル原点の世界位置), コマンド列)"""
    g = D["grip"]
    y0 = PHONE_BACK + 1.5
    items = [
        ("PanServo", None, servo("PanServo", "パンサーボ")),
        ("MotionBase", None, [box("MotionBase", [-MB["l"] / 2, D["stack_z"] - MB["w"] / 2, D["plate_t"]], [MB["l"], MB["w"], MB["h"]],
                                  name="Motion Base")]),
        ("AtomLite", None, [box("AtomLite", [AT["x"] - AT["l"] / 2, D["stack_z"] - AT["w"] / 2, D["plate_t"] + MB["h"]],
                                [AT["l"], AT["w"], AT["h"]], name="ATOM Lite")]),
        ("PanHorn", None, horn("PanHorn", "パンのホーン", PAN_HORN_TOP, 2 * D["horn_hole_r"] + 4, "Z")),
        ("TiltServo", AX, servo("TiltServo", "チルトサーボ", True)),
        ("TiltHorn", AX, horn("TiltHorn", "チルトのホーン", HORN_TOP_X, 20, "X")),
        ("Phone", AX, [box("Phone", [-PH["w"] / 2, PHONE_BACK, -g], [PH["w"], PH["t"], PH["h"]], name="スマホ")]),
        ("UsbPlug", AX, script("UsbPlug", [box("UsbPlug", [-6, y0, -g - 13], [12, 6.5, 13], name="USB プラグ"),
                                           box("UsbPlug", [6, y0, -g - 13], [D["plug_side_len"], 6.5, 8], "join", name="USB プラグ L 字")])),
    ]
    for i, (fx, fy) in enumerate(FOOT_SCREWS, 1):
        items.append((f"ScrewHead{i}", None, [cyl(f"ScrewHead{i}", [fx, AXIS_FB + fy, DECK_TOP + D["foot_t"]], 6, 3,
                                                  name=f"首の足のネジ頭{i}")]))
    return items


# 印刷部品: (ファイル名, ボディ名, 日本語名, ビルダー, 組立の位置)
PRINTED = [
    ("bottom-plate", "BottomPlate", "底板", build_bottom_plate, None),
    ("base-shell", "BaseShell", "シェル", build_base_shell, None),
    ("pan-deck", "PanDeck", "デッキ", build_pan_deck, [0, 0, DECK_BOTTOM]),
    ("neck", "Neck", "首", build_neck, AX),
    ("neck-cover", "NeckCover", "横蓋", build_neck_cover, AX),
    ("clip", "Clip", "クリップ", build_clip, AX),
    ("pivot-pin", "PivotPin", "ピン", build_pivot_pin, [EAR_L_X0, AXIS_FB, D["axis_h"]]),
]
GAUGE_AT = [0, 80, 0]          # ゲージは組立の外 (後ろ) に置く

BROWSER_GROUPS = [
    ("首から上", [("首", ["Neck", "NeckCover", "TiltServo", "ScrewHead1", "ScrewHead2"]),
                  ("クリップ", ["Clip", "PivotPin", "TiltHorn"]),
                  ("スマホ", ["Phone", "UsbPlug"])]),
    ("首より下", [("パン台", ["PanDeck", "PanHorn", "PanServo"]),
                  ("土台", ["BaseShell", "BottomPlate"]),
                  ("制御基板", ["AtomLite", "MotionBase"])]),
    ("ゲージ", [("フィットゲージ", ["FitGauge"])]),
]


def feature_names(cmds):
    return [c["params"]["name"] for c in cmds if c["params"].get("name")]


def design_commands():
    parts = []          # (フォルダ名, コマンド列)
    for _, body, label, builder, at in PRINTED:
        cmds = builder()
        if at is not None:
            cmds.append(move([body], translate=at, name=f"{label} 組立の位置へ"))
        parts.append((label, cmds))
    for body, at, cmds in purchased():
        if at is not None:
            cmds.append(move([body], translate=at, name=f"{body} 組立の位置へ"))
        parts.append((f"購入品 {body}", cmds))
    g = build_gauge()
    g.append(move(["FitGauge"], translate=GAUGE_AT, name="ゲージ 組立の外へ"))
    parts.append(("フィットゲージ", g))
    cmds = reg.commands()
    for _, c in parts:
        cmds += c
    return cmds, parts


def run(cmds, out):
    with tempfile.TemporaryDirectory(prefix="native-port-") as tmp:
        src = os.path.join(tmp, "port.json")
        res = os.path.join(tmp, "results.json")
        json.dump({"commands": cmds}, open(src, "w"), ensure_ascii=False)
        r = subprocess.run([SC, "run", src, "--save", out, "--results", "--json-out", res, "--quiet"], capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(f"solidcraft-cli run が失敗:\n{r.stderr[-3000:]}")
        return json.load(open(res))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "cad", "sumahho.json"))
    args = ap.parse_args()
    cmds, parts = design_commands()
    # 部品ごとのタイムラインのフォルダと、ボディのグループ (入れ子の親 id は next_id から 1 つずつ振られる)
    results = run(cmds, args.out)
    warn = [(r.get("name"), r["warning"]) for r in results if isinstance(r, dict) and r.get("warning")]
    for w in warn:
        print("WARN", w)
    doc = json.load(open(args.out))
    nid = doc["next_id"]
    extra = []
    for label, c in parts:
        extra.append({"command": "timeline.group", "params": {"name": label, "features": feature_names(c)}})
    nid += len(parts)
    want = []
    for top, subs in BROWSER_GROUPS:
        extra.append({"command": "browser.group", "params": {"folder": "bodies", "name": top}})
        parent = nid + len(want)
        want.append((top, None, []))
        for name, bodies in subs:
            extra.append({"command": "browser.group", "params": {"parent": parent, "name": name, "items": bodies}})
            want.append((name, parent, bodies))
    results = run(cmds + extra, args.out)
    doc = json.load(open(args.out))
    got = sorted((g["name"], g.get("parent"), g["items"]) for g in doc.get("browser_groups", []))
    assert got == sorted(want), f"ボディのグループが思った形にならない: {got}"
    print(f"wrote {os.path.relpath(args.out, ROOT)}: パラメータ {len(doc['params'])}、機能 {len(doc['features'])}、"
          f"警告 {len(warn)}")


if __name__ == "__main__":
    main()
