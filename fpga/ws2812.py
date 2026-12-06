#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Drive a WS2812 ("NeoPixel") strip or matrix from piolite on the FPGA.

    python3 fpga/ws2812.py --port /dev/ttyUSB1 wipe 0x20 0x00 0x00      # whole panel dim green
    python3 fpga/ws2812.py --port /dev/ttyUSB1 test                     # corner + first-pixel check
    python3 fpga/ws2812.py --port /dev/ttyUSB1 fun                      # animations; Ctrl-C to stop

Wiring: DIN to PIN1 (DIP pin 2), 5 V and ground; share ground with the board.
The chip runs programs/ws2812.asm at 8 MHz (the timing the LEDs expect).

HOST-LINK BANDWIDTH. WS2812 wants one byte every 10 us (800 kHz). At 2 Mbaud the link
delivers one byte every 5 us, comfortably ahead of the chip, so frames stream without
the FIFO underrunning. The current bitstream (fpga/cmod_a7_top.v, CLKS_PER_BIT=12) and
this tool both default to 2 Mbaud. An older 115200-baud bitstream is ~8.7x too slow: the
4-byte FIFO underruns mid-frame, the program holds DIN low, and the LEDs reset between
bytes -> garbled output. If you must use such a bitstream, pass --baud 115200 and expect
tearing. The baud lives entirely in the FPGA harness; it does not touch the ASIC RTL.

