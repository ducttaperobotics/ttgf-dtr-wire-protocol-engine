#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Drive piolite on an FPGA from a PC, through the serial bridge (fpga/piolite_bridge.v).

Needs pyserial:  pip install pyserial

Examples (from the repository root; replace the port with yours):

    python3 fpga/fpga_host.py --port /dev/ttyUSB1 programs/blink.asm --clock 16 --watch 5
    python3 fpga/fpga_host.py --port COM5 programs/uart_tx.asm --clock 921600 --text Hello
    python3 fpga/fpga_host.py --port COM5 programs/ws2812.asm --clock 8000000 --tx 0x20 0x00 0x00
    python3 fpga/fpga_host.py --port COM5 programs/uart_rx.asm --clock 76800 --watch 20
    python3 fpga/fpga_host.py --port COM5 programs/i2c.asm --clock 1200000 --i2c-scan
    python3 fpga/fpga_host.py --port COM5 programs/i2c.asm --clock 1200000 --i2c-write 0x50 0x00 --i2c-read 0x50 4

The program is loaded with the chip clock at 8 MHz, then the clock is switched to --clock
and the program is started.

The serial link defaults to 2 Mbaud, matching the bitstream built from fpga/cmod_a7_top.v
(CLKS_PER_BIT=12). An older 115200-baud bitstream needs --baud 115200.

