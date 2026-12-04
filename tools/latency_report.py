#!/usr/bin/env python3
"""agent.py の往復ログ (AGENT_LOG の JSON Lines) を、構成ごとの比較表にまとめる。

  python3 tools/latency_report.py turns.jsonl [もう1つ.jsonl ...]

構成は (case, 耳, 頭脳, モデル, 読み上げ) の組で分ける。case は agent.py 起動時の AGENT_CASE。
集計するのは成功した往復 (outcome が ok) だけで、失敗は件数として別に出す。
値が取れなかった項目は「—」。0 で埋めたり、別の起点で代用したりはしない。
負の値 (時計のずれなど) は集計から外し、外した件数を注記する。
90 パーセンタイルは、小さい順に並べて ceil(0.9 × 件数) 番目の値 (最近順位法)。
"""

import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

# 表に出す項目 (ログの ms のキー, 見出し)。区間どうしは重なるので、足し合わせない
METRICS = [
    ("speech_end_to_heard", "話し終わりの通知→文字"),
    ("record_stop_to_heard", "録音停止の要求→文字"),
    ("think", "考える"),
    ("heard_to_tts_request", "文字→読み上げ要求"),
    ("speech_end_to_tts_request", "話し終わりの通知→読み上げ要求"),
    ("tts_call", "読み上げの呼び出し"),
]


def read_turns(paths: list[str]) -> list[dict]:
    turns = []
    for path in paths:
        for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                turns.append(json.loads(line))
            except ValueError:
                print(f"(読めない行を飛ばす: {path}:{number})", file=sys.stderr)
    return turns


def p90(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[math.ceil(0.9 * len(ordered)) - 1]


def cell(values: list[float]) -> str:
    """中央値 / 90 パーセンタイル (件数)。単位は秒。"""
    if not values:
        return "—"
    return f"{statistics.median(values) / 1000:.2f} / {p90(values) / 1000:.2f} ({len(values)})"


def md(text: str) -> str:
    """表のセルに入れても列や行が崩れないようにする (実験ラベルは自由入力なので)。"""
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def report(turns: list[dict]) -> str:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for turn in turns:
        key = tuple(str(turn.get(name) or "") for name in ("case", "ear", "brain", "model", "speaker"))
        groups[key].append(turn)

    used = [(key, title) for key, title in METRICS
            if any(key in (t.get("ms") or {}) for t in turns)]
    header = ["case", "耳", "頭脳", "モデル", "読み上げ", "成功", "失敗", *(title for _, title in used)]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    negatives = 0
    for key in sorted(groups):
        rows = groups[key]
        ok = [t for t in rows if t.get("outcome") == "ok"]
        failed = sum(1 for t in rows if t.get("outcome") not in ("ok", "quit"))
        cells = []
        for metric, _ in used:
            values = [t["ms"][metric] for t in ok if isinstance((t.get("ms") or {}).get(metric), (int, float))]
            negatives += sum(1 for v in values if v < 0)
            cells.append(cell([v for v in values if v >= 0]))
        lines.append("| " + " | ".join([*(md(part) or "—" for part in key), str(len(ok)), str(failed), *cells]) + " |")
    lines.append("")
    lines.append("各項目は「中央値 / 90 パーセンタイル (件数)」。単位は秒。成功した往復だけを集計。")
    lines.append("「読み上げ要求」は読み上げコマンドを呼んだ時刻で、実際に音が出始めた時刻ではない。")
    if negatives:
        lines.append(f"負の値 {negatives} 件は集計から外した (ページと agent.py の時計のずれなど)。")
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    print(report(read_turns(sys.argv[1:])))
