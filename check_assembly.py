#!/usr/bin/env python3
"""SolidCraft による組立検査。正本の設計 cad/sumahho.json に姿勢・probe・検査のコマンドを足して評価する (設計は保存しない)。

python3 check_assembly.py [--selftest]
run(verbose=True) は失敗メッセージの list[str] を返す。
"""
import argparse
import copy
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import time

# import で __pycache__ をリポジトリへ新規生成しない。呼出元の設定は戻す。
_bytecode_setting = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    import build as B
finally:
    sys.dont_write_bytecode = _bytecode_setting

D, SV, MB, AT, PH = B.D, B.SV, B.MB, B.AT, B.PH
OVERLAP_LIMIT = 0.01
PROBE_LIMIT = 0.0  # probe は、実体の 0.01mm³ 許容を適用せず正の重なりを検出する。
VOLUME_RTOL = 1e-4
CLEARANCE_QUERY = 8.0   # これより離れたペアは「8mm 以上」とだけ分かる
WORKERS = 4
PIVOT_FIT = 0.3  # 左の耳の穴とピンの直径差の上限 (ピンは接着で止める。これより緩いとピンが傾く)
PRINTED = {p['body']: name for name, p in B.PLACEMENTS.items()}
# 設計のボディの動き (base=固定 / pan=パンで回る / tilt=チルトでも回る)。ブラウザのフォルダ分けとは関係なく、ここで決める
MOTION = {p['body']: p['group'] for p in B.PLACEMENTS.values()}
MOTION.update({'PanServo': 'base', 'MotionBase': 'base', 'AtomLite': 'base', 'PanHorn': 'pan', 'TiltServo': 'pan',
               'ScrewHead1': 'pan', 'ScrewHead2': 'pan', 'TiltHorn': 'tilt', 'Phone': 'tilt', 'UsbPlug': 'tilt'})
NOT_ASSEMBLED = {B.GAUGE_BODY}   # 設計にあるが組立には入らないボディ

# 行追加だけで対象ペアと要求隙間を増やせる。0 は「重ならなければ可」。
GAP_RULES = (
    (('Clip', 'Phone', 'UsbPlug'), ('Neck', 'NeckCover', 'TiltServo'), 1.0),
    (('PivotPin',), ('Neck', 'TiltServo'), 1.0),
    (('PivotPin',), ('NeckCover',), 0.1),          # 横蓋の穴の中で回る (直径差 0.4)
    (('TiltHorn',), ('Neck', 'NeckCover'), 0.5),
    (('PanDeck',), ('BaseShell',), 0.5),
    (('PanDeck', 'PanHorn'), ('PanServo', 'MotionBase', 'AtomLite'), 0.0),
    (('Clip', 'PivotPin', 'TiltHorn', 'Phone', 'UsbPlug'), ('PanDeck', 'ScrewHead1', 'ScrewHead2'), 0.5),
)
# 実体の干渉除外は設けない。probe は実体の一覧に入れず、指定相手だけを検査する。


def command(name, **params):
    return {'command': name, 'params': params}


def box(name, corner, size, op=None):
    p = dict(body_name=name, corner=corner, length=size[0], width=size[1], height=size[2])
    if op:
        p.update(operation=op, targets=[name])
    return command('solid.box', **p)


def cylinder(name, base, diameter, height, axis='Z', op=None):
    p = dict(body_name=name, base=base, diameter=diameter, height=height, axis=axis)
    if op:
        p.update(operation=op, targets=[name])
    return command('solid.cylinder', **p)


def move(names, **params):
    return command('solid.move', bodies=list(names), **params)


def copy_body(source, name, translate=(0, 0, 0)):
    """設計のボディを複製して動かす (クリップの組付けやサーボの差し込みの probe)"""
    return move([source], copy=True, body_name=name, translate=list(translate))


def place(name, at):
    """probe をローカル座標で作り、組立の位置 (パン 0°・チルト 0°) へ動かす"""
    return [move([name], translate=list(at))]


def tilt_neck(name):
    return move([name], axis=[1, 0, 0], origin=[0, 0, 0], angle=-D['neck_ang'])


def mount():
    """スマホを挟んだクリップ: 顎の締め代を 0 にする (設計に保存した印刷の形は締め代 clip_squeeze 込み)"""
    return [{'command': 'parameters.change', 'params': {'name': 'clip_squeeze', 'expression': '0 mm'}}]


def screw_positions():
    """首の足のネジ (世界 X, Y)"""
    return [(x, B.AX[1]+y) for x, y in B.FOOT_SCREWS]


def scene(pan=0, tilt=0, groups=('base', 'pan', 'tilt'), mounted=True):
    """姿勢 (チルト → パンの順に回す) と、その姿勢で見るボディの名前"""
    cmds = mount() if mounted else []
    tilt_bodies = [b for b, g in MOTION.items() if g == 'tilt']
    if tilt:
        cmds.append(move(tilt_bodies, axis=[1, 0, 0], origin=list(B.AX), angle=-tilt))
    if pan:
        cmds.append(move([b for b, g in MOTION.items() if g in ('pan', 'tilt')], axis=[0, 0, 1], origin=[0, 0, 0], angle=pan))
    return cmds, [b for b, g in MOTION.items() if g in groups]


