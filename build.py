#!/usr/bin/env python3
"""スマッホチャンの生成スクリプト。

params.json を正本として、次を全部生成する:
  - cad/parts/*.json と cad/fit-gauge-servo.json (SolidCraft 用) + STL/.sc
  - simulator.html / showcase.html の GENERATED ブロック (P と PART_META)
  - MECHANISM.md の GENERATED ブロック (主要寸法表)
  - mechanism.svg
  - viewer-mesh.js (印刷部品の CAD メッシュをビューア用に間引いたもの。viewer_mesh.py を uv で実行)
  - cad/assembly.sc (組立の全体。SolidCraft アプリで開く用)

使い方: python3 build.py            (最後に check_assembly.py の組立チェックも走る)
        python3 build.py --no-check  (生成だけ)
SolidCraft CLI の場所は環境変数 SOLIDCRAFT で上書きできる。
"""
import contextlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SC = (os.environ.get("SOLIDCRAFT") or shutil.which("solidcraft-cli") or os.path.expanduser(
    "~/workspace/tools/solidcraft/solidcraft-0.44.1-linux-x86_64/bin/solidcraft-cli"))

P = json.load(open(os.path.join(ROOT, "params.json")))
PH, SV, MB, AT, D, G = P["phone"], P["servo"], P["motion_base"], P["atom"], P["design"], P["gauge"]

# ---- 派生値 (高さは世界座標、チルト部はチルト軸原点のローカル座標) ----
DECK_BOTTOM = D["shell_top"] + D["pan_gap"]          # 41 (シェル天面との間は摺動パッド)
DECK_TOP = DECK_BOTTOM + D["deck_t"]                 # 48
SERVO_CX = -SV["shaft_offset"]                       # -5.5 (パンサーボ中心)
PAN_SERVO_BOTTOM = D["flange_z"] - SV["flange_from_bottom"]  # 9.5
PAN_SHAFT_TIP = PAN_SERVO_BOTTOM + SV["shaft_tip"]   # 39
PAN_HORN_TOP = PAN_SHAFT_TIP + D["horn_top_above_tip"]       # 40 (ホーン上面。実物で要実測)
HUB_H = DECK_BOTTOM - PAN_HORN_TOP                   # 1.0 (デッキ裏のホーン座の高さ)
AXIS_FB = -D["axis_back"]                            # -20.75 (チルト軸の Y。スマホの中心面が Y=0 に来る)
AX = [0, AXIS_FB, D["axis_h"]]                       # チルト軸原点の世界座標
PHONE_BACK = D["axis_back"] - PH["t"] / 2            # 16 (チルトローカルでスマホ背面の y。サーボの耳を切らずに首を収める距離)
PHONE_FRONT = PHONE_BACK + PH["t"]                   # 25.5
NECK_A = math.radians(D["neck_ang"])                 # 首は真下から後ろへ neck_ang 傾く
DECK_Z = DECK_TOP - D["axis_h"]                      # -44 (チルトローカルでデッキ上面の z)
# ---- 首 (パン側) の「サーボ座標」: 原点 = チルト軸、x = サーボ軸 (+X)、z = 首に沿って上 (軸側)、回すと首の傾きになる ----
# X 方向の並び (左から): 左の耳 | 隙間 (ホーンを差す移動量) | 横蓋 | 線の逃げ | サーボ | 右の壁 | 隙間 | 右の耳 (ホーンの座ぐり)
# 左右の耳の外面が X=0 について対称になるようにサーボ底面の位置を決める
TILT_BODY_X0 = (D["servo_wire_space"] + D["cover_t"] + D["cover_gap"] - SV["shaft_tip"]
                - D["horn_top_above_tip"] + D["horn_cb_depth"]) / 2               # -8.25 (サーボ底面)
TILT_BODY_X1 = TILT_BODY_X0 + SV["body_h"]                                         # 14.25 (ボディ上面)
TILT_FLANGE_X = TILT_BODY_X0 + SV["flange_from_bottom"]                            # 7.5 (フランジ下面)
TILT_ZC = -SV["shaft_offset"]                                                      # -5.5 (ボディ中心。首に沿って下へ寄る)
HORN_TOP_X = TILT_BODY_X0 + SV["shaft_tip"] + D["horn_top_above_tip"]              # 22.25 (ホーン上面 = 右の耳の座ぐり底)
EAR_R_X0 = HORN_TOP_X - D["horn_cb_depth"]                                         # 18.75 (右の耳の内面)
EAR_R_X1 = EAR_R_X0 + D["ear_t"]                                                   # 24.75
COVER_X1 = TILT_BODY_X0 - D["servo_wire_space"]                                    # -10.25 (横蓋の内面 = 首本体の左面)
COVER_X0 = COVER_X1 - D["cover_t"]                                                 # -14.25 (横蓋の外面)
EAR_L_X1 = COVER_X0 - D["cover_gap"]                                               # -18.75 (左の耳の内面)
EAR_L_X0 = EAR_L_X1 - D["ear_t"]                                                   # -24.75
NECK_X1 = EAR_R_X0 - D["right_wall_gap"]                                           # 16.75 (首の右面)
POCKET_X1 = TILT_BODY_X1 + D["pocket_top_clr"]                                     # 14.45
FLANGE_HALF = (SV["flange_l"] + D["recess_clr"]) / 2                               # 16.5
NECK_TOP = TILT_ZC + FLANGE_HALF + D["housing_end_wall"]                           # 12.5 (首の上端。サーボ座標の z)
NECK_LEN = (D["axis_h"] - DECK_TOP) / math.cos(NECK_A) + 40                        # 首の柱を切る前の長さ (デッキより下まで)
JAW_IN = PH["w"] / 2 - D["clip_squeeze"]                                           # 31.2 (顎の内面。外したときの値。スマホを入れると 31.5 まで開く)
JAW_OUT = JAW_IN + D["jaw_t"]                                                      # 33.7
CLIP_Y0 = PHONE_BACK - D["bar_t"]                                                  # 12.5 (背中のバーの後ろ面)
CLIP_Y1 = PHONE_FRONT + D["phone_clr_front"] + D["claw_t"]                         # 27.3 (前爪の前面)
CLIP_Z0 = -D["grip"] - D["hook_t"]                                                 # -18 (下受けの下面)
PIN_X0 = EAR_L_X0                                                                  # ピン頭の座面 (= 左の耳の外面)