POWER: a 16x16 panel is 256 LEDs and can draw ~15 A at full-white. This defaults to
low brightness, but size your 5 V supply accordingly and feed it straight to the
panel, not through the Cmod.
"""

import argparse
import asyncio
import math
import os
import random
import signal
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

from fpga_host import FpgaHost, SerialLink                      # noqa: E402
from piolite_asm import assemble_file                           # noqa: E402

WS2812_ASM = os.path.join(HERE, "..", "programs", "ws2812.asm")
BANDWIDTH_NOTE = (
    "note: at this baud the link is slower than the 800 kHz the LEDs need, so frames\n"
    "      will tear on real hardware. See the header of this file to raise the bridge\n"
    "      baud, then pass e.g. --baud 2000000.")


def hsv(h, s=1.0, v=1.0):
    """h, s, v in [0, 1]; returns an (r, g, b) tuple of 0..255."""
    h = h % 1.0
    i = int(h * 6)
    f = h * 6 - i
    p, q, t = v * (1 - s), v * (1 - f * s), v * (1 - (1 - f) * s)
    r, g, b = [(v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q)][i % 6]
    return int(r * 255), int(g * 255), int(b * 255)


class Matrix:
    """A logical width x height pixel grid that packs into a WS2812 byte stream.

    serpentine: rows alternate direction (the usual zig-zag panel). color_order is the
    byte order the LEDs want (WS2812B is GRB). brightness scales every channel (0..255);
    keep it low on a big panel so the supply can cope."""

    def __init__(self, width=16, height=16, serpentine=True, color_order="GRB", brightness=40):
        self.width, self.height = width, height
        self.serpentine = serpentine
        self.color_order = color_order.upper()
        self.brightness = max(0, min(255, brightness))
        self.buf = [(0, 0, 0)] * (width * height)      # logical (r, g, b) per pixel
        self.frames_sent = 0

    def clear(self):
        self.buf = [(0, 0, 0)] * (self.width * self.height)

    def set(self, x, y, r, g, b):
        if 0 <= x < self.width and 0 <= y < self.height:
            self.buf[y * self.width + x] = (int(r) & 0xFF, int(g) & 0xFF, int(b) & 0xFF)

    def fill(self, r, g, b):
        self.buf = [(int(r) & 0xFF, int(g) & 0xFF, int(b) & 0xFF)] * (self.width * self.height)

    def _chain(self):
        """Logical buffer indices in the order the LEDs are wired (data-in at top-left)."""
        for y in range(self.height):
            xs = range(self.width)
            if self.serpentine and y % 2:
                xs = reversed(range(self.width))
            for x in xs:
                yield y * self.width + x

    def frame_bytes(self):
        out = bytearray()
        s = self.brightness
        for idx in self._chain():
            r, g, b = self.buf[idx]
            channel = {"R": r * s // 255, "G": g * s // 255, "B": b * s // 255}
            out += bytes(channel[c] for c in self.color_order)
        return out


async def show(host, m):
    """Send one frame. The program holds DIN low once the FIFO drains, so the short
    gap before the next frame is the >50 us reset the LEDs latch on."""
    await host.bulk_tx(m.frame_bytes())
    await asyncio.sleep(0.0008)
    m.frames_sent += 1


# ------------------------------------------------------------------- animations
stop_requested = False


class Stop(Exception):
    pass


async def frame(host, m):
    await show(host, m)
    if stop_requested:
        raise Stop


async def scene_rainbow(host, m, frames):
    span = m.width + m.height
    for k in range(frames):
        for y in range(m.height):
            for x in range(m.width):
                m.set(x, y, *hsv((x + y) / span + k / 60.0))
        await frame(host, m)


async def scene_plasma(host, m, frames):
    for k in range(frames):
        t = k * 0.15
        for y in range(m.height):
            for x in range(m.width):
                v = math.sin(x / 3.0 + t) + math.sin(y / 3.0 - t) + math.sin((x + y) / 4.0 + t)
                m.set(x, y, *hsv(v / 6.0 + 0.5, 1.0, 1.0))
        await frame(host, m)


async def scene_comet(host, m, frames):
    field = [[0.0] * m.width for _ in range(m.height)]
    x, y, dx, dy, hue = 0.0, 0.0, 0.9, 0.6, 0.0
    for _ in range(frames):
        for row in field:
            for i in range(len(row)):
                row[i] *= 0.72                       # fade the trail
        x, y = x + dx, y + dy
        if not 0 <= x <= m.width - 1:
            dx = -dx
            x += 2 * dx
        if not 0 <= y <= m.height - 1:
            dy = -dy
            y += 2 * dy
        field[int(y)][int(x)] = 1.0
        hue = (hue + 0.012) % 1.0
        hr, hg, hb = hsv(hue)
        m.clear()
        for yy in range(m.height):
            for xx in range(m.width):
                f = field[yy][xx]
                if f > 0.02:
                    m.set(xx, yy, hr * f, hg * f, hb * f)
        await frame(host, m)


async def scene_sparkle(host, m, frames):
    field = [[(0, 0, 0, 0.0) for _ in range(m.width)] for _ in range(m.height)]
    for _ in range(frames):
        for _ in range(3):                            # a few new sparks each frame
            sr, sg, sb = hsv(random.random())
            field[random.randrange(m.height)][random.randrange(m.width)] = (sr, sg, sb, 1.0)
        m.clear()
        for yy in range(m.height):
            for xx in range(m.width):
                r, g, b, f = field[yy][xx]
                f *= 0.80
                field[yy][xx] = (r, g, b, f)
                if f > 0.02:
                    m.set(xx, yy, r * f, g * f, b * f)
        await frame(host, m)


SCENES = [("rainbow", scene_rainbow, 120), ("plasma", scene_plasma, 120),
          ("comet", scene_comet, 160), ("sparkle", scene_sparkle, 160)]


# ------------------------------------------------------------------- board
async def connect(args):
    """Open the board, load the WS2812 program and start it at 8 MHz."""
    host = FpgaHost(SerialLink(args.port, baud=args.baud))
    if not await host.ping():
        sys.exit("error: the FPGA did not answer the ping")
    ver = await host.version()
    if ver < 2:
        sys.exit("error: this needs the newer serial bridge (bulk send). Rebuild the "
                 "bitstream and load it again.")
    await host.reset()
    if ver >= 3:
        await host.set_aux(True)                       # open the external matrix gate, if present
    await host.set_clock(8_000_000)
    await host.load(assemble_file(WS2812_ASM))
    actual = await host.set_clock(8_000_000)          # WS2812 timing needs 8 MHz
    await host.run(True)
    if args.baud < 1_000_000:
        print(BANDWIDTH_NOTE)
    print(f"chip clock: {actual:,.1f} Hz   link: {args.baud:,} baud   "
          f"panel: {args.width}x{args.height} ({args.width * args.height} LEDs)")
    return host


async def cmd_wipe(args):
    host = await connect(args)
    m = matrix_from(args)
    r, g, b = (int(v, 0) for v in (args.color + ["0", "0", "0"])[:3])
    m.fill(r, g, b)
    await show(host, m)
    print(f"filled with r={r} g={g} b={b} (before brightness {m.brightness}/255)")


async def cmd_test(args):
    host = await connect(args)
    m = matrix_from(args)
    m.set(0, 0, 255, 255, 255)                        # first pixel white: marks data-in corner
    m.set(m.width - 1, 0, 255, 0, 0)
    m.set(0, m.height - 1, 0, 255, 0)
    m.set(m.width - 1, m.height - 1, 0, 0, 255)
    await show(host, m)
    print("first pixel (data-in corner) white; other corners R / G / B.\n"
          "if the colours land on the wrong corners, try --no-serpentine or rotate the panel;\n"
          "if the colours themselves are wrong, try --color-order RGB or BRG.")


async def cmd_fun(args):
    host = await connect(args)
    m = matrix_from(args)

    def on_ctrl_c(*_):
        global stop_requested
        stop_requested = True
        signal.signal(signal.SIGINT, signal.default_int_handler)

    signal.signal(signal.SIGINT, on_ctrl_c)
    print("Ctrl-C to stop.")
    try:
        while True:
            for name, scene, frames in SCENES:
                start, before = time.time(), m.frames_sent
                await scene(host, m, frames)
                dt = time.time() - start
                print(f"{name:8} {(m.frames_sent - before) / dt:5.1f} frames per second")
    except Stop:
        m.clear()
        await show(host, m)
        print("stopped; panel cleared")


def matrix_from(args):
    return Matrix(args.width, args.height, serpentine=not args.no_serpentine,
                  color_order=args.color_order, brightness=args.brightness)


def main():
    ap = argparse.ArgumentParser(description="Drive WS2812 LEDs from piolite on the FPGA.")
    ap.add_argument("--port", required=True, help="serial port of the board, e.g. COM5 or /dev/ttyUSB1")
    ap.add_argument("--baud", type=int, default=2_000_000,
                    help="PC<->FPGA serial baud; must match the bitstream (default 2000000)")
    ap.add_argument("--width", type=int, default=16)
    ap.add_argument("--height", type=int, default=16)
    ap.add_argument("--no-serpentine", action="store_true", help="panel is wired row by row, not zig-zag")
    ap.add_argument("--color-order", default="GRB", help="byte order the LEDs want (default GRB)")
    ap.add_argument("--brightness", type=int, default=40, help="0..255 scale on every channel (default 40)")
    sub = ap.add_subparsers(dest="command", required=True)
    w = sub.add_parser("wipe", help="fill the whole panel with one colour")
    w.add_argument("color", nargs="*", default=["0x20", "0", "0"], metavar="BYTE", help="r g b (default dim green)")
    sub.add_parser("test", help="light the corners to check wiring and colour order")
    sub.add_parser("fun", help="animations")
    args = ap.parse_args()
    asyncio.run({"wipe": cmd_wipe, "test": cmd_test, "fun": cmd_fun}[args.command](args))


if __name__ == "__main__":
    main()
