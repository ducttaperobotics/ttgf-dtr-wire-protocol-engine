# SPDX-License-Identifier: Apache-2.0
"""
piolite on TinyTapeout silicon -- a MicroPython host for the TT demo board (RP2040).

DRAFT. Written against the documented TinyTapeout `tt` MicroPython API before the chip is in
hand; the lines that touch that API are marked "TT-API" so you can adjust them to whatever
firmware version your demo board runs. Everything else (the piolite host protocol, the WS2812
and I2C logic) is a direct port of what ran on the FPGA, so it is already proven.

WHY THIS EXISTS
    On the Cmod A7 a *bridge* ran on the FPGA and spoke USB-serial to a PC. The real ASIC has
    no bridge -- it is just the piolite core with the TinyTapeout pins. So the RP2040 on the TT
    demo board has to play the host: generate the chip clock, drive the host bus, and read the
    status pins. That is what this file does.

CHIP PIN MAP (from src/project.v)
    ui_in[7:0]   HOST_D0..D7   byte to the chip          (RP2040 drives)
    uo_out[7:0]  RX byte / status                        (RP2040 reads)
    uio[0]       PIN0   I2C SDA / UART                    (chip <-> device)
    uio[1]       PIN1   I2C SCL / WS2812 DIN              (chip  -> device)
    uio[2]       WR     host strobe                       (RP2040 drives)
    uio[3]       MODE0                                    (RP2040 drives)
    uio[4]       MODE1                                    (RP2040 drives)
    uio[5]       TX_TAKEN                                 (RP2040 reads)
    uio[6]       RX_VALID                                 (RP2040 reads)
    uio[7]       RUN                                      (RP2040 drives)
    So the RP2040 drives uio bits {2,3,4,7} and reads {5,6}; bits {0,1} belong to the chip and
    the OLED / WS2812 wired to them. uio_oe_pico = 0b10011100 = 0x9C.

WIRING (TT demo board PMOD that carries uio)
    OLED SDA        -> uio[0] (PIN0)         plus a pull-up to 3V3
    OLED SCL        -> uio[1] (PIN1)         plus a pull-up to 3V3
    WS2812 DIN      -> uio[1] (PIN1), through the 74HC08 gate (see GATE below)
    grounds common; WS2812 +5V from its own supply.

GATE (optional, same trick as the FPGA)
    On silicon there is no spare *chip* pin, so drive the 74HC08 enable straight from a spare
    *RP2040* GPIO -- the RP2040 is the host, so it knows the phase. Pass its GP number as
    `gate_gp`. 74HC08: DIN = PIN1 AND gate.  Low during the OLED phase (panel dark), high for
    the WS2812 phase. Leave gate_gp=None if you did not fit the gate.

RUN IT
    Copy this file (and, for OLED graphics, tools/ssd1306.py + tools/font8x8.py) onto the Pico.
    >>> import piolite_tt
    >>> piolite_tt.combo(gate_gp=22)      # or combo() with no gate
"""

import gc
import math
import time

try:
    from machine import Pin
except ImportError:
    Pin = None
try:
    from ttboard.demoboard import DemoBoard          # TT-API
except ImportError:
    DemoBoard = None

# ---- piolite protocol constants ---------------------------------------------
JMP0 = 0x00
CMD_ACK, CMD_CLR, CMD_FLUSH = 1, 2, 4
MAX_WORDS = 8
UIO_OE_PICO = 0b10011100                              # RP2040 drives uio bits 7,4,3,2

# ---- programs, pre-assembled from programs/*.asm (tools/piolite_asm) ---------
WS2812 = {"words": [0x771, 0x593, 0x580, 0x500, 0, 0, 0, 0], "init": [0x68], "cfg": 0x2}
I2C    = {"words": [0x073, 0x048, 0x670, 0x7F2, 0x722, 0x074, 0, 0], "init": [], "cfg": 0x4}