def servo_frame_to_tilt(y, z):
    """サーボ座標 (y, z) を、首を傾けたあとのチルトローカル (y, z) へ (X 軸まわりに -neck_ang 回す)"""
    c, s = math.cos(-NECK_A), math.sin(-NECK_A)
    return y * c - z * s, y * s + z * c


def neck_at_deck(z_tilt):
    """首の柱が高さ z_tilt (チルトローカル) を通る所の y 範囲 (後ろ, 前)"""
    yc = z_tilt * math.tan(NECK_A)
    hw = D["neck_half_t"] / math.cos(NECK_A)
    return yc - hw, yc + hw


FOOT_Y0 = neck_at_deck(DECK_Z)[0] - D["foot_margin"]                              # 足の後ろ端 (チルトローカル)
FOOT_Y1 = neck_at_deck(DECK_Z + D["foot_t"])[1] + D["foot_front_margin"]               # 足の前端
FOOT_X0, FOOT_X1 = COVER_X0 - D["foot_wing"], NECK_X1 + D["foot_wing"]
FOOT_SCREWS = [((FOOT_X0 + COVER_X0) / 2, (FOOT_Y0 + FOOT_Y1) / 2),                # 足のネジ (チルトローカル x, y)
               ((NECK_X1 + FOOT_X1) / 2, (FOOT_Y0 + FOOT_Y1) / 2)]
WIRE_X = COVER_X1 + D["wire_ch_w"] / 2                                             # 線の溝の中心 x
WIRE_EXIT_Y = DECK_Z * math.tan(NECK_A)                                            # 線の溝がデッキ上面に出る y (首の中心線)
SHELL_BOSSES = [(1, 0), (0, 1), (-1, 0), (0, -1)]    # 固定ボスの方向 (軸上の4か所)

assert 0.5 <= HUB_H <= 4, f"hub_h={HUB_H}: パンサーボ高さ・pan_gap・horn_top_above_tip を見直す"
assert abs(EAR_R_X1 + EAR_L_X0) < 1e-6, "左右の耳が対称でない"
assert NECK_X1 - POCKET_X1 >= 2, f"首の右壁が薄い ({NECK_X1 - POCKET_X1:.2f})"
assert EAR_R_X1 < D["hook_x_in"] and -EAR_L_X0 < D["hook_x_in"], "耳が下受け・顎に重なる"
assert math.hypot(AX[1] + WIRE_EXIT_Y, WIRE_X) + D["cable_hole_d"] / 2 <= 45, "デッキの線の穴が摺動パッドの輪 (半径 46〜50) に掛かる"
assert D["pin_len"] <= D["ear_t"] + D["cover_gap"] + D["cover_hole_depth"] - 0.3, "ピンが横蓋の穴の底に当たる"
assert D["pin_len"] - D["ear_t"] - D["cover_gap"] >= 2.5, "ピンが横蓋の穴に 2.5mm 以上掛からない (左の軸が片持ちになる)"


def r2(x):
    return round(float(x), 2)


def box(body=None, corner=None, size=None, op=None):
    p = {"corner": [r2(v) for v in corner], "length": r2(size[0]),
         "width": r2(size[1]), "height": r2(size[2])}
    if body:
        p["body_name"] = body
    if op:
        p["operation"] = op
    return {"command": "solid.box", "params": p}


def cyl(body=None, base=None, d=None, h=None, axis=None, op=None):
    p = {"base": [r2(v) for v in base], "diameter": r2(d), "height": r2(h)}
    if body:
        p["body_name"] = body
    if axis:
        p["axis"] = axis
    if op:
        p["operation"] = op
    return {"command": "solid.cylinder", "params": p}


def soften(body, points, size, chamfer=False, chain=True):
    """辺を丸める (印刷でベッドに着く辺は chamfer=True で面取りにする)。点は対象の辺の上の点。
    chain=False はその辺だけを丸め、なめらかにつながる先の辺には広げない"""
    key = "distance" if chamfer else "radius"
    p = {"body": body, "edges": [[r2(v) for v in pt] for pt in points], key: size}
    if not chain:
        p["tangent_chain"] = False
    return {"command": "solid.chamfer" if chamfer else "solid.fillet", "params": p}


def script(body, cmds):
    """join も cut も対象ボディを明示する (複数部品を1つのスクリプトに並べても他部品を削らないように)"""
    for c in cmds:
        if c["params"].get("operation") in ("join", "cut"):
            c["params"]["targets"] = [body]
    return {"commands": cmds}


def mirror_x(cmds):
    """X 反転 (左頬板用)。箱は corner、X 軸の円柱は base を反対側の端へ移す"""
    for c in cmds:
        p = c["params"]
        if c["command"] == "solid.box":
            p["corner"][0] = r2(-(p["corner"][0] + p["length"]))
        elif p.get("axis") == "X":
            p["base"][0] = r2(-(p["base"][0] + p["height"]))
        else:
            p["base"][0] = r2(-p["base"][0])
    return cmds


def through_depth(r_in, far_edge, margin=1.0):
    """円弧の壁を確実に抜く切り込みの内端 (中心からの距離)。far_edge は開口の端の、中心線からの最大距離"""
    return math.sqrt(r_in ** 2 - far_edge ** 2) - margin


# ================= CAD ビルダ =================