def execute(cmds, directory, key, stl=False, design=True):
    """コマンド列を設計 (design=False なら空の設計) に足して評価する。設計は保存しない"""
    path = Path(directory) / f'{key}.json'
    out = Path(directory) / f'{key}.results.json'
    path.write_text(json.dumps({'commands': cmds}), encoding='utf-8')
    args = ['run', str(path), '--results', '--json-out', str(out)] + (['--in', B.DESIGN] if design else [])
    if stl:
        args += ['--out', str(Path(directory) / f'{key}.stl')]
    B.sc(args)
    results = json.loads(out.read_text(encoding='utf-8'))
    if not isinstance(results, list) or len(results) != len(cmds):
        raise ValueError(f'{key}: コマンド結果の数が不一致')
    return results


@dataclass
class Finding:
    kind: str
    key: str
    detail: str
    pose: str = ''
    value: float = 0.0

    def message(self):
        return f'{self.kind}: {self.key}: {self.detail}' + (f' [{self.pose}]' if self.pose else '')


def completeness(result, kind, pose, required):
    issues = []
    for field in required:
        if field not in result:
            issues.append(Finding('検査完全性', kind, f'結果に {field} がない', pose))
    if result.get('unchecked'):
        issues.append(Finding('検査完全性', kind, f"未検査={result['unchecked']}", pose))
    for field in ('budget_exceeded', 'truncated'):
        if result.get(field):
            issues.append(Finding('検査完全性', kind, f'{field}=true', pose))
    return issues


def measurements(result, expected, pose):
    issues = completeness(result, 'measure', pose, ('bodies',))
    bodies = result.get('bodies', [])
    found = {}
    for body in bodies:
        name, volume = body['name'], body.get('volume_mm3')
        if name in found:
            issues.append(Finding('検査完全性', name, 'ボディ名が重複', pose))
        if not body.get('closed') or not isinstance(volume, (int, float)) or not math.isfinite(volume) or volume <= 0:
            issues.append(Finding('検査完全性', name, '閉じた正体積の実体ではない', pose))
        else:
            found[name] = volume
    if set(found) != set(expected):
        issues.append(Finding('検査完全性', 'ボディ一覧',
                              f'欠落={sorted(set(expected)-set(found))}, 余分={sorted(set(found)-set(expected))}', pose))
    return found, issues


def pair(a, b):
    return tuple(sorted((a, b)))


def assess_pose(measure, interference, clearance, names, baseline, pose):
    volumes, issues = measurements(measure, names, pose)
    issues += completeness(interference, 'interference', pose,
                           ('interferences', 'unchecked', 'budget_exceeded', 'truncated', 'checked'))
    issues += completeness(clearance, 'clearance', pose, ('overlaps', 'near', 'unchecked', 'bodies'))
    for result, count_field in ((interference, 'checked'), (clearance, 'bodies')):
        if result.get(count_field) != len(names):
            issues.append(Finding('検査完全性', count_field, f"ボディ数={result.get(count_field)}, 期待={len(names)}", pose))
    relative = 0.0
    for name in set(names) & PRINTED.keys():
        if name in volumes and name in baseline:
            err = abs(volumes[name]-baseline[name])/baseline[name]
            relative = max(relative, err)
            if err > VOLUME_RTOL:
                issues.append(Finding('部品体積', name,
                    f'単体={baseline[name]:.6f}, 組立={volumes[name]:.6f}mm³, 相対差={err:.3g}', pose, err))
        elif name not in baseline:
            issues.append(Finding('部品体積', name, '単体の基準体積が取得できない', pose))
    # clearance 側だけに重なりが出た場合も見落とさない。
    overlaps = {}
    for row in interference.get('interferences', []) + clearance.get('overlaps', []):
        p = pair(row['a'], row['b'])
        overlaps[p] = max(overlaps.get(p, 0.0), row['volume_mm3'])
    for p, volume in overlaps.items():
        if volume > OVERLAP_LIMIT:
            issues.append(Finding('実体干渉', '/'.join(p), f'重なり={volume:.6f}mm³ > {OVERLAP_LIMIT}', pose, volume))
    distances = {p: 0.0 for p in overlaps}
    for row in clearance.get('near', []):
        distances[pair(row['a'], row['b'])] = row['distance_mm']
    gaps = {}
    for left, right, minimum in GAP_RULES:
        for a in left:
            for b in right:
                if a not in names or b not in names:
                    continue
                p = pair(a, b)
                # 完全な clearance=2 の結果に無いペアは 2mm 以上と分かる。
                distance = distances.get(p, CLEARANCE_QUERY)
                gaps[p] = distance
                if distance < minimum-1e-6:
                    issues.append(Finding('最小隙間', '/'.join(p),
                        f'隙間={distance:.6f}mm < {minimum:.1f}mm', pose, -distance))
    return issues, gaps, relative


def angles(limit, step):
    """端点と 0° も必ず含める (上限が刻みの倍数でない場合も)。"""
    if not math.isfinite(limit) or limit < 0:
        raise ValueError(f'掃引角度が不正: {limit}')
    n = math.floor(limit/step)
    return sorted({-float(limit), float(limit), 0.0} | {float(i*step) for i in range(-n, n+1)})


def pose_job(directory, index, pan, tilt, groups, baseline):
    cmds, names = scene(pan, tilt, groups)
    cmds += [command('inspect.measure', bodies=names),
             command('inspect.interference', bodies=names, budget_s=60),
             command('inspect.clearance', bodies=names, clearance=CLEARANCE_QUERY, min_volume=OVERLAP_LIMIT)]
    results = execute(cmds, directory, f'pose-{index}')
    label = f'pan={pan:+g}°, tilt={tilt:+g}°'
    return assess_pose(*results[-3:], names, baseline, label)


