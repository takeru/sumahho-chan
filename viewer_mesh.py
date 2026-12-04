# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "fast-simplification"]
# ///
"""印刷部品の CAD 形状を showcase / simulator で描けるメッシュにする (build.py から uv run で呼ぶ)

cad/parts/*.stl (build.py が設計 cad/sumahho.json から書いた、組立の座標のもの) を読み、
二次誤差メトリクスの間引き (fast-simplification) で三角形を減らして viewer-mesh.js に書く。
ビューアの座標は x=右・y=上・z=前 (CAD の X, Z, Y)。チルト部品はチルト軸が原点。
"""
import base64
import json
import os
import struct
import sys

import numpy as np
import fast_simplification

sys.dont_write_bytecode = True
import build as B

# 部品ごとの三角形数の目安 (Canvas 2D の画家のアルゴリズムで毎フレーム並べ替えるので合計 2 万程度に抑える)
TARGET = {"base-shell": 4000, "bottom-plate": 3000, "pan-deck": 3000, "neck": 3000,
          "neck-cover": 1200, "clip": 5000, "pivot-pin": 400}
QUANT = 0.1   # 頂点を 0.1mm 単位の int16 で持つ
OUT = "viewer-mesh.js"


def read_stl(path):
    raw = open(path, "rb").read()
    n = struct.unpack_from("<I", raw, 80)[0]
    rec = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    tri = np.frombuffer(raw, dtype=rec, count=n, offset=84)["v"].reshape(-1, 3).astype(np.float64)
    verts, inv = np.unique(np.round(tri, 4), axis=0, return_inverse=True)   # STL は三角形ごとに頂点を持つので共有する
    return verts, inv.reshape(-1, 3)


def to_viewer(name, verts, faces):
    p = B.PLACEMENTS[name]
    v = verts - (np.array(B.AX, dtype=float) if p["group"] == "tilt" else 0)   # STL は組立の座標。チルト部品だけ軸を原点に
    v = v[:, [0, 2, 1]]                          # CAD (X, Y, Z) -> ビューア (x, y=上, z=前)
    return v, faces[:, ::-1].copy(), p["group"]  # 軸を入れ替えると左右が反転するので巻き順を戻す (外向き法線を保つ)


def b64(arr):
    return base64.b64encode(arr.tobytes()).decode("ascii")


def main():
    out = {}
    for name, target in TARGET.items():
        verts, faces = read_stl(os.path.join(B.ROOT, "cad", "parts", name + ".stl"))
        if len(faces) > target:
            verts, faces = fast_simplification.simplify(verts.astype(np.float32), faces.astype(np.int32),
                                                        target_count=target)
        v, f, group = to_viewer(name, np.asarray(verts, dtype=float), np.asarray(faces))
        q, inv = np.unique(np.round(v / QUANT), axis=0, return_inverse=True)   # 量子化で重なった頂点は 1 つにまとめ、
        f = inv.reshape(-1)[f]                                                  # 潰れた三角形を捨てる (輪郭線の誤判定のもと)
        f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 2] != f[:, 0])]
        assert np.abs(q).max() < 32767 and len(q) < 65536, name
        out[name] = {"group": group, "v": b64(q.astype("<i2")), "t": b64(f.astype("<u2"))}
        print(f"  {name}: {len(f)} 三角形")
    js = ("/* build.py (viewer_mesh.py) が cad/parts/*.stl から生成 — 手で編集しない。\n"
          f"   v: 頂点 (int16 LE、{QUANT}mm 単位、x=右 y=上 z=前、チルト部品はチルト軸が原点) / t: 三角形の頂点番号 (uint16 LE) */\n"
          f"const VIEWER_MESH = {json.dumps(out, separators=(',', ':'))};\n")
    for d in ("", "docs"):
        with open(os.path.join(B.ROOT, d, OUT), "w", encoding="utf-8") as fp:
            fp.write(js)


if __name__ == "__main__":
    main()