def build_base_shell():
    r_out, r_in = D["base_d"] / 2, D["base_d"] / 2 - D["shell_wall"]
    col_h = D["shell_top"] - D["shell_wall"] - D["plate_t"]      # 天板まで届く柱 (逆さ印刷でサポート不要)
    br, bw = D["shell_boss_r"], D["boss_web_w"]
    cmds = [
        cyl("BaseShell", [0, 0, D["plate_t"]], D["base_d"], D["shell_top"] - D["plate_t"]),
        cyl(base=[0, 0, D["plate_t"]], d=2 * r_in, h=col_h, op="cut"),
        cyl(base=[0, 0, D["shell_top"] - 5], d=D["shell_top_hole_d"], h=8, op="cut"),
    ]
    for ux, uy in SHELL_BOSSES:
        cmds.append(cyl(base=[ux * br, uy * br, D["plate_t"]], d=D["boss_d"], h=col_h, op="join"))
        web = r_in + 1 - br                                      # 柱から壁の中まで届くつなぎ
        if ux:
            cmds.append(box(corner=[min(ux * br, ux * (br + web)), -bw / 2, D["plate_t"]], size=[web, bw, col_h], op="join"))
        else:
            cmds.append(box(corner=[-bw / 2, min(uy * br, uy * (br + web)), D["plate_t"]], size=[bw, web, col_h], op="join"))
    for ux, uy in SHELL_BOSSES:
        cmds.append(cyl(base=[ux * br, uy * br, 0], d=D["boss_pilot_d"], h=16, op="cut"))
    # ATOM の USB 開口 (左側面) と予備スロット (背面)。円弧の壁を確実に抜く深さまで切る
    y0, y1 = D["usb_fb_center"] - D["usb_w"] / 2, D["usb_fb_center"] + D["usb_w"] / 2
    x_in = through_depth(r_in, max(abs(y0), abs(y1)))
    cmds.append(box(corner=[-r_out - 2, y0, D["usb_z"]], size=[r_out + 2 - x_in, D["usb_w"], D["usb_h"]], op="cut"))
    sx0, sx1 = D["slot_x"] - D["shell_slot_w"] / 2, D["slot_x"] + D["shell_slot_w"] / 2
    y_in = through_depth(r_in, max(abs(sx0), abs(sx1)))
    cmds.append(box(corner=[sx0, -r_out - 1, D["slot_z"]], size=[D["shell_slot_w"], r_out + 1 - y_in, D["slot_h"]], op="cut"))
    # 仕上げ: 柱のつなぎと壁の境目、柱・壁と天井の内角を丸める。天面 (逆さ印刷でベッド側) の外周と穴は面取り
    xw = math.sqrt(r_in ** 2 - (bw / 2) ** 2)
    seams = [[ux * xw + uy * s * bw / 2, uy * xw + ux * s * bw / 2, D["plate_t"] + col_h / 2]
             for ux, uy in SHELL_BOSSES for s in (1, -1)]
    cmds += [soften("BaseShell", seams, 3),
             soften("BaseShell", [[br - D["boss_d"] / 2, 0, D["plate_t"] + col_h]], 2),      # 天井の内角 (柱から壁まで一続き)
             soften("BaseShell", [[r_out, 0, D["shell_top"]], [D["shell_top_hole_d"] / 2, 0, D["shell_top"]]], 1, chamfer=True),
             soften("BaseShell", [[r_out, 0, D["plate_t"]]], 1)]
    return script("BaseShell", cmds)


def build_bottom_plate():
    br = D["shell_boss_r"]
    mb_y0, mb_y1 = D["stack_z"] - MB["w"] / 2, D["stack_z"] + MB["w"] / 2
    cmds = [cyl("BottomPlate", [0, 0, 0], D["plate_d"], D["plate_t"])]
    for ux, uy in SHELL_BOSSES:
        # ネジ頭の座ぐり。通し穴は座ぐりの天井から 1 層 (plate_cb_membrane) 上で始め、天井を犠牲膜にする
        # (ベッド側の座ぐりの天井が Ø6.5 の円のブリッジになり、穴のまわりの輪が宙に浮かない)。膜は組立前に突いて抜く
        hole_z = D["plate_cb_depth"] + D["plate_cb_membrane"]
        cmds.append(cyl(base=[ux * br, uy * br, -1], d=D["plate_cb_d"], h=D["plate_cb_depth"] + 1, op="cut"))
        cmds.append(cyl(base=[ux * br, uy * br, hole_z], d=D["plate_hole_d"], h=D["plate_t"] + 2 - hole_z, op="cut"))
    # スタックの位置決め: 後ろレール + 両端リップ (前はサドル壁が受ける)。スタックは底板に直置き
    cmds.append(box(corner=[-D["rail_half_l"], mb_y0 - D["stack_clr"] - D["rail_t"], D["plate_t"]],
                    size=[2 * D["rail_half_l"], D["rail_t"], D["lip_h"]], op="join"))
    for s in (1, -1):
        x0 = MB["l"] / 2 + D["stack_clr"] if s > 0 else -MB["l"] / 2 - D["stack_clr"] - D["lip_t"]
        cmds.append(box(corner=[x0, mb_y0 + D["lip_inset"], D["plate_t"]],
                        size=[D["lip_t"], MB["w"] - 2 * D["lip_inset"], D["lip_h"]], op="join"))
    # パンサーボのフランジ吊りサドル
    cmds.append(box(corner=[SERVO_CX - D["saddle_base_l"] / 2, -D["saddle_base_w"] / 2, D["plate_t"]],
                    size=[D["saddle_base_l"], D["saddle_base_w"], D["saddle_base_h"]], op="join"))
    wall_z = D["plate_t"] + D["saddle_base_h"]
    for span in D["saddle_walls"]:
        cmds.append(box(corner=[SERVO_CX + span[0], -D["saddle_wall_w"] / 2, wall_z],
                        size=[span[1] - span[0], D["saddle_wall_w"], D["flange_z"] - wall_z], op="join"))
    for s in (1, -1):
        ear_x = SERVO_CX + s * SV["ear_pitch"] / 2
        cmds.append(box(corner=[ear_x - D["slot_l"] / 2, -D["slot_w"] / 2, D["flange_z"] - D["slot_depth"]],
                        size=[D["slot_l"], D["slot_w"], D["slot_depth"] + 2], op="cut"))   # M2×8 が底付きしない深さ
    for span in D["saddle_walls"]:                                # サーボ線の出口 (どちらの端から出ても通るよう両壁)
        cmds.append(box(corner=[SERVO_CX + span[0] - 0.5, -D["saddle_notch_w"] / 2, wall_z],
                        size=[span[1] - span[0] + 1, D["saddle_notch_w"], D["saddle_notch_h"]], op="cut"))
    # シェルの位置決めタブ: シェル内壁に沿う円弧。柱 (0/90/180/270°) とスタックの角を避けた角度に置く
    r_out = D["base_d"] / 2 - D["shell_wall"] - D["ring_clr"]
    r_in = r_out - D["ring_t"]
    cmds.append({"command": "sketch.create", "params": {"plane": "XY", "offset": D["plate_t"]}})
    for a in D["ring_tabs"]:
        def pt(r, deg):
            return [r2(r * math.cos(math.radians(deg))), r2(r * math.sin(math.radians(deg)))]
        a0, a1 = a - D["ring_tab_span"] / 2, a + D["ring_tab_span"] / 2
        cmds += [{"command": "sketch.arc.three_point", "params": {"start": pt(r_out, a0), "through": pt(r_out, a), "end": pt(r_out, a1)}},
                 {"command": "sketch.arc.three_point", "params": {"start": pt(r_in, a0), "through": pt(r_in, a), "end": pt(r_in, a1)}},
                 {"command": "sketch.line", "params": {"points": [pt(r_in, a0), pt(r_out, a0)]}},
                 {"command": "sketch.line", "params": {"points": [pt(r_in, a1), pt(r_out, a1)]}}]
    cmds.append({"command": "sketch.finish", "params": {}})
    cmds.append({"command": "solid.extrude", "params": {"distance": D["ring_h"], "operation": "join"}})
    cmds.append(soften("BottomPlate", [[r_out * math.cos(math.radians(a)), r_out * math.sin(math.radians(a)), D["plate_t"] + D["ring_h"]]
                                       for a in D["ring_tabs"]], 0.5, chamfer=True))       # シェルを被せるときの入口
    r = D["plate_d"] / 2
    cmds += [soften("BottomPlate", [[r, 0, D["plate_t"]]], 1),
             soften("BottomPlate", [[r, 0, 0]], 0.6, chamfer=True)]                     # ベッド側は面取り (象の足も逃がす)
    return script("BottomPlate", cmds)


