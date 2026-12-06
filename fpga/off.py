#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Turn the OLED off and blank the WS2812 panel.

demo_combo.py leaves both showing their last picture when you stop it. This loads the
I2C program long enough to send the SSD1306 display-off command, then loads the WS2812
program and latches an all-black frame. The panel only goes dark after that black frame;
holding the data line low does not clear pixels that are already lit.

    python3 fpga/off.py --port /dev/ttyUSB1

Wiring is the same as demo_combo.py. The port must be free (stop the demo first).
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

DISPLAY_OFF = 0xAE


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
    await host.set_clock(8_000_000)
    await host.run(True)


async def main_async(args):
    host = FpgaHost(SerialLink(args.port, baud=args.baud))
    if not await host.ping():
        sys.exit("error: the FPGA did not answer the ping")
    ver = await host.version()
    if ver < 2:
        sys.exit("error: this needs the newer serial bridge. Rebuild the bitstream and load it again.")
    gated = ver >= 3

    saved = oled.saved_settings()
    profile = args.profile or saved.get("profile", "ssd1306-128x32")
    addr = int(args.addr, 0) if args.addr else saved.get("addr", 0x3C)

    # Mute the panel while I2C clocks the pin it shares with the LED data line.
    if gated:
        await host.set_aux(False)

    await load_i2c(host, args.i2c_clock)
    if not await host.i2c_write(addr, []):
        print(f"warning: no I2C device at 0x{addr:02X}; OLED left as it was")
    else:
        display = Display(host, profile, addr)
        await display.command(DISPLAY_OFF)
        print(f"OLED off (0x{addr:02X})")

    # A black frame is what actually clears the LEDs. The gate has to be open for
    # that frame to reach the panel; close it again so the shared pin stays quiet.
    m = ws2812.Matrix(args.width, args.height, serpentine=not args.no_serpentine,
                      color_order=args.color_order, brightness=args.brightness)
    await load_ws2812(host)
    if gated:
        await host.set_aux(True)
    m.clear()
    await ws2812.show(host, m)
    if gated:
        await host.set_aux(False)
    print("LED panel off")


def main():
    ap = argparse.ArgumentParser(description="Turn the OLED off and blank the WS2812 panel.")
    ap.add_argument("--port", required=True, help="serial port of the board, e.g. COM5 or /dev/ttyUSB1")
    ap.add_argument("--baud", type=int, default=2_000_000, help="PC<->FPGA serial baud; match the bitstream (old: 115200)")
    ap.add_argument("--i2c-clock", type=float, default=1_200_000, help="chip clock for I2C (100 kHz bus)")
    ap.add_argument("--profile", help="OLED type (default: what oled.py 'probe' saved)")
    ap.add_argument("--addr", help="OLED I2C address (default: saved, else 0x3C)")
    ap.add_argument("--width", type=int, default=16)
    ap.add_argument("--height", type=int, default=16)
    ap.add_argument("--no-serpentine", action="store_true")
    ap.add_argument("--color-order", default="GRB")
    ap.add_argument("--brightness", type=int, default=40)
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
