#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run the OLED demo and the WS2812 demo one after the other, from one program.

The chip runs one 8-instruction program at a time, so this cannot drive both at once:
it loads programs/i2c.asm and plays the OLED animations once, then loads
programs/ws2812.asm and plays the WS2812 animations once (optionally looping).

    python3 fpga/demo_combo.py --port /dev/ttyUSB1
    python3 fpga/demo_combo.py --port /dev/ttyUSB1 --loop --message "piolite!"

Wiring (both devices stay connected the whole time; they share PIN1):
    OLED:    SDA -> PIN0 (DIP pin 1), SCL -> PIN1 (DIP pin 2), 3.3 V, GND, bus pull-ups.
    WS2812:  DIN -> PIN1 (DIP pin 2), 5 V, common GND; level-shifter on DIN recommended.

Sharing is safe. Run OLED first and WS2812 last (the default order): during the OLED
phase the LEDs see I2C clocking on PIN1 and flicker (harmless); during the WS2812 phase
PIN0/SDA floats high so no I2C START occurs and the OLED just holds its last picture.

Baud: this and the current bitstream default to 2 Mbaud, which is fast enough to drive
WS2812 cleanly (see fpga/ws2812.py). An older 115200-baud bitstream makes the WS2812 half
tear; pass --baud 115200 for it. The OLED half works at any baud.
"""

import argparse
import asyncio
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, HERE)

import oled                                                     # noqa: E402
import ws2812                                                   # noqa: E402
from fpga_host import FpgaHost, SerialLink                      # noqa: E402
from piolite_asm import assemble_file                           # noqa: E402
from ssd1306 import Display                                     # noqa: E402

I2C_ASM = os.path.join(HERE, "..", "programs", "i2c.asm")
WS2812_ASM = os.path.join(HERE, "..", "programs", "ws2812.asm")


async def load_i2c(host, clock):
    await host.reset()
    await host.set_clock(8_000_000)
    await host.load(assemble_file(I2C_ASM))
    await host.set_clock(clock)
    await host.run(True)


async def load_ws2812(host):
    await host.reset()
    await host.set_clock(8_000_000)
    await host.load(assemble_file(WS2812_ASM))
    await host.set_clock(8_000_000)                   # WS2812 timing needs 8 MHz
    await host.run(True)


async def oled_freeze(display, top="See the", bottom="LED screen!"):
    """Draw a static two-line message and leave it on the glass (no more I2C traffic)."""
    display.clear()
    display.text(0, 0, top, scale=2)
    display.text(0, 18 if display.height <= 32 else 36, bottom, scale=1)
    await display.show()


async def oled_pass(display, message):
    """One run through the OLED scenes, then freeze on a call to action instead of ending
    on the bouncing balls. Freezing stops the I2C traffic so the shared pin goes quiet."""
    await oled.scene_title(display, 30)
    await oled.scene_life(display, 150)
    await oled.scene_marquee(display, message)
    await oled.scene_waves(display, 100)
    await oled.scene_balls(display, 120)
    await oled_freeze(display)


async def ws2812_pass(host, m):
    for _, scene, frames in ws2812.SCENES:
        await scene(host, m, frames)
    m.clear()                                         # leave the panel dark
    await ws2812.show(host, m)


async def main_async(args):
    host = FpgaHost(SerialLink(args.port, baud=args.baud))
    if not await host.ping():
        sys.exit("error: the FPGA did not answer the ping")
    ver = await host.version()
    if ver < 2:
        sys.exit("error: this needs the newer serial bridge. Rebuild the bitstream and load it again.")
    gated = ver >= 3

    async def gate(on):
        """Open (True) or close (False) the external matrix-enable gate, if the bitstream has it."""
        if gated:
            await host.set_aux(on)

    print("matrix gate: " + ("present -> panel stays dark during the OLED phase"
                             if gated else "not in this bitstream -> panel speckles during the OLED phase"))

    saved = oled.saved_settings()
    profile = args.profile or saved.get("profile", "ssd1306-128x32")
    addr = int(args.addr, 0) if args.addr else saved.get("addr", 0x3C)
    m = ws2812.Matrix(args.width, args.height, serpentine=not args.no_serpentine,
                      color_order=args.color_order, brightness=args.brightness)
    if args.baud < 1_000_000:
        print(ws2812.BANDWIDTH_NOTE)

    # start with the gate open and the panel dark
    await gate(True)
    await load_ws2812(host)
    m.clear()
    await ws2812.show(host, m)

    rounds = 0
    while True:
        rounds += 1
        print(f"\n== round {rounds}: OLED ==")
        await gate(False)                            # mute the panel while I2C drives the shared pin
        await load_i2c(host, args.i2c_clock)
        if not await host.i2c_write(addr, []):
            sys.exit(f"error: no I2C device at 0x{addr:02X}. "
                     f"Run first:  python3 fpga/oled.py --port {args.port} probe")
        display = Display(host, profile, addr)
        await display.init()
        await oled_pass(display, args.message)

        # Move to the matrix. Loading its program halts I2C, so the OLED keeps showing
        # "See the LED screen!". Blank the panel to clear the speckle the I2C clocking left
        # on the shared pin, hold a beat (OLED message up, panel dark), then animate.
        print(f"== round {rounds}: WS2812 ==")
        await load_ws2812(host)
        await gate(True)                             # open the gate so the panel can light again
        m.clear()
        await ws2812.show(host, m)                    # all-black frame -> panel dark
        await asyncio.sleep(1.5)
        await ws2812_pass(host, m)

        if not args.loop:
            break
    print("\ndone.")


def main():
    ap = argparse.ArgumentParser(description="Run the OLED demo then the WS2812 demo, from one program.")
    ap.add_argument("--port", required=True, help="serial port of the board, e.g. COM5 or /dev/ttyUSB1")
    ap.add_argument("--baud", type=int, default=2_000_000, help="PC<->FPGA serial baud; match the bitstream (old: 115200)")
    ap.add_argument("--loop", action="store_true", help="keep alternating until Ctrl-C")
    ap.add_argument("--message", default="Hello from an 8-word state machine!", help="OLED marquee text")
    # OLED options
    ap.add_argument("--i2c-clock", type=float, default=1_200_000, help="chip clock for I2C (100 kHz bus)")
    ap.add_argument("--profile", help="OLED type (default: what oled.py 'probe' saved)")
    ap.add_argument("--addr", help="OLED I2C address (default: saved, else 0x3C)")
    # WS2812 options
    ap.add_argument("--width", type=int, default=16)
    ap.add_argument("--height", type=int, default=16)
    ap.add_argument("--no-serpentine", action="store_true")
    ap.add_argument("--color-order", default="GRB")
    ap.add_argument("--brightness", type=int, default=40)
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