def build_pan_deck():
    """ローカル Z=0 がデッキ下面 (世界では DECK_BOTTOM)"""
    cmds = [
        cyl("PanDeck", [0, 0, 0], D["base_d"], D["deck_t"]),
        cyl(base=[0, 0, -HUB_H], d=D["hub_d"], h=HUB_H, op="join"),            # ホーン座
        cyl(base=[0, 0, -HUB_H - 1], d=D["horn_access_d"], h=D["deck_t"] + HUB_H + 2, op="cut"),  # 中心ネジの工具穴
    ]
    for (hx, hy) in [(D["horn_hole_r"], 0), (-D["horn_hole_r"], 0), (0, D["horn_hole_r"]), (0, -D["horn_hole_r"])]:
        cmds.append(cyl(base=[hx, hy, -HUB_H - 1], d=D["horn_hole_d"], h=6, op="cut"))
    # 首の足のネジの下穴・線の穴・裏の溝は、チルト軸の前後位置 (AXIS_FB) を基準に置く
    for (fx, fy) in FOOT_SCREWS:
        cmds.append(cyl(base=[fx, AXIS_FB + fy, D["deck_t"] - 5], d=D["neck_pilot_d"], h=6, op="cut"))
    wy = AXIS_FB + WIRE_EXIT_Y
    cmds.append(cyl(base=[WIRE_X, wy, -2], d=D["cable_hole_d"], h=D["deck_t"] + 4, op="cut"))
    # 裏の溝: 穴から中心へ向かって、シェル天面の穴 (半径 39) の内側まで線を逃がす (デッキ下面とシェル天面の間は 1mm しかない)
    cmds.append(box(corner=[WIRE_X - D["groove_w"] / 2, wy, -1], size=[D["groove_w"], D["groove_len"], 1 + D["groove_depth"]], op="cut"))
    r = D["base_d"] / 2
    cmds += [soften("PanDeck", [[r, 0, D["deck_t"]]], 1, chamfer=True),               # 上面を下に印刷するので上の縁は面取り
             soften("PanDeck", [[r, 0, 0]], 1)]
    return script("PanDeck", cmds)


def neck_column(body, x0, x1, outer_x):
    """首の柱 (サーボ座標)。上端の 2 辺を丸め、外側 (outer_x の面) の長い 2 辺を面取りする。
    首本体と横蓋の合わせ面の辺は角のまま残すので、2 つを合わせると角の丸い 1 本の柱に見える"""
    t = D["neck_half_t"]
    zm = NECK_TOP - NECK_LEN / 2
    return [box(body, [x0, -t, NECK_TOP - NECK_LEN], [x1 - x0, 2 * t, NECK_LEN]),
            soften(body, [[(x0 + x1) / 2, t, NECK_TOP], [(x0 + x1) / 2, -t, NECK_TOP]], D["neck_top_r"]),
            soften(body, [[outer_x, t, zm], [outer_x, -t, zm]], D["neck_edge_r"], chamfer=True)]   # 横蓋は外面を下に刷るので面取り


def tilt_neck(body):
    """サーボ座標で作った形を、首の傾きに回す"""
    return {"command": "solid.move", "params": {"bodies": [body], "axis": [1, 0, 0], "origin": [0, 0, 0],
                                                "angle": r2(-D["neck_ang"])}}