# =============================================================================
# Board access layer -- the ONLY TinyTapeout-firmware-specific code.
# =============================================================================
class Chip:
    def __init__(self, gate_gp=None, design="tt_um_ducttaperobotics_piolite"):
        if DemoBoard is None:
            raise RuntimeError("ttboard not found: run this on the TT demo board's RP2040")
        self.tt = DemoBoard.get()                                    # TT-API
        getattr(self.tt.shuttle, design).enable()                    # TT-API: select piolite
        self.tt.uio_oe_pico.value = UIO_OE_PICO                      # TT-API: RP drives WR/MODE/RUN
        self.hz = 8_000_000
        self.gate = Pin(gate_gp, Pin.OUT) if (gate_gp is not None and Pin) else None
        if self.gate:
            self.gate.value(1)                                       # gate open by default

    def set_clock(self, hz):
        self.hz = hz
        self.tt.clock_project_PWM(hz)                                # TT-API: free-running clock

    def reset(self):
        self.tt.clock_project_PWM(self.hz)                           # TT-API
        self.tt.reset_project(True)                                  # TT-API: rst_n = 0
        time.sleep_us(50)
        self.tt.reset_project(False)                                 # TT-API: rst_n = 1
        time.sleep_us(10)

    def drive(self, ui, wr, mode, run):
        self.tt.ui_in.value = ui & 0xFF                             # TT-API
        self.tt.uio_in.value = ((wr & 1) << 2) | ((mode & 3) << 3) | ((run & 1) << 7)  # TT-API

    def uo(self):
        return self.tt.uo_out.value                                  # TT-API

    def taken(self):
        return (self.tt.uio_out.value >> 5) & 1                      # TT-API

    def rx_valid(self):
        return (self.tt.uio_out.value >> 6) & 1                      # TT-API

    def gate_enable(self, on):
        if self.gate:
            self.gate.value(1 if on else 0)

    def wait_clocks(self, n):
        time.sleep_us(max(1, (n * 1_000_000 + self.hz - 1) // self.hz))


# =============================================================================
# Host protocol -- a port of tools/piolite_host.PinHost. Clock free-runs; the
# handshakes poll TX_TAKEN / RX_VALID so they do not depend on exact timing.
# =============================================================================
class Host:
    def __init__(self, chip):
        self.chip = chip
        self.ui = self.wr = self.mode = self.run = 0

    def _apply(self):
        self.chip.drive(self.ui, self.wr, self.mode, self.run)

    def wait(self, n=1):
        self.chip.wait_clocks(n)

    def set_clock(self, hz):
        self.chip.set_clock(hz)

    def reset(self):
        self.ui = self.wr = self.mode = self.run = 0
        self._apply()
        self.chip.reset()
        self._apply()

    def strobe(self):
        self.wr = 1; self._apply(); self.wait(6)       # bus valid while WR is high
        self.wr = 0; self._apply(); self.wait(4)

    def exec(self, op):
        self.mode = 3; self.ui = op & 0x7F; self._apply()
        self.strobe()
        self.mode = 0; self._apply()

    def cmd(self, bits):
        self.mode = 3; self.ui = 0x80 | bits; self._apply()
        self.strobe()
        self.mode = 0; self._apply()

    def status(self):
        self.mode = 3; self._apply(); self.wait(2)
        v = self.chip.uo()
        self.mode = 0; self._apply(); self.wait(1)
        return v

    def run_program(self, on=True):
        self.run = 1 if on else 0; self._apply(); self.wait(2)

    def load(self, prog):
        self.run = 0; self._apply(); self.wait(4)
        self.exec(JMP0)
        words = (list(prog["words"]) + [0] * MAX_WORDS)[:MAX_WORDS]
        for w in words:
            self.mode = 1; self.ui = w & 0xFF; self._apply(); self.strobe()
            self.mode = 2; self.ui = (w >> 8) & 0xFF; self._apply(); self.strobe()
        self.mode = 0; self._apply()
        self.exec(JMP0)
        for op in prog["init"]:
            self.exec(op)
        self.exec(0x50 | prog["cfg"])

    def tx(self, byte, timeout_us=5000):
        self.mode = 0; self.ui = byte & 0xFF; self.wr = 1; self._apply()
        t0 = time.ticks_us()
        while not self.chip.taken():
            if time.ticks_diff(time.ticks_us(), t0) > timeout_us:
                self.wr = 0; self._apply()
                return False
        self.wr = 0; self._apply()
        while self.chip.taken():
            pass
        return True

    def rx(self, react=0, timeout_us=8000):
        t0 = time.ticks_us()
        while not self.chip.rx_valid():
            if time.ticks_diff(time.ticks_us(), t0) > timeout_us:
                return None
        if react:
            self.wait(react)
        v = self.chip.uo()
        self.cmd(CMD_ACK)
        return v

    def rx_wait(self):
        v = self.rx()
        if v is None:
            raise RuntimeError("the program did not push a byte")
        return v

    # ---- WS2812 ----
    def show(self, frame):
        """Stream one WS2812 frame (a bytes/bytearray). Clock must be 8 MHz.
        gc first so a collection does not stall mid-frame and tear it."""
        gc.collect()
        for b in frame:
            if not self.tx(b):
                raise RuntimeError("the program stopped taking bytes")
        time.sleep_us(300)                              # line idles low -> WS2812 latch

    # ---- I2C (programs/i2c.asm: SDA=PIN0, SCL=PIN1) ----
    def i2c_start(self):
        for op in (0x65, 0x6A, 0x64, 0x68):
            self.exec(op)

    def i2c_stop(self):
        for op in (0x64, 0x6A, 0x65):
            self.exec(op)

    def i2c_byte(self, data, ack=False):
        if not self.tx(data):
            raise RuntimeError("TX FIFO full")
        seen = self.rx_wait()
        if not self.tx(0x00 if ack else 0xFF):
            raise RuntimeError("TX FIFO full")
        acked = (self.rx_wait() & 1) == 0
        return seen, acked

    def i2c_write(self, addr, data, stop=True):
        self.i2c_start()
        ok = self.i2c_byte((addr << 1) & 0xFE)[1]
        for b in data:
            if not ok:
                break
            ok = self.i2c_byte(b)[1]
        if stop or not ok:
            self.i2c_stop()
        return ok

    def i2c_write_fast(self, addr, data):
        # correct, though not the bridge's batched fast path; this lets tools/ssd1306.py run here
        self.i2c_write(addr, list(data))

    def i2c_scan(self, first=0x08, last=0x77):
        found = []
        for a in range(first, last + 1):
            self.i2c_start()
            if self.i2c_byte(a << 1)[1]:
                found.append(a)
            self.i2c_stop()
        return found


# =============================================================================
# WS2812 matrix (ported from fpga/ws2812.py, trimmed)
# =============================================================================
def hsv(h, s=1.0, v=1.0):
    h = h % 1.0
    i = int(h * 6)
    f = h * 6 - i
    p, q, t = v * (1 - s), v * (1 - f * s), v * (1 - (1 - f) * s)
    r, g, b = [(v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q)][i % 6]
    return int(r * 255), int(g * 255), int(b * 255)


class Matrix:
    def __init__(self, width=16, height=16, serpentine=True, brightness=40):
        self.width, self.height = width, height
        self.serpentine = serpentine
        self.brightness = brightness
        self.buf = [(0, 0, 0)] * (width * height)

    def clear(self):
        for i in range(len(self.buf)):
            self.buf[i] = (0, 0, 0)

    def set(self, x, y, r, g, b):
        if 0 <= x < self.width and 0 <= y < self.height:
            self.buf[y * self.width + x] = (int(r) & 0xFF, int(g) & 0xFF, int(b) & 0xFF)

    def frame_bytes(self):
        out = bytearray()
        s = self.brightness
        for y in range(self.height):
            xs = range(self.width)
            if self.serpentine and (y & 1):
                xs = range(self.width - 1, -1, -1)
            for x in xs:
                r, g, b = self.buf[y * self.width + x]
                out += bytes((g * s // 255, r * s // 255, b * s // 255))   # WS2812 = GRB
        return out


def scene_rainbow(host, m, frames):
    span = m.width + m.height
    for k in range(frames):
        for y in range(m.height):
            for x in range(m.width):
                m.set(x, y, *hsv((x + y) / span + k / 60.0))
        host.show(m.frame_bytes())


def scene_plasma(host, m, frames):
    for k in range(frames):
        t = k * 0.15
        for y in range(m.height):
            for x in range(m.width):
                vv = math.sin(x / 3.0 + t) + math.sin(y / 3.0 - t) + math.sin((x + y) / 4.0 + t)
                m.set(x, y, *hsv(vv / 6.0 + 0.5))
        host.show(m.frame_bytes())


# =============================================================================
# Demos
# =============================================================================
def ws2812_demo(gate_gp=None, loops=0, brightness=40):
    """WS2812 only: a good first bring-up once the panel is wired."""
    host = Host(Chip(gate_gp=gate_gp))
    host.reset()
    host.chip.gate_enable(True)
    host.set_clock(8_000_000)
    host.load(WS2812)
    host.run_program(True)
    m = Matrix(brightness=brightness)
    n = 0
    while True:
        scene_rainbow(host, m, 120)
        scene_plasma(host, m, 120)
        n += 1
        if loops and n >= loops:
            break
    m.clear(); host.show(m.frame_bytes())


def oled_phase(host, addr=0x3C):
    """Minimal OLED touch. If tools/ssd1306.py + font8x8.py are on the Pico it writes a
    message; otherwise it just scans the bus to prove the OLED answers."""
    host.set_clock(1_200_000)
    host.load(I2C)
    host.run_program(True)
    try:
        from ssd1306 import Display                       # optional, copy it onto the Pico
        d = Display(host, "ssd1306-128x32", addr)
        d.init()
        d.clear(); d.text(0, 0, "See the", scale=2)
        d.text(0, 18, "LED screen!", scale=1)
        d.show()
    except ImportError:
        print("OLED devices found:", [hex(a) for a in host.i2c_scan()])


def combo(gate_gp=None, loops=0, brightness=40, addr=0x3C):
    """OLED then WS2812, from one program, mirroring fpga/demo_combo.py.
    Pass gate_gp (a spare RP2040 GP wired to the 74HC08 enable) to keep the panel dark
    through the OLED phase; leave it None to accept the shared-pin speckle."""
    host = Host(Chip(gate_gp=gate_gp))
    host.reset()
    m = Matrix(brightness=brightness)

    host.chip.gate_enable(True)                           # start dark
    host.set_clock(8_000_000); host.load(WS2812); host.run_program(True)
    m.clear(); host.show(m.frame_bytes())

    n = 0
    while True:
        host.chip.gate_enable(False)                      # mute the panel during I2C
        oled_phase(host, addr)

        host.set_clock(8_000_000); host.load(WS2812); host.run_program(True)
        host.chip.gate_enable(True)                       # open the gate for the panel
        m.clear(); host.show(m.frame_bytes())
        time.sleep_ms(1500)                               # OLED message up, panel dark
        scene_rainbow(host, m, 120)
        scene_plasma(host, m, 120)
        m.clear(); host.show(m.frame_bytes())

        n += 1
        if loops and n >= loops:
            break
