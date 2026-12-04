#!/usr/bin/env python3
"""USB シリアルから首 (ATOM) にコマンドを送り、返ってきた行を表示する。スマホなしでの動作確認用。

  uv run --with pyserial tools/neck_serial.py /dev/cu.usbserial-XXXX "SWAY OFF" "PAN 10" "PAN 170" CENTER
  uv run --with pyserial tools/neck_serial.py --hold 3 /dev/cu.usbserial-XXXX "TILT 40" "TILT 140"
  uv run --with pyserial tools/neck_serial.py /dev/cu.usbserial-XXXX          # 対話: 1 行ずつ入力 (空行で終了)

コマンドは NECK.md の一覧と同じ (PAN / TILT / LOOK / CENTER / NOD / SHAKE / SWAY)。
1 つ送るごとに、首が「着いた」と返す (neck: at ...) まで待ってから次を送る。--hold は、着いたあとに止めておく秒数 (既定 1)。
"""

import sys
import time

import serial

BOOT_LIMIT_S = 15  # 起動を待つ上限。再起動を繰り返しているときに、いつまでも待たないため
ARRIVE_LIMIT_S = 10  # 「着いた」を待つ上限 (端から端までで 2 秒、うなずきで 3 秒ほど)


def read_until(port: serial.Serial, marker: bytes, limit: float, quiet: float | None = None) -> str:
    """marker が届くまで読み、届いた分はその場で表示する。

    戻り値: "found" / "timeout" (limit まで待っても来ない) / "silent" (quiet 秒のあいだ何も届かなかった)。
    """
    seen, start, last = b"", time.monotonic(), time.monotonic()
    while marker not in seen:
        now = time.monotonic()
        if now - start > limit:
            return "timeout"
        if quiet is not None and not seen and now - last > quiet:
            return "silent"
        data = port.read(4096)
        if data:
            seen += data
            sys.stdout.write(data.decode("utf-8", "replace"))
            sys.stdout.flush()
    return "found"


def open_port(path: str) -> serial.Serial:
    """ポートを開き、首がコマンドを受けられるようになるまで待つ。

    ポートを開くと ATOM が再起動することがある (macOS で、DTR / RTS を下げて開いても起きた)。
    起動の最後に出る "neck ready" を待たずに送ると、コマンドが起動中に捨てられる。
    再起動しなかった場合は何も出ないので、1 秒待って先へ進む (動いているかは、送ったあとの返事で確かめる)。
    """
    port = serial.Serial()
    port.port, port.baudrate, port.timeout = path, 115200, 0.1
    port.dtr = port.rts = False
    port.open()
    if read_until(port, b"neck ready", BOOT_LIMIT_S, quiet=1.0) == "timeout":
        port.close()
        sys.exit(f"\n首の起動が {BOOT_LIMIT_S} 秒たっても終わりません (再起動を繰り返している、または起動の途中で止まっている)。")
    return port


def send(port: serial.Serial, command: str, hold: float) -> None:
    port.write((command + "\n").encode("utf-8"))
    if read_until(port, b"neck: at ", ARRIVE_LIMIT_S) != "found":
        port.close()
        sys.exit(f"\n「{command}」に、首から「着いた」の返事がありません。")
    read_until(port, b"\x00never\x00", hold)  # 止めておくあいだも、届いた行は表示する


if __name__ == "__main__":
    args = sys.argv[1:]
    hold = 1.0
    if args[:1] == ["--hold"] and len(args) >= 2:
        hold, args = float(args[1]), args[2:]
    if not args:
        sys.exit(__doc__)
    neck = open_port(args[0])
    if len(args) > 1:
        for cmd in args[1:]:
            send(neck, cmd, hold)
    else:
        for line in sys.stdin:
            if not line.strip():
                break
            send(neck, line.strip(), hold)
    neck.close()