def build_neck():
    """首 (パン側)。ローカル原点 = チルト軸。サーボを左 (-X) から入れ、フランジを段で受け、横蓋の舌で押さえる。
    サーボ線は本体の左面に開いた溝を下りてデッキの穴へ。溝は横蓋がふさぐ"""
    half_l, half_w = D["pocket_l"] / 2, D["pocket_w"] / 2          # 内寸はフィットゲージで選んだ値
    fx1 = TILT_FLANGE_X + SV["flange_t"] + D["flange_slot_clr"] / 2
    boss_d = SV["boss_d"] + D["boss_slot_clr"]
    cw, ch = D["wire_ch_w"], D["wire_ch_h"]
    cmds = neck_column("Neck", COVER_X1, NECK_X1, NECK_X1) + [
        # フランジが通る大きい穴 (左面からフランジ上面まで)。フランジの上面がこの段に当たって止まる
        box(corner=[COVER_X1 - 1, -half_w, TILT_ZC - FLANGE_HALF], size=[fx1 - COVER_X1 + 1, 2 * half_w, 2 * FLANGE_HALF], op="cut"),
        # ボディ (段から先)
        box(corner=[COVER_X1 - 1, -half_w, TILT_ZC - half_l], size=[POCKET_X1 - COVER_X1 + 1, 2 * half_w, 2 * half_l], op="cut"),
        cyl(base=[POCKET_X1 - 0.1, 0, 0], d=boss_d, h=NECK_X1 - POCKET_X1 + 1.1, axis="X", op="cut"),       # ボスの穴
        # 線の溝 (左面に開く。サーボのコネクタ 7.6×2.5 が通る幅)
        box(corner=[COVER_X1 - 1, -ch / 2, NECK_TOP - NECK_LEN - 1], size=[cw + 1, ch, NECK_LEN + TILT_ZC - FLANGE_HALF + 1.5],
            op="cut"),
    ]
    for (sz, sy) in D["cover_screws"]:
        cmds.append(cyl(base=[COVER_X1 - 1, sy, sz], d=D["cover_pilot_d"], h=D["cover_pilot_depth"] + 1, axis="X", op="cut"))
    cmds.append(tilt_neck("Neck"))
    # --- ここからチルトローカル (世界と平行) ---
    cmds += [
        box(corner=[FOOT_X0, FOOT_Y0, DECK_Z], size=[FOOT_X1 - FOOT_X0, FOOT_Y1 - FOOT_Y0, D["foot_t"]], op="join"),    # 足
        box(corner=[-60, -80, DECK_Z - 60], size=[120, 160, 60], op="cut"),                                           # デッキ上面より下を落とす
        # 線の溝の出口 (足を貫く)
        box(corner=[COVER_X1 - 1, WIRE_EXIT_Y - ch / 2 / math.cos(NECK_A) - math.tan(NECK_A), DECK_Z - 1],
            size=[cw + 1, ch / math.cos(NECK_A) + (D["foot_t"] + 2) * math.tan(NECK_A), D["foot_t"] + 2], op="cut"),   # 斜めの溝が足の上面まで抜ける幅
    ]
    for (fx, fy) in FOOT_SCREWS:
        cmds.append(cyl(base=[fx, fy, DECK_Z - 1], d=D["neck_hole_d"], h=D["foot_t"] + 2, op="cut"))
    cmds.append(soften("Neck", [[FOOT_X0, FOOT_Y0, DECK_Z + D["foot_t"] / 2], [FOOT_X0, FOOT_Y1, DECK_Z + D["foot_t"] / 2],
                                [FOOT_X1, FOOT_Y0, DECK_Z + D["foot_t"] / 2], [FOOT_X1, FOOT_Y1, DECK_Z + D["foot_t"] / 2]], D["foot_corner_r"]))
    out = script("Neck", cmds)
    # 足の後ろ角をデッキの縁の 1mm 内側で落とす: 足の高さの板から円を抜いた「外側の輪」を作り、首から引く
    # (script() は join/cut の相手を Neck に書き換えるので、そのあとに足す)
    r_keep = D["base_d"] / 2 - 1
    out["commands"] += [
        box("FootTrim", [-80, -AXIS_FB - 80, DECK_Z - 1], [160, 160, D["foot_t"] + 2]),
        {"command": "solid.cylinder", "params": {"base": [0, r2(-AXIS_FB), r2(DECK_Z - 2)], "diameter": r2(2 * r_keep),
                                                 "height": D["foot_t"] + 4, "operation": "cut", "targets": ["FootTrim"]}},
        {"command": "solid.combine", "params": {"target": "Neck", "tools": ["FootTrim"], "operation": "cut"}},
    ]
    top, ym = DECK_Z + D["foot_t"], (FOOT_Y0 + FOOT_Y1) / 2
    # 首の付け根を足へなめらかにつなぐ (前と後ろの 2 辺。左は横蓋が載り、右は足のネジの頭が近いので角のまま)
    yc = top * math.tan(NECK_A)
    hw = D["neck_half_t"] / math.cos(NECK_A)
    out["commands"].append(soften("Neck", [[2, yc + hw, top], [2, yc - hw, top]], D["neck_root_r"], chain=False))
    out["commands"].append(soften("Neck", [[FOOT_X0, ym, top], [FOOT_X1, ym, top], [0, FOOT_Y1, top]], D["foot_edge_r"]))   # 足の上の縁
    return out


def build_neck_cover():
    """首の横蓋 (パン側)。サーボの底を舌で押さえ、左のピンを受ける穴を持つ。ネジ 2 本で首に留める"""
    clr = 0.2
    cmds = neck_column("NeckCover", COVER_X0, COVER_X1, COVER_X0) + [
        box(corner=[COVER_X1, -SV["body_w"] / 2 + clr, TILT_ZC - SV["body_l"] / 2 + clr],
            size=[TILT_BODY_X0 - clr - COVER_X1, SV["body_w"] - 2 * clr, SV["body_l"] - 2 * clr], op="join"),    # サーボを押さえる舌
        cyl(base=[COVER_X0 - 1, 0, 0], d=D["cover_hole_d"], h=D["cover_hole_depth"] + 1, axis="X", op="cut"),     # 左のピンの軸受け
    ]
    for (sz, sy) in D["cover_screws"]:
        cmds.append(cyl(base=[COVER_X0 - 1, sy, sz], d=D["cover_screw_d"], h=D["cover_t"] + 2, axis="X", op="cut"))
    cmds.append(tilt_neck("NeckCover"))
    cmds.append(box(corner=[-60, -80, DECK_Z + D["foot_t"] - 60], size=[120, 160, 60], op="cut"))     # 足の上面より下を落とす
    return script("NeckCover", cmds)