@dataclass
class Probe:
    name: str
    mode: str
    targets: tuple
    shapes: list
    minimum: float = PROBE_LIMIT
    scene: str = 'mounted'     # mounted = スマホを挟んで顎が開いた形 / printed = 設計に保存した印刷の形


def servo_frame(name, shapes):
    """サーボ座標で作った probe を首の傾きに回し、パン側としてチルト軸へ置く"""
    return shapes + [tilt_neck(name)] + place(name, B.AX)


def probes():
    rows = []
    # 首を留める M3 は、机上でデッキを外した状態で、デッキの裏から真上へ締める。ドライバ (Ø5) がデッキ裏から座ぐりの中の頭まで届く
    head = B.DECK_BOTTOM + D['deck_bolt_cb_depth'] - 3            # 頭の外面 (ダミーの頭は高さ 3)
    for i, (x, y) in enumerate(screw_positions(), 1):
        name = f'DriverNeck{i}'
        rows.append(Probe(name, 'clear', ('PanDeck', 'Neck'),
                          [cylinder(name, [x, y, head - 60], 5, 60 - 0.05)]))
    # 首の柱の下穴とナットの横穴が、柱から出ずに肉に囲まれている (下穴のまわり 1mm の筒が首の材料で埋まる)
    for i, (x, y) in enumerate(B.FOOT_SCREWS, 1):
        name = f'NeckBoltWall{i}'
        r_in, r_out, h = D['neck_pilot_d'] / 2, D['neck_pilot_d'] / 2 + 1, D['neck_nut_z'] - 0.5
        v = math.pi * (r_out ** 2 - r_in ** 2) * h
        rows.append(Probe(name, 'hit', ('Neck',),
                          [cylinder(name, [x, y, B.DECK_Z + 0.25], 2 * r_out, h),
                           cylinder(name, [x, y, B.DECK_Z], 2 * r_in, h + 1, 'Z', 'cut')] + place(name, [0, B.AX[1], B.AX[2]]),
                          v * 0.999))
    rows.append(Probe('DriverPan', 'clear', ('PanDeck',),
                      [cylinder('DriverPan', [0, 0, B.PAN_HORN_TOP], 5, B.DECK_TOP+100-B.PAN_HORN_TOP)]))
    # チルトのホーン中心ネジは、右の耳の工具穴から外側 (+X) へドライバを通して締める
    rows.append(Probe('DriverTilt', 'clear', ('Clip',),
                      [cylinder('DriverTilt', [B.HORN_TOP_X, B.AX[1], B.AX[2]], 5, 100, 'X')]))
    # サーボは横蓋を付ける前に左 (-X) から差し込む。差し込みの途中で首本体に当たらない (首の傾きは X 軸まわりなので、-X へずらせばよい)
    for distance in (2, 5, 10, 16, 25, 35):
        name = f'InsertServo{distance}'
        rows.append(Probe(name, 'clear', ('Neck',), [copy_body('TiltServo', name, [-distance, 0, 0])]))
    # クリップは、ホーンを右の耳に留めた状態で、ホーンの差し込み代 (horn_h) だけ +X にずらして上から首にかぶせ、
    # そこから -X へ寄せてホーンを軸に差す。かぶせる途中 (上へ 0/8/16mm) とずらした位置で、首・横蓋・サーボに当たらない。
    # 付けるのは外したときの形 (印刷の形) のクリップ
    shift = D['horn_h']
    for dx, up in ((shift, 0), (shift, 8), (shift, 16), (shift, 30), (shift / 2, 0)):
        for part, source in (('Clip', 'Clip'), ('Horn', 'TiltHorn')):
            name = f'{part}Mount{dx:g}_{up}'
            if part == 'Horn' and dx < shift:
                continue                                   # 横移動の途中はホーンが軸に掛かり始めているので、クリップだけ見る
            rows.append(Probe(name, 'clear', ('Neck', 'NeckCover', 'TiltServo'), [copy_body(source, name, [dx, 0, up])],
                              scene='printed'))
    # ホーンの腕ネジのドライバ (右の耳の外から。片腕ホーンの腕の穴 2 か所) と、ピン (左の耳の外から差し込む) の通り道を顎などがふさがない
    arm = math.radians(D['clip_arm_ang'])
    for i, r in enumerate((D['horn_screw_r1'], D['horn_screw_r2']), 1):
        py, pz = r * math.cos(arm), r * math.sin(arm)
        name = f'DriverHornArm{i}'
        rows.append(Probe(name, 'clear', ('Clip',),
                          [cylinder(name, [B.EAR_R_X1 + 1.5, py, pz], 4, 100, 'X')] + place(name, B.AX)))
    rows.append(Probe('PinPath', 'clear', ('Clip',),
                      [cylinder('PinPath', [-60, 0, 0], D['pin_head_d'] + 0.5, 60 + B.EAR_L_X0 - 0.1, 'X')] + place('PinPath', B.AX)))
    # サーボ線は軸側 (上) の端面から出る: フランジの穴の上端の空きで U ターン → サーボの底と横蓋の間 (舌の溝) を下る
    # → 首の溝 (コネクタ 7.6×2.5 が通る) → デッキの穴 → 裏の溝 → シェル天面の穴の内側へ落ちる。線の束は sv_wire_w×sv_wire_t
    w, t = SV['wire_w'], SV['wire_t']
    end = B.TILT_ZC + SV['body_l'] / 2                       # 軸側の端面 (サーボ座標の z)
    back = B.COVER_X1 + 0.2                                  # 戻りの線の外面 (横蓋の内面から 0.2)
    turn = (B.TILT_BODY_X0 + SV['wire_z'] - (back + t / 2)) / 2 + t / 2   # U ターンの外側の半径
    rows.append(Probe('WireTurn', 'clear', ('Neck', 'NeckCover', 'TiltServo'), servo_frame('WireTurn', [
        box('WireTurn', [back, -w / 2, end + 0.1], [B.TILT_BODY_X0 + SV['wire_z'] + t / 2 - back, w, turn])])))
    rows.append(Probe('WireUnderServo', 'clear', ('Neck', 'NeckCover', 'TiltServo'), servo_frame('WireUnderServo', [
        box('WireUnderServo', [back, -w / 2, B.TILT_ZC - B.FLANGE_HALF - 0.5],     # 下端は WireNeck の上端と重ねる
            [t, w, end + 0.1 - (B.TILT_ZC - B.FLANGE_HALF - 0.5)])])))
    # パンサーボの線: 軸側 (+X) の壁を抜けて出る。サーボは前 (+Y) から横に滑らせて入れるので、線の根元が前まで抜けられる。
    # 線の中心は、底から 0 の個体と sv_wire_z の個体がある。両方の高さを通す
    pz = B.PAN_SERVO_BOTTOM - t / 2
    px = B.SERVO_CX + SV['body_l'] / 2 + 0.1
    rows.append(Probe('WirePanExit', 'clear', ('BottomPlate',),
                      [box('WirePanExit', [px, -w / 2, pz], [B.SERVO_CX + D['saddle_walls'][1][1] + 1 - px,
                                                                 w / 2 + D['saddle_wall_w'] / 2 + 1, SV['wire_z'] + t])]))
    x0 = B.COVER_X1 + 0.25
    z_top = B.TILT_ZC - B.FLANGE_HALF
    rows.append(Probe('WireNeck', 'clear', ('Neck', 'NeckCover'), servo_frame('WireNeck', [
        box('WireNeck', [x0, -3.8, -B.NECK_LEN + 20], [D['wire_ch_w'] - 0.5, 7.6, z_top + B.NECK_LEN - 20 - 0.5])])))
    wy = B.AX[1] + B.WIRE_EXIT_Y
    rows.extend([
        Probe('WireDeckHole', 'clear', ('PanDeck', 'Neck', 'NeckCover'),
              [box('WireDeckHole', [B.WIRE_X-1.25, wy-3.8, B.DECK_BOTTOM-0.5], [2.5, 7.6, D['deck_t']+D['foot_t']+1])]),
        Probe('WireGroove', 'clear', ('PanDeck',),
              [box('WireGroove', [B.WIRE_X-1, wy, B.DECK_BOTTOM], [2, D['groove_len']-0.5, 2])]),
        Probe('WireDrop', 'clear', ('PanDeck', 'BaseShell'),
              [cylinder('WireDrop', [B.WIRE_X, wy+D['groove_len']-1.5, D['shell_top']-4],
                        2.4, B.DECK_BOTTOM+2-(D['shell_top']-4))]),
    ])
    # 土台に入れるケーブルの丸穴 (背面、後ろの柱の右) が壁を抜けている
    rows.append(Probe('CableHole', 'clear', ('BaseShell',),
                      [cylinder('CableHole', [D['shell_cable_hole_x'], -D['base_d'] / 2 - 1, D['shell_cable_hole_z']],
                                D['shell_cable_hole_d'] - 1, D['shell_wall'] + 4, 'Y')]))
    # 延長線との中継コネクタ (8×3×30) は首の溝 (長さ約 24) に入らないので、Motion Base の上に左右向きに寝かせる
    rows.append(Probe('ConnJunction', 'clear', ('PanDeck', 'BaseShell', 'MotionBase', 'AtomLite', 'PanServo', 'PanHorn'),
                      [box('ConnJunction', [B.WIRE_X, D['stack_z']-4, D['plate_t']+MB['h']+0.1], [30, 8, 3])]))
    # スマホの保持 (顎が開いた形で): スマホの面の一部を少しずらした小片が、それぞれの受け (前爪・バー・下受け・顎) に当たる。
    # 小片はその受けの範囲だけに置くので、片側の受けが欠ければその probe が落ちる
    ph_y0, ph_y1, g = B.PHONE_BACK, B.PHONE_BACK + PH['t'], D['grip']
    half = PH['w'] / 2
    for s_, side in ((1, 'R'), (-1, 'L')):
        def xs(a, b):
            return [a, b] if s_ > 0 else [-b, -a]
        for name, (x0, x1), y, z, size in (
                (f'PhoneClaw{side}', xs(half - D['claw_w'] + 0.5, half - 0.5), ph_y1 + 0.5, 0, (None, 1, 10)),   # 前へ
                (f'PhoneHook{side}', xs(D['hook_x_in'] + 0.5, half - 0.5), ph_y0 + 1, -g - 1, (None, PH['t'] - 2, 1)),  # 下へ
                (f'PhoneJaw{side}', xs(half + 0.2, half + 1.2), ph_y0 + 1, 0, (None, PH['t'] - 2, 10))):     # 横へ
            rows.append(Probe(name, 'hit', ('Clip',),
                              [box(name, [x0, y, z], [x1 - x0, size[1], size[2]])] + place(name, B.AX)))
    bar_x = B.EAR_R_X0 - 2                      # 耳の板に当たって合格しないよう、左右の耳の間だけに置く
    rows.append(Probe('PhoneBar', 'hit', ('Clip',),
                      [box('PhoneBar', [-bar_x, ph_y0 - 1, D['bar_z0'] + 2], [2 * bar_x, 1, 10])] + place('PhoneBar', B.AX)))
    # 締め代: 外したときの形 (印刷の形) は、スマホと左右の顎で squeeze ずつ重なる。必要量は設計に保存した締め代から出す
    contact = 2 * D['clip_squeeze'] * PH['t'] * (D['clip_top'] + D['grip'])
    rows.append(Probe('ClipFree', 'hit', ('Phone',), [copy_body('Clip', 'ClipFree')], contact * 0.8, scene='printed'))
    # ホーンが右の耳の座ぐりの底に着いている / 左のピンは横蓋の穴で回る (直径差 0.2 以上)、左の耳の穴は緩くない
    # 着座の誤差は 0.1 まで: ホーンを 0.1 押すと相手に食い込む (押さない位置で重ならないことは組立の干渉検査が見る)
    rows.append(Probe('HornSeat', 'hit', ('Clip',), [copy_body('TiltHorn', 'HornSeat', [0.1, 0, 0])]))
    # パンのホーンの上面がデッキ裏の座ぐりの底に着いている
    rows.append(Probe('PanHornSeat', 'hit', ('PanDeck',), [copy_body('PanHorn', 'PanHornSeat', [0, 0, 0.1])]))
    rows.append(Probe('PivotRun', 'clear', ('NeckCover',),
                      [cylinder('PivotRun', [B.COVER_X0-1, 0, 0], D['pin_d']+0.2, D['cover_hole_depth']+0.5, 'X')] +
                      place('PivotRun', B.AX)))
    # ピンの掛かり: 実際のピンの軸が、横蓋の穴の入口から 2.5mm の深さまで入っている (中空なので軸の肉の半径だけを見る)
    r_out, r_in = (D['pin_d'] - 0.6) / 2, (D['pin_bore_d'] + 0.6) / 2
    rows.append(Probe('PinEngage', 'hit', ('PivotPin',),
                      [cylinder('PinEngage', [B.COVER_X0, 0, 0], 2 * r_out, 2.5, 'X'),
                       cylinder('PinEngage', [B.COVER_X0 - 1, 0, 0], 2 * r_in, 4.5, 'X', 'cut')] + place('PinEngage', B.AX),
                      math.pi * (r_out ** 2 - r_in ** 2) * 2.5 * 0.999))
    rows.append(Probe('PinGrip', 'hit', ('Clip',),
                      [cylinder('PinGrip', [B.EAR_L_X0, 0, 0], D['pin_grip_d']+PIVOT_FIT, D['ear_t'], 'X')] + place('PinGrip', B.AX)))
    # 肉が残っていること (アプリで形を直接直したときの見張り): 箱の中がすべて部品の材料で埋まっている
    wall = B.NECK_X1 - B.POCKET_X1 - 0.1                 # 首の右の壁 (サーボポケットの奥と首の右面の間)。ボスのだるま形の長穴を避けた高さで見る
    slot_low = -(SV['boss_len'] - SV['boss_d']) - (SV['boss_d'] + D['boss_slot_clr']) / 2
    z0, z1 = B.TILT_ZC - 10.5, slot_low - 0.3
    v = wall * 10 * (z1 - z0)
    rows.append(Probe('NeckRightWall', 'hit', ('Neck',), servo_frame('NeckRightWall', [
        box('NeckRightWall', [B.POCKET_X1 + 0.05, -5, z0], [wall, 10, z1 - z0])]), v * 0.999))
    bar = B.PHONE_BACK - B.CLIP_Y0 - 0.1                 # クリップの背中のバー (左右の耳の間)
    v = 20 * bar * (D['clip_top'] - D['bar_z0'] - 2)
    rows.append(Probe('ClipBarWall', 'hit', ('Clip',), [box('ClipBarWall', [-10, B.CLIP_Y0 + 0.05, D['bar_z0'] + 1],
                                                           [20, bar, D['clip_top'] - D['bar_z0'] - 2])] + place('ClipBarWall', B.AX),
                      v * 0.999))
    return rows