For an I2C OLED display see fpga/oled.py, which uses this file as a library.
"""

import argparse
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

from piolite_asm import MAX_WORDS, AsmError, assemble_file          # noqa: E402

BASE_HZ = 24_000_000          # bridge clock on the Cmod A7
OK, FULL, PONG = 0x4B, 0x46, 0x5A
CMD_ACK, CMD_CLR, CMD_FLUSH = 1, 2, 4
ST_OVR, ST_RXV, ST_EMPTY, ST_STALL = 0x80, 0x40, 0x20, 0x10


class BridgeError(Exception):
    pass


class FpgaHost:
    """The same operations as tools/piolite_host.PinHost, sent as bridge commands.

    `link` needs one method:  async xfer(data: bytes, reply_length: int) -> bytes
    """

    def __init__(self, link, base_hz=BASE_HZ):
        self.link = link
        self.base_hz = base_hz
        self.mode = 0
        self.running = 0
        self._batch = None
        self.buffer_overflowed = False

    # ---- sending commands ---------------------------------------------------------
    # Normally each command is sent and its reply awaited: one USB round trip each, which
    # costs milliseconds. Between begin() and flush(), commands are only collected; flush()
    # sends them all at once and then checks all the replies. Only commands whose reply is
    # a plain OK can be collected this way.
    def begin(self):
        self._batch = []

    async def flush(self):
        batch, self._batch = self._batch, None
        if not batch:
            return
        replies = await self.link.xfer(b"".join(c for c, _ in batch), len(batch))
        for (command, problem), reply in zip(batch, replies):
            if reply != OK:
                raise BridgeError(problem or f"command {command[0]:02X} answered {reply:02X}")

    async def _ok(self, data, problem=None):
        if self._batch is not None:
            self._batch.append((bytes(data), problem))
            return
        reply = (await self.link.xfer(bytes(data), 1))[0]
        if reply != OK:
            raise BridgeError(problem or f"command {data[0]:02X} answered {reply:02X}, expected {OK:02X}")

    def _now(self):
        assert self._batch is None, "this operation needs a reply; call flush() first"

    async def ping(self):
        self._now()
        return (await self.link.xfer(b"\x00", 1))[0] == PONG

    async def version(self):
        """2 for a bridge with the bulk commands, 1 for the original."""
        self._now()
        reply = (await self.link.xfer(b"\x0A", 1))[0]
        return 1 if reply == 0x3F else reply

    async def reset(self):
        self.mode, self.running = 0, 0
        await self._ok([0x06])

    async def set_aux(self, on):
        """Drive the harness aux pin, the enable for an external WS2812 AND-gate: True = pass
        the data through, False = hold the gated line low (panel dark). Needs bridge version
        >= 3; older bridges reject command 0C."""
        await self._ok([0x0C, 1 if on else 0])

    async def set_clock(self, hz):
        """Set the chip clock; returns the frequency actually used."""
        div = max(1, min((1 << 24) - 1, round(self.base_hz / hz)))
        await self._ok([0x05, div & 0xFF, (div >> 8) & 0xFF, (div >> 16) & 0xFF])
        return self.base_hz / div

    async def _ctrl(self, mode=None, run=None):
        """Set MODE and RUN. Every command is a round trip over USB, so nothing is sent
        when the lines already have the wanted levels."""
        mode = self.mode if mode is None else mode
        run = self.running if run is None else int(run)
        if (mode, run) != (self.mode, self.running):
            self.mode, self.running = mode, run
            await self._ok([0x01, mode | (run << 2)])

    async def run(self, on=True):
        await self._ctrl(run=on)

    async def strobe(self, mode, byte):
        await self._ctrl(mode=mode)
        await self._ok([0x02, byte & 0xFF])

    async def exec(self, op):
        """Run one instruction now (no delay, no side-set)."""
        await self.strobe(3, op & 0x7F)

    async def cmd(self, bits):
        await self.strobe(3, 0x80 | bits)

    async def read(self):
        """(uo_out, tx_taken, rx_valid, pin0, pin1)"""
        self._now()
        uo, flags = await self.link.xfer(b"\x04", 2)
        self.buffer_overflowed = bool(flags & 0x10)     # the bridge had to drop serial bytes
        return uo, flags & 1, (flags >> 1) & 1, (flags >> 2) & 1, (flags >> 3) & 1

    async def status(self):
        await self._ctrl(mode=3)
        return (await self.read())[0]

    async def load(self, prog):
        """Halt, write all program slots, run the program's init instructions and config."""
        await self.run(False)
        await self.exec(0x00)                       # jmp 0
        for w in prog.padded(MAX_WORDS):
            await self.strobe(1, w & 0xFF)
            await self.strobe(2, w >> 8)
        await self.exec(0x00)
        for op in prog.init:
            await self.exec(op)
        await self.exec(0x50 | prog.cfg)

    async def tx(self, byte):
        """Queue one byte. Returns False if the FIFO stayed full."""
        self._now()
        await self._ctrl(mode=0)
        reply = (await self.link.xfer(bytes([0x03, byte & 0xFF]), 1))[0]
        if reply not in (OK, FULL):
            raise BridgeError(f"TX answered {reply:02X}")
        return reply == OK

    async def rx(self):
        """The received byte if one is waiting (and release it), else None."""
        await self._ctrl(mode=0)                    # uo_out shows the received byte in MODE 0
        uo, _, rx_valid, _, _ = await self.read()
        if not rx_valid:
            return None
        await self.cmd(CMD_ACK)
        return uo

    async def rx_wait(self, tries=100):
        for _ in range(tries):
            v = await self.rx()
            if v is not None:
                return v
        raise BridgeError("the program did not push a byte")

    async def wait(self, clocks):
        while clocks > 0:
            n = min(clocks, 255)
            await self._ok([0x07, n])
            clocks -= n

    # ---- fast paths (bridge version 2) ------------------------------------------------
    async def bulk_tx(self, data, i2c_pairs=False):
        """Send many TX bytes with one command. With i2c_pairs the bridge follows each
        byte with 0xFF, which is what programs/i2c.asm wants when only writing.
        Whatever the program pushes back is not collected."""
        data = bytes(data)
        for k in range(0, len(data), 60000):
            part = data[k:k + 60000]
            self.mode = 0                                  # the bridge sets MODE 0 itself
            await self._ok(bytes([0x09 if i2c_pairs else 0x08, len(part) & 0xFF, len(part) >> 8]) + part,
                           "the program stopped taking bytes")

    async def wait_status(self, mask, value):
        """Wait inside the bridge until (status & mask) == value."""
        self.mode = 3                                      # the bridge sets MODE 3 itself
        await self._ok([0x0B, mask, value], "timed out waiting for the program")

    async def i2c_write_fast(self, addr, data):
        """Write to an I2C device in one USB round trip. Nothing is read back, so a missing
        device goes unnoticed: check with i2c_write() or i2c_scan() once beforehand."""
        own = self._batch is None
        if own:
            self.begin()
        parked = ST_EMPTY | ST_STALL                       # waiting on "pull" at address 0
        await self.wait_status(parked | 0x0F, parked)
        for op in (0x65, 0x6A, 0x64, 0x68):                # START
            await self.exec(op)
        await self.bulk_tx([(addr << 1) & 0xFE] + list(data), i2c_pairs=True)
        await self.wait_status(parked | 0x0F, parked)
        for op in (0x64, 0x6A, 0x65):                      # STOP
            await self.exec(op)
        await self.cmd(CMD_ACK | CMD_CLR)                  # drop the uncollected echo bytes
        if own:
            await self.flush()

    # ---- I2C, for programs/i2c.asm (SDA = PIN0, SCL = PIN1) --------------------------
    async def _parked(self, tries=100):
        """Wait until the program sits on its first instruction waiting for a byte."""
        for _ in range(tries):
            st = await self.status()
            if st & ST_STALL and (st & 0x0F) == 0:
                return
        raise BridgeError("the I2C program is not waiting for a byte (is i2c.asm loaded and running?)")

    async def i2c_start(self):
        """START, or a repeated START when a transfer is already under way."""
        await self._parked()
        for op in (0x65, 0x6A, 0x64, 0x68):         # SDA high, SCL high, SDA low, SCL low
            await self.exec(op)

    async def i2c_stop(self):
        await self._parked()
        for op in (0x64, 0x6A, 0x65):               # SDA low, SCL high, SDA high
            await self.exec(op)

    async def i2c_byte(self, data, ack=False):
        """Clock one byte. Send 0xFF to read. `ack` pulls SDA low in the ACK slot, which is
        what a master does after every byte it reads except the last.
        Returns (byte seen on the bus, True if the ACK slot was low)."""
        if not await self.tx(data):
            raise BridgeError("TX FIFO full")
        seen = await self.rx_wait()
        if not await self.tx(0x00 if ack else 0xFF):
            raise BridgeError("TX FIFO full")
        ack_level = await self.rx_wait() & 1
        return seen, ack_level == 0

    async def i2c_write(self, addr, data, stop=True):
        """Returns True if the device acknowledged its address and every byte."""
        await self.i2c_start()
        ok = (await self.i2c_byte((addr << 1) & 0xFE))[1]
        for b in data:
            if not ok:
                break
            ok = (await self.i2c_byte(b))[1]
        if stop or not ok:
            await self.i2c_stop()
        return ok

    async def i2c_read(self, addr, count):
        """Returns the bytes read, or None if nothing acknowledged the address."""
        await self.i2c_start()
        if not (await self.i2c_byte(((addr << 1) & 0xFE) | 1))[1]:
            await self.i2c_stop()
            return None
        data = [(await self.i2c_byte(0xFF, ack=(k < count - 1)))[0] for k in range(count)]
        await self.i2c_stop()
        return bytes(data)

    async def i2c_scan(self, first=0x08, last=0x77):
        """Addresses that acknowledge."""
        found = []
        for addr in range(first, last + 1):
            await self.i2c_start()
            if (await self.i2c_byte(addr << 1))[1]:
                found.append(addr)
            await self.i2c_stop()
        return found


