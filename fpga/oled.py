#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Drive a small I2C OLED display from piolite on the FPGA.

    python3 fpga/oled.py --port /dev/ttyUSB1 probe             # find out how to drive your display
    python3 fpga/oled.py --port /dev/ttyUSB1 card              # border, corner marks and the size
    python3 fpga/oled.py --port /dev/ttyUSB1 text "Hello" "from piolite"
    python3 fpga/oled.py --port /dev/ttyUSB1 fun               # animations; Ctrl-C to stop
    python3 fpga/oled.py --port /dev/ttyUSB1 fun --message "your words here"

Wiring: SDA to PIN0 (DIP pin 1), SCL to PIN1 (DIP pin 2), 3.3 V and ground.
The chip runs programs/i2c.asm; everything about the display itself is done here, on the PC.
"probe" stores what it learned in .piolite_display.json in your home folder and the other
commands use it.
"""

import argparse
import asyncio
import json
import math
import os
import signal
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

from fpga_host import FpgaHost, SerialLink                    # noqa: E402
from piolite_asm import assemble_file                         # noqa: E402
from ssd1306 import PROFILES, Display, guess_from_status      # noqa: E402

SETTINGS = os.path.join(os.path.expanduser("~"), ".piolite_display.json")
USUAL_ADDRESSES = (0x3C, 0x3D)


async def connect(args):
    """Open the board, load the I2C program and start it."""
    host = FpgaHost(SerialLink(args.port, baud=args.baud))
    if not await host.ping():
        sys.exit("error: the FPGA did not answer the ping")
    ver = await host.version()
    if ver < 2:
        sys.exit("error: this needs the newer serial bridge. Rebuild the bitstream "
                 "(vivado -mode batch -source fpga/build.tcl) and load it again.")
    await host.reset()
    if ver >= 3:
        await host.set_aux(False)                      # mute an external WS2812 gate, if present
    await host.set_clock(8_000_000)
    await host.load(assemble_file(os.path.join(HERE, "..", "programs", "i2c.asm")))
    await host.set_clock(args.clock)
    await host.run(True)
    return host


def saved_settings():
    try:
        with open(SETTINGS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


async def open_display(args):
    host = await connect(args)
    saved = saved_settings()
    profile = args.profile or saved.get("profile", "ssd1306-128x32")
    addr = int(args.addr, 0) if args.addr else saved.get("addr", 0x3C)
    if not await host.i2c_write(addr, []):
        sys.exit(f"error: nothing answers at I2C address 0x{addr:02X}. Try the 'probe' command.")
    display = Display(host, profile, addr)
    await display.init()
    return display


# ----------------------------------------------------------------------------- probe
async def identify(host):
    """What can be learned without a person looking: the address, and a first guess at the
    controller from its status byte. Returns (addr, status, description, profile) or None."""
    for addr in USUAL_ADDRESSES:
        if not await host.i2c_write(addr, []):
            continue
        status = None
        if await host.i2c_write(addr, [0x00], stop=False):
            data = await host.i2c_read(addr, 1)
            if data:
                status = data[0]
        if status is None:
            return addr, None, "a device that does not give a status byte", None
        return (addr, status) + guess_from_status(status)
    return None


def candidates(first):
    """Every known profile, the guessed one first."""
    return ([first] if first else []) + [p for p in PROFILES if p != first]


async def probe(args):
    host = await connect(args)
    print("Looking for a display at the two usual addresses, 0x3C and 0x3D...")
    found = await identify(host)
    if not found:
        sys.exit("Nothing answered. Check SDA (DIP pin 1), SCL (DIP pin 2), power and ground, "
                 "then try again.")
    addr, status, description, first = found
    print(f"A device answers at 0x{addr:02X}.")
    if status is not None:
        print(f"Its status byte is 0x{status:02X}, which suggests: {description}.")
    print("\nThe size of the panel cannot be read out, so I will draw a test card with each")
    print("known set-up and ask you which one looks right.")
    for profile in candidates(first):
        display = Display(host, profile, addr)
        await display.init()
        display.test_card()
        await display.show()
        print(f"\nTrying {profile}.")
        print("A correct picture has a thin border on all four edges, a small square in each")
        print(f"corner, and \"{display.width}x{display.height}\" in the middle, not stretched, doubled or cut off.")
        if input("Does it look right? [y/n] ").strip().lower().startswith("y"):
            with open(SETTINGS, "w") as f:
                json.dump({"profile": profile, "addr": addr}, f)
            print(f"\nSaved to {SETTINGS}. Now try:  python3 fpga/oled.py --port {args.port} fun")
            return
    print("\nNone of the known set-ups matched. Known: " + ", ".join(PROFILES) + ".")
    print("Adding one means adding an entry to PROFILES in tools/ssd1306.py.")


# ----------------------------------------------------------------------------- simple pictures
async def card(args):
    display = await open_display(args)
    display.test_card()
    await display.show()


async def text(args):
    display = await open_display(args)
    display.clear()
    scale = 2 if args.big else 1
    for row, line in enumerate(args.lines):
        display.text(0, row * 8 * scale, line, scale)
    await display.show()


# ----------------------------------------------------------------------------- animations
class Stop(Exception):
    pass


stop_requested = False


async def frame(display):
    """Send the picture; leave the animation if Ctrl-C was pressed."""
    await display.show()
    if stop_requested:
        raise Stop


def to_rows(display):
    """The picture as one integer per row; bit x of row y is pixel (x, y)."""
    return [sum(1 << x for x in range(display.width) if display.get(x, y))
            for y in range(display.height)]


def from_rows(display, rows):
    display.clear()
    for y, row in enumerate(rows):
        x = 0
        while row:
            if row & 1:
                display.pixel(x, y)
            row >>= 1
            x += 1


def life_step(rows, width):
    """One generation of Conway's Game of Life on a wrap-around grid, a whole row at a time."""
    mask = (1 << width) - 1

    def left(r):
        return ((r << 1) | (r >> (width - 1))) & mask

    def right(r):
        return (r >> 1) | ((r & 1) << (width - 1))

    def majority(a, b, c):
        return (a & b) | (a & c) | (b & c)

    out = []
    n = len(rows)
    for y, cur in enumerate(rows):
        up, down = rows[y - 1], rows[(y + 1) % n]
        # how many of the three cells above are alive, as a 2-bit number per column; same below
        a0, a1 = left(up) ^ up ^ right(up), majority(left(up), up, right(up))
        b0, b1 = left(down) ^ down ^ right(down), majority(left(down), down, right(down))
        c0, c1 = left(cur) ^ right(cur), left(cur) & right(cur)     # the two beside it
        # add the three counts: `ones` and `twos` are the low bits of the total
        ones = a0 ^ b0 ^ c0
        carry = majority(a0, b0, c0)
        twos = a1 ^ b1 ^ c1 ^ carry
        four_or_more = majority(a1, b1, c1) | (carry & (a1 | b1 | c1))
        # alive next if exactly 3 neighbours, or exactly 2 and already alive
        out.append(twos & ~four_or_more & (ones | cur) & mask)
    return out