def ear_web(x0):
    """耳の板 (YZ の多角形を X へ ear_t 押し出す)。軸のまわりの円から背中のバーの上端まで斜めに上がる。
    上下逆さ (上端を下) に印刷したとき、斜めの辺が 45° より立っていてサポートが要らない形にする"""
    r, y0, zt = D["ear_r"], CLIP_Y0, D["clip_top"]
    pts = [(-r, 0), (PHONE_BACK, 0), (PHONE_BACK, zt), (y0, zt)]
    assert math.degrees(math.atan2(zt, y0 + r)) >= 45, "耳の斜めの辺が寝すぎて、逆さ印刷でサポートが要る"
    cmds = [{"command": "sketch.create", "params": {"plane": {"origin": [r2(x0), 0, 0], "x_dir": [0, 1, 0], "y_dir": [0, 0, 1]}}}]
    for a, b in zip(pts, pts[1:] + pts[:1]):
        cmds.append({"command": "sketch.line", "params": {"points": [[r2(a[0]), r2(a[1])], [r2(b[0]), r2(b[1])]]}})
    cmds += [{"command": "sketch.finish", "params": {}},
             {"command": "solid.extrude", "params": {"distance": D["ear_t"], "operation": "join"}}]
    return cmds


def build_clip(squeeze=None):
    """頭 (チルト側)。スマホを左右の顎で挟むクリップ。ローカル原点 = チルト軸。
    顎の内幅はスマホ幅より 2×clip_squeeze 狭く、樹脂のしなりで挟む。下受けが重さを、前爪と背中のバーが前後を受ける。
    背中のバーから耳を 2 枚下ろし、首の上端を左右から挟む (右の耳にホーン、左の耳にピン)"""
    y0, y1, z0, zt = CLIP_Y0, CLIP_Y1, CLIP_Z0, D["clip_top"]
    # squeeze: 顎の締め代。省略すると外したときの形 (印刷する形)。組立検査はスマホを入れて開いた形 (0) で組む
    jaw_in = PH["w"] / 2 - (D["clip_squeeze"] if squeeze is None else squeeze)
    jaw_out = jaw_in + D["jaw_t"]
    cmds = [box("Clip", [-jaw_out, y0, D["bar_z0"]], [2 * jaw_out, PHONE_BACK - y0, zt - D["bar_z0"]])]      # 背中のバー
    for s in (1, -1):
        def xs(a, b):                                   # 右側の [a, b] を s で左右に写す
            return (a, b) if s > 0 else (-b, -a)
        jx = xs(jaw_in, jaw_out)
        cx = xs(jaw_in - D["claw_w"], jaw_in)
        hx = xs(D["hook_x_in"], jaw_in)
        cmds += [
            box(corner=[jx[0], y0, z0], size=[jx[1] - jx[0], y1 - y0, zt - z0], op="join"),                                  # 顎
            box(corner=[cx[0], y1 - D["claw_t"], z0], size=[cx[1] - cx[0], D["claw_t"], zt - z0], op="join"),                # 前爪
            box(corner=[hx[0], y0, z0], size=[hx[1] - hx[0], y1 - y0, D["hook_t"]], op="join"),                             # 下受け
        ]
        ex = xs(EAR_R_X0, EAR_R_X1)
        cmds += ear_web(ex[0])                          # 耳の板を先に足す (円柱だけ先だとバーに触れず、途中で 2 つに分かれる)
        cmds.append(cyl(base=[ex[0], 0, 0], d=2 * D["ear_r"], h=D["ear_t"], axis="X", op="join"))                         # 耳 (軸のまわり)
    # 右の耳: ホーンの座ぐり・下穴・中心ネジの工具穴。左の耳: ピンの圧入穴
    cmds += [
        cyl(base=[EAR_R_X0 - 1, 0, 0], d=D["horn_cb_d"], h=D["horn_cb_depth"] + 1, axis="X", op="cut"),
        cyl(base=[EAR_R_X0 - 1, 0, 0], d=D["horn_screw_access_d"], h=D["ear_t"] + 2, axis="X", op="cut"),
        cyl(base=[EAR_L_X0 - 1, 0, 0], d=D["ear_pin_hole_d"], h=D["ear_t"] + 2, axis="X", op="cut"),
    ]
    # ホーンの腕ネジ (M2×4) は耳の外 (+X) から、耳の通し穴 (座ぐり底まで 2.5mm) を通してホーンの穴へ締める。
    # 耳の内側から締めると、ドライバが左の耳に当たる
    for (py, pz) in [(D["horn_pilot_r"], 0), (-D["horn_pilot_r"], 0), (0, D["horn_pilot_r"]), (0, -D["horn_pilot_r"])]:
        cmds.append(cyl(base=[HORN_TOP_X - 0.5, py, pz], d=D["horn_screw_hole_d"], h=EAR_R_X1 - HORN_TOP_X + 1.5, axis="X", op="cut"))
    # 仕上げ: 顎の外側の縦の角と下の縁、前爪の内側の角 (画面に当たる所)、耳の外側の縁を丸める。
    # 上端は逆さ印刷でベッドに着くので角のまま (丸めると最初の層が宙に浮く)
    zm, yc = (z0 + zt) / 2, (y0 + y1) / 2
    r = D["clip_edge_r"]
    cmds += [
        soften("Clip", [[s * jaw_out, y, zm] for s in (1, -1) for y in (y0, y1)], r),
        soften("Clip", [[s * jaw_out, yc, z0] for s in (1, -1)], r),
        soften("Clip", [[s * (jaw_in - D["claw_w"]), y1 - D["claw_t"], zm] for s in (1, -1)], 0.5),
        soften("Clip", [[EAR_R_X1, 0, -D["ear_r"]], [EAR_L_X0, 0, -D["ear_r"]]], 1),
    ]
    return script("Clip", cmds)