class SerialLink:
    def __init__(self, port, baud=2_000_000, timeout=10.0):
        try:
            import serial                # pyserial
        except ImportError:
            sys.exit("error: pyserial is not installed. Run:  pip install pyserial")
        self.ser = serial.Serial(port, baud, timeout=timeout)
        self.ser.reset_input_buffer()

    async def xfer(self, data, reply_length):
        self.ser.write(data)
        reply = self.ser.read(reply_length)
        if len(reply) != reply_length:
            raise BridgeError("no answer from the FPGA (wrong port, or bitstream not loaded?)")
        return reply


async def main_async(args):
    try:
        prog = assemble_file(args.program)
    except (AsmError, OSError) as err:
        sys.exit(f"error: {err}")
    tx = [int(b, 0) & 0xFF for b in args.tx] + list(args.text.encode())

    host = FpgaHost(SerialLink(args.port, baud=args.baud))
    if not await host.ping():
        sys.exit("error: the FPGA did not answer the ping")
    await host.reset()
    await host.set_clock(8_000_000)                 # load quickly
    await host.load(prog)
    actual = await host.set_clock(args.clock)
    print(prog.listing())
    print(f"\nchip clock: {actual:,.1f} Hz")
    await host.run(True)

    if args.i2c_scan is not None or args.i2c_write or args.i2c_read:
        await i2c_commands(host, args)
        return

    for b in tx:
        while not await host.tx(b):
            pass                                     # FIFO full: try again
    if tx:
        print("host sent:      " + " ".join(f"{b:02X}" for b in tx))

    end = time.time() + args.watch
    last_pins = None
    while time.time() < end:
        uo, _, rx_valid, pin0, pin1 = await host.read()
        if rx_valid:
            await host.cmd(CMD_ACK)
            print(f"program pushed: {uo:02X}")
        if (pin0, pin1) != last_pins:
            print(f"pins:           PIN0={pin0} PIN1={pin1}")
            last_pins = (pin0, pin1)
    st = await host.status()
    flags = [n for bit, n in ((ST_OVR, "overrun"), (ST_RXV, "rx_valid"),
                              (ST_EMPTY, "tx_fifo_empty"), (ST_STALL, "stalled")) if st & bit]
    print(f"final status:   pc={st & 0x0F} " + (" ".join(flags) if flags else "(no flags)"))