def assess_probe(probe, result):
    issues = completeness(result, probe.name, 'pan=0°, tilt=0°', ('overlaps', 'near', 'unchecked'))
    overlaps = {}
    for r in result.get('overlaps', []) + result.get('near', []):
        if probe.name not in (r['a'], r['b']):
            issues.append(Finding('検査完全性', probe.name, '指定外の probe ペアが結果にある'))
            continue
        other = r['b'] if r['a'] == probe.name else r['a']
        if other not in probe.targets:
            issues.append(Finding('検査完全性', probe.name, f'指定外の相手={other}'))
        overlaps[other] = max(overlaps.get(other, 0.0), r.get('volume_mm3', r.get('overlap_mm3', 0.0)))
    for target in probe.targets:
        volume = overlaps.get(target, 0.0)
        failed = (volume > PROBE_LIMIT if probe.mode == 'clear'
                  else volume <= 0 or volume < probe.minimum)
        if failed:
            issues.append(Finding('probe', f'{probe.name}/{target}',
                f'{probe.mode}: 重なり={volume:.6f}mm³, ' +
                (f'許容≤{PROBE_LIMIT:g}' if probe.mode == 'clear' else
                 (f'必要≥{probe.minimum:.6f}mm³' if probe.minimum > 0 else '正の重なりが必要')),
                'pan=0°, tilt=0°', volume))
    return issues, max(overlaps.values(), default=0.0)