def build_pivot_pin():
    """ローカル X=0 がピン頭の座面 (左の耳の外面)。-X 側が頭、+X 側が軸 (横蓋の穴へ)"""
    cmds = [
        cyl("PivotPin", [-D["pin_head_t"], 0, 0], D["pin_head_d"], D["pin_head_t"], axis="X"),
        cyl(base=[0, 0, 0], d=D["pin_d"], h=D["pin_len"], axis="X", op="join"),
        cyl(base=[-D["pin_head_t"] - 1, 0, 0], d=D["pin_bore_d"], h=D["pin_head_t"] + D["pin_len"] + 2, axis="X", op="cut"),
    ]
    return script("PivotPin", cmds)


def build_gauge():
    cmds = [box("FitGauge", [0, 0, 0], [G["l"], G["w"], G["t"]])]
    for cx, off in zip(G["centers"], G["offsets"]):
        sl, sw = D["pocket_l"] + off, D["pocket_w"] + off         # 採用したポケットの内寸のまわりを振る
        cmds.append(box(corner=[cx - sl / 2, (G["w"] - sw) / 2, -2], size=[sl, sw, 10], op="cut"))
    return script("FitGauge", cmds)



PART_BUILDERS = {
    "base-shell": build_base_shell,
    "bottom-plate": build_bottom_plate,
    "pan-deck": build_pan_deck,
    "neck": build_neck,
    "neck-cover": build_neck_cover,
    "clip": build_clip,
    "pivot-pin": build_pivot_pin,
}

# 印刷の向き: 組立の座標から (回転軸, 角度) だけ回すと、ベッドに置く面が -Z を向く (MECHANISM.md「印刷の向き」)
PRINT_POSES = {
    "base-shell": ("X", 180),     # 天面を下 (逆さ)
    "bottom-plate": None,         # 下面を下
    "pan-deck": ("X", 180),       # 上面を下
    "neck": None,                 # 足を下。首は 20° 傾いて立つ
    "neck-cover": ("Y", -90),     # 外面 (-X) を下、舌が上
    "clip": ("X", 180),           # 上端を下 (逆さ)。バーと顎の上端がベッドに着き、耳の斜めの辺はサポートなし
    "pivot-pin": ("Y", -90),      # 頭の外面 (-X) を下、軸が上
}

# 以前の設計の部品。名前を挙げたものだけ、生成物 (cad/parts と cad/print) を消す
OBSOLETE_PARTS = ("pan-cradle", "servo-cartridge", "cheek-left", "cheek-right", "back-box", "back-lid")
OBSOLETE_FILES = ("cad/fit-gauge-pivot.json", "cad/fit-gauge-pivot.sc", "cad/fit-gauge-pivot.stl")

# 組立位置 (部品のローカル原点を置く世界座標)。group: base=固定 / pan=パンで回る / tilt=チルトでも回る
PLACEMENTS = {
    "bottom-plate": {"body": "BottomPlate", "group": "base", "at": [0, 0, 0]},
    "base-shell": {"body": "BaseShell", "group": "base", "at": [0, 0, 0]},
    "pan-deck": {"body": "PanDeck", "group": "pan", "at": [0, 0, DECK_BOTTOM]},
    "neck": {"body": "Neck", "group": "pan", "at": AX},
    "neck-cover": {"body": "NeckCover", "group": "pan", "at": AX},
    "clip": {"body": "Clip", "group": "tilt", "at": AX},
    "pivot-pin": {"body": "PivotPin", "group": "tilt", "at": [PIN_X0, AX[1], AX[2]]},
}


# ================= 生成と検証 =================

def fmt_dim(v):
    return ("%g" % v)