async def i2c_commands(host, args):
    """The --i2c-* options. They expect programs/i2c.asm to be the loaded program."""
    if args.i2c_scan is not None:
        first, last = 0x08, 0x77
        if len(args.i2c_scan) == 2:
            first, last = int(args.i2c_scan[0], 0), int(args.i2c_scan[1], 0)
        print(f"scanning 0x{first:02X}..0x{last:02X} (each address takes a moment over USB)")
        found = await host.i2c_scan(first, last)
        print("devices found:  " + (" ".join(f"0x{a:02X}" for a in found) if found else "none"))
    wrote = True
    if args.i2c_write:
        addr, data = int(args.i2c_write[0], 0), [int(b, 0) & 0xFF for b in args.i2c_write[1:]]
        wrote = await host.i2c_write(addr, data, stop=not args.i2c_read)
        print(f"write 0x{addr:02X}:     " + " ".join(f"{b:02X}" for b in data)
              + ("   acknowledged" if wrote else "   NOT acknowledged"))
    if args.i2c_read and wrote:
        addr, count = int(args.i2c_read[0], 0), int(args.i2c_read[1], 0)
        data = await host.i2c_read(addr, count)
        print(f"read  0x{addr:02X}:     "
              + (" ".join(f"{b:02X}" for b in data) if data is not None else "address NOT acknowledged"))


def main():
    ap = argparse.ArgumentParser(description="Run a piolite program on the FPGA.")
    ap.add_argument("program", help="assembly file, e.g. programs/blink.asm")
    ap.add_argument("--port", required=True, help="serial port of the board, e.g. COM5 or /dev/ttyUSB1")
    ap.add_argument("--baud", type=int, default=2_000_000,
                    help="PC<->FPGA serial baud; must match the bitstream (default 2000000; "
                         "an older 115200 bitstream needs --baud 115200)")
    ap.add_argument("--clock", type=float, default=8_000_000, help="chip clock in Hz while running")
    ap.add_argument("--tx", nargs="*", default=[], metavar="BYTE", help="bytes to send to the program")
    ap.add_argument("--text", default="", help="text to send to the program, as bytes")
    ap.add_argument("--watch", type=float, default=2.0,
                    help="seconds to keep reporting pin changes and pushed bytes")
    ap.add_argument("--i2c-scan", nargs="*", metavar="ADDR",
                    help="with programs/i2c.asm: list the addresses that answer (optionally FIRST LAST)")
    ap.add_argument("--i2c-write", nargs="+", metavar="N",
                    help="with programs/i2c.asm: ADDRESS then the bytes to write")
    ap.add_argument("--i2c-read", nargs=2, metavar=("ADDRESS", "COUNT"),
                    help="with programs/i2c.asm: read COUNT bytes; after --i2c-write it uses a repeated START")
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