def probe_job(directory, baseline):
    issues, status = [], []
    for kind in ('mounted', 'printed'):
        cmds, names = scene(mounted=(kind == 'mounted'))
        rows = [p for p in probes() if p.scene == kind]
        for p in rows:
            cmds.extend(p.shapes)
        expected = names + [p.name for p in rows]
        cmds.append(command('inspect.measure', bodies=expected))
        for p in rows:
            cmds.append(command('inspect.clearance', bodies=[p.name], against=list(p.targets),
                                clearance=0, min_volume=PROBE_LIMIT))
        results = execute(cmds, directory, f'probes-{kind}')
        volumes, found = measurements(results[-len(rows)-1], expected, f'probe シーン ({kind})')
        issues += found
        # 印刷部品の体積が probe の生成で変わっていない (mounted は締め代 0 の基準、printed は設計そのままの体積と比べる)
        ref = baseline if kind == 'mounted' else {n: B.BODIES[n]['volume_mm3'] for n in PRINTED}
        for name in PRINTED:
            if name in volumes and name in ref and abs(volumes[name]-ref[name])/ref[name] > VOLUME_RTOL:
                issues.append(Finding('部品体積', name, f'probe 生成で印刷部品の体積が変化 ({kind})'))
        for p, result in zip(rows, results[-len(rows):]):
            failures, volume = assess_probe(p, result)
            issues.extend(failures)
            status.append((p, failures, volume))
    return issues, status