async def scene_title(display, frames):
    w, h = display.width, display.height
    top = (h - 28) // 2
    subtitle = "I2C in 7 words"
    for k in range(frames):
        display.clear()
        display.text((w - 7 * 16) // 2, top, "piolite", scale=2)
        display.text((w - 8 * len(subtitle)) // 2, top + 20, subtitle[:max(0, k - 4)])
        await frame(display)


async def scene_life(display, frames):
    rows = to_rows(display)                         # start from whatever is on the screen
    for _ in range(frames):
        rows = life_step(rows, display.width)
        from_rows(display, rows)
        await frame(display)


async def scene_marquee(display, message):
    w, h = display.width, display.height
    y = (h - 16) // 2
    for offset in range(0, w + 16 * len(message), 6):
        display.clear()
        first = max(0, (offset - w) // 16)          # skip letters that have left the screen
        display.text(w - offset + 16 * first, y, message[first:first + w // 16 + 2], scale=2)
        display.hline(0, 0, w)
        display.hline(0, h - 1, w)
        await frame(display)


async def scene_waves(display, frames):
    w, h = display.width, display.height
    for k in range(frames):
        display.clear()
        previous = None
        for x in range(w):
            y1 = int(h / 2 + (h / 2 - 2) * math.sin((x + 3 * k) * 2 * math.pi / 64))
            y2 = int(h / 2 + (h / 4) * math.sin((x - 5 * k) * 2 * math.pi / 23))
            if previous is not None:                # join the dots so steep parts stay solid
                display.line(x - 1, previous[0], x, y1)
                display.line(x - 1, previous[1], x, y2)
            previous = (y1, y2)
        await frame(display)


async def scene_balls(display, frames):
    w, h = display.width, display.height
    balls = [[10.0, 5.0, 2.3, 1.1], [60.0, 20.0, -1.7, 1.6], [100.0, 12.0, 1.2, -1.9]]
    for _ in range(frames):
        display.clear()
        display.rect(0, 0, w, h)
        for b in balls:
            b[0] += b[2]
            b[1] += b[3]
            if not 3 <= b[0] <= w - 4:
                b[2] = -b[2]
                b[0] += 2 * b[2]
            if not 3 <= b[1] <= h - 4:
                b[3] = -b[3]
                b[1] += 2 * b[3]
            display.fill_rect(int(b[0]) - 2, int(b[1]) - 2, 5, 5)
        await frame(display)


async def fun(args):
    display = await open_display(args)

    def on_ctrl_c(*_):
        global stop_requested
        stop_requested = True                       # finish the frame in progress, then stop
        signal.signal(signal.SIGINT, signal.default_int_handler)   # a second Ctrl-C stops at once

    signal.signal(signal.SIGINT, on_ctrl_c)
    print("Ctrl-C to stop.")

    async def timed(name, scene, *scene_args):
        start, before = time.time(), display.frames_sent
        await scene(display, *scene_args)
        print(f"{name:8} {(display.frames_sent - before) / (time.time() - start):5.1f} frames per second")

    try:
        while True:
            await timed("title", scene_title, 30)
            await timed("life", scene_life, 150)    # the title falls apart into Game of Life
            await timed("marquee", scene_marquee, args.message)
            await timed("waves", scene_waves, 100)
            await timed("balls", scene_balls, 120)
    except Stop:
        display.clear()
        await display.show()
        print("stopped; display cleared")


def main():
    ap = argparse.ArgumentParser(description="Drive an I2C OLED display from piolite on the FPGA.")
    ap.add_argument("--port", required=True, help="serial port of the board, e.g. COM5 or /dev/ttyUSB1")
    ap.add_argument("--baud", type=int, default=2_000_000,
                    help="PC<->FPGA serial baud; must match the bitstream (older ones: --baud 115200)")
    ap.add_argument("--clock", type=float, default=1_200_000,
                    help="chip clock in Hz; the I2C bus runs at a twelfth of it (default: 100 kHz bus)")
    ap.add_argument("--profile", choices=sorted(PROFILES), help="display type (default: what 'probe' saved)")
    ap.add_argument("--addr", help="I2C address (default: what 'probe' saved, else 0x3C)")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("probe", help="find the display and work out how to drive it")
    sub.add_parser("card", help="draw the test card")
    t = sub.add_parser("text", help="show lines of text")
    t.add_argument("lines", nargs="+")
    t.add_argument("--big", action="store_true", help="double-size letters")
    f = sub.add_parser("fun", help="animations")
    f.add_argument("--message", default="Hello from an 8-word state machine!",
                   help="text for the scrolling scene")
    args = ap.parse_args()
    asyncio.run({"probe": probe, "card": card, "text": text, "fun": fun}[args.command](args))


if __name__ == "__main__":
    main()