def write_part(name, data, subdir):
    path = os.path.join(ROOT, subdir, name + ".json")
    with open(path, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    return path


def sc(args):
    """SolidCraft CLI を実行。失敗 (終了コード非0) は例外にして、古い出力を黙って使い回さない"""
    out = subprocess.run([SC] + args, capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"solidcraft-cli {' '.join(args[:2])} が失敗: {out.stderr.strip()[-600:]}")
    return out.stdout


def sc_eval(path, bodies=1):
    """ボディ数・各ボディが閉じて体積を持つことを確かめ、合計体積と全体の外形を返す"""
    d = json.loads(sc(["eval", path]))
    assert d["body_count"] == bodies, f"{path}: body_count={d['body_count']} (期待 {bodies})"
    for b in d["bodies"]:
        assert b["closed"] and b["volume_mm3"] > 0, f"{path}: {b['name']} が閉じていないか体積が 0"
    lo = [min(b["bbox"]["min"][i] for b in d["bodies"]) for i in range(3)]
    hi = [max(b["bbox"]["max"][i] for b in d["bodies"]) for i in range(3)]
    vol = sum(b["volume_mm3"] for b in d["bodies"])
    dims = "×".join(fmt_dim(round(hi[i] - lo[i], 2)) for i in range(3))
    out = {"vol": round(vol / 1000.0, 1), "dims": dims, "vol_mm3": round(vol)}
    if bodies == 1:
        out["com"] = [round(v, 2) for v in d["bodies"][0]["center_of_mass"]]
    return out


def sc_run(path):
    base = path[:-5]
    for ext in (".stl", ".sc"):                 # 前回の出力を消してから生成する
        if os.path.exists(base + ext):
            os.remove(base + ext)
    sc(["run", path, "--out", base + ".stl", "--save", base + ".sc"])
    assert os.path.getsize(base + ".stl") > 84, f"{base}.stl が空"
    return base + ".stl"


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
    phone_pts = [(PHONE_BACK, -g), (PHONE_FRONT, -g)]
    plug_pts = [(PHONE_BACK + 1.5, -g - 13), (PHONE_BACK + 8, -g - 13)]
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

GEN_BEGIN = "/* === GENERATED FROM params.json (build.py) — 手で編集しない === */"
GEN_END = "/* === /GENERATED === */"


def inject_html(fname, meta, drv):
    path = os.path.join(ROOT, fname)
    html = open(path).read()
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
    vols = "、".join(f"{n} {meta[n]['vol']}cm³" for n in PART_BUILDERS)
    block = (begin + "\n\n主要寸法は params.json から自動生成（build.py）。数値を変えるときは params.json を直すこと。\n\n"
             "| 項目 | 値 |\n|---|---|\n" + table +
             f"\n\n印刷部品の体積（SolidCraft 実測）: {vols}\n\n" + end)
    i, j = md.index(begin), md.index(end) + len(end)
    open(path, "w").write(md[:i] + block + md[j:])
    print("  injected MECHANISM.md")


def write_svg(drv):
    """正面図 + 上面図の簡易図 (寸法は params 由来)"""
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
<text x="20" y="24" font-size="14" font-weight="bold">スマッホチャン機構図 (params.json から自動生成)</text>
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


# cad/assembly.sc のブラウザで、ボディを首から上 (首と、チルトで動く頭) と首より下 (パン・土台) に分けて並べる
ASSEMBLY_GROUPS = [
    ("首から上", [("首", ["Neck", "NeckCover", "TiltServo", "ScrewHead1", "ScrewHead2"]),   # ネジは首の足をデッキに留めるもの
                  ("クリップ", ["Clip", "PivotPin", "TiltHorn"]),
                  ("スマホ", ["Phone", "UsbPlug"])]),
    ("首より下", [("パン台", ["PanDeck", "PanHorn", "PanServo"]),
                  ("土台", ["BaseShell", "BottomPlate"]),
                  ("制御基板", ["AtomLite", "MotionBase"])]),
]


def write_assembly_sc():
    """組立の全体 (パン 0°・チルト 0°) を cad/assembly.sc に書く。SolidCraft アプリで開いて確かめる用 (git には入れない)。
    ボディは ASSEMBLY_GROUPS のグループに入れる"""
    import tempfile
    import zipfile
    import check_assembly
    cmds, names = check_assembly.scene(0, 0)
    grouped = [b for _, subs in ASSEMBLY_GROUPS for _, bodies in subs for b in bodies]
    assert sorted(grouped) == sorted(names), f"ASSEMBLY_GROUPS が組立のボディと合わない: {sorted(set(names) ^ set(grouped))}"
    dst = os.path.join(ROOT, "cad", "assembly.sc")
    if os.path.exists(dst):
        os.remove(dst)
    with tempfile.TemporaryDirectory(prefix="assembly-") as tmp:
        scene_json, scene_sc, group_json = (os.path.join(tmp, f) for f in ("scene.json", "scene.sc", "groups.json"))
        with open(scene_json, "w") as fp:
            json.dump({"commands": cmds}, fp)
        sc(["run", scene_json, "--save", scene_sc, "--quiet"])
        # 入れ子のグループは親の id を要る。id は設計の通し番号 (next_id) から 1 つずつ振られるので先に数え、
        # 書いたあとで実際のグループと突き合わせる
        nid = json.loads(zipfile.ZipFile(scene_sc).read("document.json"))["next_id"]
        gcmds, want = [], []
        for top, subs in ASSEMBLY_GROUPS:
            gcmds.append({"command": "browser.group", "params": {"folder": "bodies", "name": top}})
            parent = nid + len(want)
            want.append((top, None, []))
            for name, bodies in subs:
                gcmds.append({"command": "browser.group", "params": {"parent": parent, "name": name, "items": bodies}})
                want.append((name, parent, bodies))
        with open(group_json, "w") as fp:
            json.dump({"commands": gcmds}, fp, ensure_ascii=False)
        sc(["run", group_json, "--in", scene_sc, "--save", dst, "--quiet"])
    got = json.loads(zipfile.ZipFile(dst).read("document.json"))["browser_groups"]
    got = sorted((g["name"], g.get("parent"), g["items"]) for g in got)
    assert got == sorted(want), f"cad/assembly.sc のグループが思った形にならない: {got}"
    print(f"  cad/assembly.sc: {len(names)} ボディ、{len(want)} グループ")


def write_viewer_mesh():
    """印刷部品の CAD メッシュをビューア用の viewer-mesh.js にする (docs にも書く)。
    三角形の間引きに numpy と fast-simplification を使うので、viewer_mesh.py は uv で依存ごと動かす"""
    if not shutil.which("uv"):
        print("  skip viewer-mesh.js: uv がない (ビューアの印刷部品は前回のメッシュのまま)")
        return
    subprocess.run(["uv", "run", "-q", os.path.join(ROOT, "viewer_mesh.py")], check=True, cwd=ROOT)


def main():
    print("== CAD 生成 ==")
    stale = [os.path.join("cad", sub, stem + ext) for stem in OBSOLETE_PARTS for sub in ("parts", "print")
             for ext in (".json", ".stl", ".sc")] + list(OBSOLETE_FILES)
    for rel in stale:                                       # 廃止した部品の生成物を残さない (json は git rm も要る)
        f = os.path.join(ROOT, rel)
        if os.path.exists(f):
            os.remove(f)
            print(f"  廃止部品の生成物を削除: {rel}")
    meta = {}
    for name, builder in PART_BUILDERS.items():
        path = write_part(name, builder(), "cad/parts")
        meta[name] = sc_eval(path)
        stl = sc_run(path)
        bed = write_print_stl(stl, os.path.join(ROOT, "cad", "print", name + ".stl"), PRINT_POSES[name])
        assert bed > 50, f"{name}: 印刷の向きでベッドに着く面が {bed:.1f}mm² しかない (PRINT_POSES を確かめる)"
        print(f"  {name}: vol {meta[name]['vol']} cm³, dims {meta[name]['dims']}, 印刷の向きの接地 {bed:.0f}mm²")
    gpath = write_part("fit-gauge-servo", build_gauge(), "cad")
    meta["fit-gauge"] = sc_eval(gpath)
    sc_run(gpath)
    print(f"  fit-gauge: vol {meta['fit-gauge']['vol']} cm³, dims {meta['fit-gauge']['dims']}")
    drv = derived(meta)
    print("== 注入 ==")
    inject_html("simulator.html", meta, drv)
    inject_html("showcase.html", meta, drv)
    write_viewer_mesh()
    write_assembly_sc()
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