def stl_components(path):
    """バイナリ STL の三角形を共有辺で union-find。頂点だけの接触は結合しない。

    頂点は STL に記録された float32 座標の完全一致を使う。距離による溶接は
    近接した別部品をつなぐため行わない。-0.0 と +0.0 は tuple 比較で同一。
    """
    with open(path, 'rb') as stream:
        header = stream.read(84)
        if len(header) != 84:
            raise ValueError('STL ヘッダが短い')
        count = struct.unpack_from('<I', header, 80)[0]
        if count == 0 or Path(path).stat().st_size != 84+50*count:
            raise ValueError('空または不正なバイナリ STL サイズ')
        parent = list(range(count))
        def root(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        edges = {}
        for i in range(count):
            values = struct.unpack('<12fH', stream.read(50))
            vertices = [tuple(values[k:k+3]) for k in (3, 6, 9)]
            if not all(math.isfinite(v) for p in vertices for v in p) or len(set(vertices)) != 3:
                raise ValueError(f'三角形 {i} の頂点が不正')
            for a, b in ((0, 1), (1, 2), (2, 0)):
                edge = tuple(sorted((vertices[a], vertices[b])))
                if edge in edges:
                    parent[root(i)] = root(edges[edge])
                else:
                    edges[edge] = i
    return len({root(i) for i in range(count)})


def check_stl(path, name):
    try:
        count = stl_components(path)
        return ([] if count == 1 else [Finding('STL 連結', name, f'成分数={count} (期待=1)', value=count)]), count
    except (OSError, ValueError, struct.error) as exc:
        return [Finding('STL 連結', name, str(exc))], None


def baseline_job(directory):
    """印刷部品の体積の基準 (スマホを挟んだ形、動かす前)"""
    result = execute(mount() + [command('inspect.measure', bodies=list(PRINTED))], directory, 'baseline')[-1]
    return measurements(result, list(PRINTED), '単体')


def design_rules():
    """設計の寸法どうしの条件 (以前は生成時の assert)。アプリで直した値もここで見る"""
    rules = [
        (0.5 <= B.HUB_H <= 4, f'デッキ裏のホーン座の高さ hub_h={B.HUB_H:.2f} が 0.5〜4 の外 (パンサーボ高さ・pan_gap・horn_top_above_tip)'),
        (abs(B.EAR_R_X1 + B.EAR_L_X0) < 1e-6, f'左右の耳の外面が対称でない ({B.EAR_L_X0:.3f} / {B.EAR_R_X1:.3f})'),
        (B.NECK_X1 - B.POCKET_X1 >= 2, f'首の右壁が薄い ({B.NECK_X1 - B.POCKET_X1:.2f}mm < 2)'),
        (B.PAN_SERVO_BOTTOM - SV['bottom_bump'] - (D['plate_t'] + D['saddle_base_h']) >= 1,
         '底に出っ張りのあるパンサーボがサドルの台に近い (1mm 未満)'),
        (B.EAR_R_X1 < D['hook_x_in'] and -B.EAR_L_X0 < D['hook_x_in'], '耳が下受け・顎に重なる'),
        (math.hypot(B.AX[1] + B.WIRE_EXIT_Y, B.WIRE_X) + D['cable_hole_d'] / 2 <= 45,
         'デッキの線の穴が摺動パッドの輪 (半径 46〜50) に掛かる'),
        (D['pin_len'] <= D['ear_t'] + D['cover_gap'] + D['cover_hole_depth'] - 0.3, 'ピンが横蓋の穴の底に当たる'),
        (D['pin_len'] - D['ear_t'] - D['cover_gap'] >= 2.5, 'ピンが横蓋の穴に 2.5mm 以上掛からない (左の軸が片持ちになる)'),
        (math.degrees(math.atan2(D['clip_top'], B.CLIP_Y0 + D['ear_r'])) >= 45,
         '耳の斜めの辺が寝すぎて、逆さ印刷でサポートが要る'),
    ]
    issues = [Finding('設計条件', 'params', msg) for ok, msg in rules if not ok]
    bodies = set(B.BODIES)
    expected = set(MOTION) | NOT_ASSEMBLED
    if bodies != expected:
        issues.append(Finding('設計条件', 'ボディ一覧', f'設計にない={sorted(expected - bodies)}, 動きのグループが未定={sorted(bodies - expected)}'))
    return issues


def run(verbose=True) -> list[str]:
    start = time.monotonic()
    findings, baseline, gap_minima = [], {}, {}
    max_relative = 0.0
    def say(message):
        if verbose:
            print(message, flush=True)
    say('組立検査: 開始 (単位 mm / mm³、実体干渉の許容 0.01mm³)')
    rules = design_rules()
    findings.extend(rules)
    say(f"設計条件: {'FAIL' if rules else 'OK'} ({len(rules)} 件)")
    with tempfile.TemporaryDirectory(prefix='check-assembly-') as directory:
        # 浮いた塊: 今の設計から書き出した STL で数える (cad/parts は前回の書き出しのままのことがある)
        try:
            paths, _ = B.export_stls(dest=str(Path(directory)/'stl'))
        except Exception as exc:
            paths = {}
            findings.append(Finding('検査実行', 'STL 書き出し', str(exc)))
        for name in B.PART_NAMES:
            errors, count = check_stl(paths.get(name, Path(directory)/'missing.stl'), name)
            findings.extend(errors)
            say(f"STL 連結: {'FAIL' if errors else 'OK'} {name}: 成分数={count if count is not None else '取得不可'}")
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            try:
                volumes, errors = baseline_job(directory)
                baseline.update(volumes)
                findings.extend(errors)
            except Exception as exc:
                findings.append(Finding('検査実行', '単体体積', str(exc)))
            say(f"単体体積: {'OK' if len(baseline) == len(PRINTED) else 'FAIL'} {len(baseline)}/{len(PRINTED)} 部品")
            jobs = [(0, a, ('pan', 'tilt')) for a in angles(float(D['tilt_check']), 5)]
            jobs += [(a, 0, ('base', 'pan', 'tilt')) for a in angles(float(D['pan_check']), 10)]
            jobs += [(sp*float(D['pan_check']), st*float(D['tilt_check']), ('base', 'pan', 'tilt'))
                     for sp in (1, -1) for st in (1, -1)]
            say(f'姿勢掃引: チルト {len(angles(float(D["tilt_check"]), 5))} + パン {len(angles(float(D["pan_check"]), 10))} + 両端の組み合わせ 4 姿勢、並列数={WORKERS}')
            futures = {pool.submit(pose_job, directory, i, pan, tilt, groups, baseline): (pan, tilt)
                       for i, (pan, tilt, groups) in enumerate(jobs)}
            probe_future = pool.submit(probe_job, directory, baseline)
            completed = 0
            for future in as_completed(futures):
                pan, tilt = futures[future]
                try:
                    errors, gaps, relative = future.result()
                    findings.extend(errors)
                    max_relative = max(max_relative, relative)
                    for p, gap in gaps.items():
                        if p not in gap_minima or gap < gap_minima[p][0]:
                            gap_minima[p] = (gap, f'pan={pan:+g}°, tilt={tilt:+g}°')
                except Exception as exc:
                    findings.append(Finding('検査実行', '姿勢掃引', str(exc), f'pan={pan:+g}°, tilt={tilt:+g}°'))
                completed += 1
                if completed % 10 == 0 or completed == len(jobs):
                    say(f'姿勢掃引: {completed}/{len(jobs)} 完了')
            try:
                errors, status = probe_future.result()
                findings.extend(errors)
                for p, failures, volume in status:
                    say(f"probe: {'FAIL' if failures else 'OK'} {p.name} ({p.mode}): 最大重なり={volume:.6f}" +
                        ((f', 必要≥{p.minimum:.6f}' if p.minimum > 0 else ', 必要>0') if p.mode == 'hit' else ''))
            except Exception as exc:
                findings.append(Finding('検査実行', 'probe', str(exc)))
    for kind in ('設計条件', '検査実行', '検査完全性', '実体干渉', '最小隙間', '部品体積'):
        selected = [f for f in findings if f.kind == kind]
        say(f"{kind}: {'FAIL' if selected else 'OK'} ({len(selected)} 件)" +
            (f', 最大相対差={max_relative:.3g} / 許容={VOLUME_RTOL:g}' if kind == '部品体積' else ''))
    for p, (gap, pose) in sorted(gap_minima.items()):
        say(f"隙間 {'/'.join(p)}: {f'≥{CLEARANCE_QUERY:.6f}' if gap >= CLEARANCE_QUERY else f'{gap:.6f}'}mm [{pose}]")
    # 同じペアの姿勢違いは最悪値と件数にまとめ、返り値は各姿勢の詳細を保持する。
    grouped = {}
    for f in findings:
        grouped.setdefault((f.kind, f.key), []).append(f)
    for key in sorted(grouped):
        rows = grouped[key]
        worst = max(rows, key=lambda f: f.value)
        say('FAIL ' + worst.message() + (f' (計{len(rows)}件)' if len(rows) > 1 else ''))
    say(f"組立検査: {'FAIL' if findings else 'OK'} 失敗={len(findings)}件、所要={time.monotonic()-start:.2f}秒")
    return [f.message() for f in findings]


def selftest(verbose=True):
    """意図的な破損を本番の判定関数へ渡す。CAD 判定も本物の CLI を使う。"""
    failures = []
    def expect(label, condition):
        if verbose:
            print(f"自己テスト: {'OK' if condition else 'FAIL'} {label}", flush=True)
        if not condition:
            failures.append(label)
    with tempfile.TemporaryDirectory(prefix='check-assembly-selftest-') as directory:
        names = ['Neck', 'Clip']
        def checks():
            return [command('inspect.measure', bodies=names), command('inspect.interference', bodies=names),
                    command('inspect.clearance', bodies=names, clearance=2.0)]
        cmds = mount() + checks() + [move(['Clip'], translate=[-2.5, 0, 0])] + checks()
        result = execute(cmds, directory, 'shift')
        clean = result[-7:-4]
        broken = result[-3:]
        baseline, errors = measurements(clean[0], names, '自己テスト 基準')
        expect('首とクリップの単体測定', not errors)
        ok, _, _ = assess_pose(*clean, names, baseline, '自己テスト 正常')
        bad, _, _ = assess_pose(*broken, names, baseline, '自己テスト -X2.5mm')
        expect('正常配置は干渉・隙間・体積 OK', not ok)
        expect('Clip -X2.5mm と Neck の干渉を検出',
               any(f.kind == '実体干渉' and f.key == 'Clip/Neck' for f in bad))
        altered = copy.deepcopy(clean)
        altered[0]['bodies'][0]['volume_mm3'] *= 0.99
        expect('組立時の 1% の削り込みを検出',
               any(f.kind == '部品体積' for f in assess_pose(*altered, names, baseline, '体積破損')[0]))
        for field, value in (('unchecked', [{'a': 'Clip', 'b': 'Neck', 'reason': 'test'}]),
                             ('budget_exceeded', True), ('truncated', True)):
            altered = copy.deepcopy(clean)
            altered[1][field] = value
            expect(f'{field} を FAIL 扱い',
                   any(f.kind == '検査完全性' for f in assess_pose(*altered, names, baseline, field)[0]))
        altered = copy.deepcopy(clean)
        altered[0]['bodies'].pop()
        expect('期待したボディの欠落を検出',
               any(f.kind == '検査完全性' for f in assess_pose(*altered, names, baseline, '欠落')[0]))
        cmds = [box('PanDeck', [0, 0, 0], [1, 1, 1]), box('BaseShell', [1.25, 0, 0], [1, 1, 1])]
        result = execute(cmds + [command('inspect.measure'), command('inspect.interference'),
                                command('inspect.clearance', clearance=2.0)], directory, 'gap', design=False)
        ref, _ = measurements(result[-3], ['PanDeck', 'BaseShell'], '')
        expect('0.25mm の隙間を 0.5mm 要求で検出', any(f.kind == '最小隙間' for f in
               assess_pose(*result[-3:], ['PanDeck', 'BaseShell'], ref, '隙間破損')[0]))
        probe = Probe('PanDeck', 'clear', ('BaseShell',), [])
        expect('clear probe の正常な隙間を確認', not assess_probe(probe, result[-1])[0])
        probe.mode = 'hit'
        expect('hit probe の空振りを検出', bool(assess_probe(probe, result[-1])[0]))
        probe.mode = 'clear'
        result = execute(cmds + [move(['BaseShell'], translate=[-0.5, 0, 0]),
                                command('inspect.clearance', bodies=['PanDeck'], against=['BaseShell'],
                                        min_volume=PROBE_LIMIT)], directory, 'probe', design=False)[-1]
        expect('clear probe の重なりを検出', bool(assess_probe(probe, result)[0]))
        probe.mode, probe.minimum = 'hit', 0.2
        expect('hit probe の支えを確認', not assess_probe(probe, result)[0])
        probe.minimum = 0.3
        expect('hit probe の必要体積不足を検出', bool(assess_probe(probe, result)[0]))
        for label, shapes, expected in (
                ('connected', [box('Test', [0, 0, 0], [2, 2, 2])], 1),
                ('detached', [box('Test', [0, 0, 0], [2, 2, 2]), box('Test', [5, 5, 5], [1, 1, 1], 'join')], 2)):
            execute(shapes, directory, label, stl=True, design=False)
            errors, count = check_stl(Path(directory)/f'{label}.stl', label)
            expect(f'STL {label}: 成分数={expected}', count == expected and bool(errors) == (expected != 1))
        # 頂点だけの共有を辺共有と取り違えない (STL 処理の例外範囲で作る fixture)。
        path = Path(directory)/'vertex-only.stl'
        triangles = [((0, 0, 0), (1, 0, 0), (0, 1, 0)),
                     ((0, 0, 0), (-1, 0, 0), (0, -1, 0))]
        with path.open('wb') as stream:
            stream.write(bytes(80)+struct.pack('<I', len(triangles)))
            for triangle in triangles:
                stream.write(struct.pack('<12fH', 0, 0, 1, *(v for p in triangle for v in p), 0))
        expect('STL 頂点だけの共有は成分数=2', stl_components(path) == 2)
        expect('STL 欠落を検出', bool(check_stl(Path(directory)/'missing.stl', 'missing')[0]))
    if verbose:
        print(f"自己テスト: {'FAIL' if failures else 'OK'} 失敗={len(failures)}件", flush=True)
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--selftest', action='store_true', help='壊した入力の検出を確認する')
    args = parser.parse_args()
    try:
        failures = selftest() if args.selftest else run()
    except Exception as exc:
        print(f'検査実行: FAIL {type(exc).__name__}: {exc}', flush=True)
        return 1
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())
