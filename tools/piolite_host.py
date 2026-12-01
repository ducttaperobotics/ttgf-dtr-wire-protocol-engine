# SPDX-License-Identifier: Apache-2.0
"""The host side of the chip: everything an external microcontroller would do to it.

PinHost drives the pins one clock at a time through a "backend". The same code runs
against the Python model (ModelBackend, below) and against the Verilog under cocotb
(CocotbBackend, in test/test.py), which is why its methods are async.

Pins (uio):  [0] PIN0  [1] PIN1  [2] WR  [4:3] MODE  [5] TX_TAKEN  [6] RX_VALID  [7] RUN
"""

from piolite_asm import MAX_WORDS
from piolite_model import PioliteModel

CMD_ACK, CMD_CLR, CMD_FLUSH = 1, 2, 4                         # MODE 3 command bits (bus[7] = 1)
ST_OVR, ST_RXV, ST_EMPTY, ST_STALL = 0x80, 0x40, 0x20, 0x10   # status byte; low nibble = pc
JMP0 = 0x00                                                   # op for "jmp 0"


class ModelBackend:
    """Runs the pure-Python model. No simulator needed."""

    def __init__(self):
        self.model = PioliteModel()

    async def step(self, ui_in, uio_in, rst_n=1):
        return self.model.step(ui_in, uio_in, rst_n)


class PinHost:
    def __init__(self, backend):
        self.backend = backend
        self.ui = 0
        self.wr = 0
        self.mode = 0
        self.run = 0
        self.ext0 = 1          # level on pin0 / pin1 when the chip is not driving them (pull-ups)
        self.ext1 = 1
        self.sl0 = 1           # an open-drain device on pin0 (0 = pulling low)
        self.l0 = 1            # resolved pin levels, as a logic analyser would see them
        self.l1 = 1
        self.log0 = []         # one sample per clock
        self.log1 = []
        self.hook = None       # called once per clock, e.g. a device model
        self.t = 0
        self._uo = None
        self._uio_out = 0
        self._uio_oe = 0

    # ---- pins ---------------------------------------------------------------------
    def uo(self):
        assert self._uo is not None, "uo_out is undefined"
        return self._uo

    def taken(self):
        return (self._uio_out >> 5) & 1

    def rx_valid(self):
        return (self._uio_out >> 6) & 1

    def _resolve(self):
        o, oe = self._uio_out, self._uio_oe
        self.l0 = ((o & 1) if (oe & 1) else self.ext0) & self.sl0
        self.l1 = ((o >> 1) & 1) if (oe & 2) else self.ext1

    def _uio_in(self):
        return self.l0 | (self.l1 << 1) | (self.wr << 2) | (self.mode << 3) | (self.run << 7)

    async def tick(self, n=1):
        """Let n clocks pass."""
        for _ in range(n):
            self._resolve()
            if self.hook:
                self.hook(self)
                self._resolve()
            self._uo, self._uio_out, self._uio_oe = await self.backend.step(self.ui, self._uio_in())
            self.t += 1
            self._resolve()
            self.log0.append(self.l0)
            self.log1.append(self.l1)

    async def reset(self):
        self.ui, self.wr, self.mode, self.run = 0, 0, 0, 0
        for _ in range(10):
            self._uo, self._uio_out, self._uio_oe = await self.backend.step(0, 0b11, rst_n=0)
        await self.tick(2)
        self.log0.clear()
        self.log1.clear()

    # ---- host operations ----------------------------------------------------------
    async def strobe(self):
        self.wr = 1
        await self.tick(5)     # bus must stay valid for five clocks after WR rises
        self.wr = 0
        await self.tick(3)

    async def exec(self, op):
        """Run one instruction now (no delay, no side-set)."""
        self.mode, self.ui = 3, op & 0x7F
        await self.strobe()
        self.mode = 0

    async def cmd(self, bits):
        self.mode, self.ui = 3, 0x80 | bits
        await self.strobe()
        self.mode = 0

    async def status(self):
        self.mode = 3
        await self.tick()
        v = self.uo()
        self.mode = 0
        await self.tick()
        return v

    async def load(self, prog):
        """Halt, write all program slots, run the program's init instructions and config."""
        self.run = 0
        await self.tick(4)
        await self.exec(JMP0)
        for w in prog.padded(MAX_WORDS):
            self.mode, self.ui = 1, w & 0xFF
            await self.strobe()
            self.mode, self.ui = 2, w >> 8
            await self.strobe()
        self.mode = 0
        await self.exec(JMP0)
        for op in prog.init:
            await self.exec(op)
        await self.exec(0x50 | prog.cfg)

    async def tx(self, byte, timeout=4000):
        """Queue one byte. Returns False if the FIFO stayed full for `timeout` clocks."""
        self.mode, self.ui, self.wr = 0, byte, 1
        while not self.taken() and timeout > 0:
            await self.tick()
            timeout -= 1
        ok = bool(self.taken())
        self.wr = 0
        await self.tick()
        while self.taken():
            await self.tick()
        return ok

    async def rx(self, react=0, timeout=6000):
        """Wait for RX_VALID, read the byte after `react` clocks, release the register."""
        while not self.rx_valid() and timeout > 0:
            await self.tick()
            timeout -= 1
        if not self.rx_valid():
            return None
        await self.tick(react)
        v = self.uo()
        await self.cmd(CMD_ACK)
        return v


# ---- device models -------------------------------------------------------------------
class I2CSlaveModel:
    """A minimal open-drain I2C device: ACKs its address, stores bytes written to it and
    returns `rdata` for every byte read. Call step() once per chip clock."""

    def __init__(self, addr=0x50, rdata=0xC5):
        self.addr, self.rdata = addr, rdata
        self.pscl = self.psda = 1
        self.bit, self.sh, self.rd, self.addressed, self.drive = -1, 0, 0, 0, 1
        self.wrote, self.starts, self.stops, self.master_ack = [], 0, 0, None

    def step(self, scl, sda):
        """Give it the bus levels; returns what it does to SDA (0 = pull low, 1 = release)."""
        if scl and self.pscl and self.psda and not sda:          # START
            self.starts += 1
            self.bit, self.sh, self.addressed, self.rd, self.drive = 0, 0, 0, 0, 1
            self.on_start()
        elif scl and self.pscl and not self.psda and sda:        # STOP
            self.stops += 1
            self.bit, self.drive = -1, 1
        elif scl and not self.pscl and self.bit >= 0:            # rising edge: sample
            if self.bit < 8:
                self.sh = (self.sh << 1) | sda
            elif self.rd and self.addressed == 2:
                self.master_ack = sda
            self.bit += 1
        elif not scl and self.pscl and self.bit >= 0:            # falling edge: drive
            self.drive = 1
            if self.bit == 8:
                if self.addressed == 0:
                    if (self.sh >> 1) == self.addr:
                        self.addressed, self.rd, self.drive = 1, self.sh & 1, 0
                    else:
                        self.bit = -1
                elif not self.rd:
                    self.wrote.append(self.sh)
                    self.on_write(self.sh)
                    self.drive = 0
            elif self.bit == 9:
                self.bit, self.sh = 0, 0
                if self.rd and self.addressed == 2 and self.master_ack:
                    self.bit = -1                                # NACK: the master wants no more
                elif self.addressed == 1:
                    self.addressed = 2
                if self.rd and self.addressed == 2 and self.bit == 0:
                    self.drive = (self.rdata >> 7) & 1
            elif self.rd and self.addressed == 2 and self.bit < 8:
                self.drive = (self.rdata >> (7 - self.bit)) & 1
        self.pscl, self.psda = scl, sda
        return self.drive

    def __call__(self, host):                                    # use as a PinHost hook
        host.sl0 = self.step(host.l1, host.l0)

    def on_start(self):                                          # for subclasses
        pass

    def on_write(self, byte):
        pass


class Ssd1306Model(I2CSlaveModel):
    """Enough of an SSD1306 OLED controller to check a driver against: it follows the
    command stream and keeps the display memory (8 pages of `columns` bytes)."""

    PARAMS = {0x81: 1, 0x20: 1, 0x21: 2, 0x22: 2, 0xA8: 1, 0xD3: 1, 0xD5: 1, 0xD9: 1,
              0xDA: 1, 0xDB: 1, 0x8D: 1, 0x26: 6, 0x27: 6, 0x29: 5, 0x2A: 5, 0xA3: 2}
    COLUMNS = 128

    def __init__(self, addr=0x3C, status=0x43):
        super().__init__(addr=addr, rdata=status)
        self.columns = self.COLUMNS
        self.ram = bytearray(self.columns * 8)
        self.display_on = self.charge_pump = self.all_on = False
        self.rows = 64
        self.addressing = 2                      # 0 = fill a rectangle, 2 = stay within a page
        self.col0, self.col1, self.page0, self.page1 = 0, self.columns - 1, 0, 7
        self.col = self.page = 0
        self.control = None
        self.command = []
        self.data_bytes = 0

    def on_start(self):
        self.control, self.command = None, []

    def on_write(self, byte):
        if self.control is None:                 # first byte: what the rest means
            self.control = byte
        elif self.control == 0x40:               # display data
            self.ram[self.page * self.columns + self.col] = byte
            self.data_bytes += 1
            self._advance()
        elif self.control == 0x00:               # commands
            self.command.append(byte)
            if len(self.command) > self.PARAMS.get(self.command[0], 0):
                self._run(self.command)
                self.command = []

    def _advance(self):
        if self.addressing == 0:
            self.col += 1
            if self.col > self.col1:
                self.col = self.col0
                self.page = self.page0 if self.page >= self.page1 else self.page + 1
        else:
            self.col = (self.col + 1) % self.columns

    def _run(self, c):
        op = c[0]
        if op in (0xAE, 0xAF):
            self.display_on = op == 0xAF
        elif op in (0xA4, 0xA5):
            self.all_on = op == 0xA5
        elif op == 0xA8:
            self.rows = c[1] + 1
        elif 0xB0 <= op <= 0xB7:
            self.page = op & 7
        elif op <= 0x0F:
            self.col = (self.col & 0xF0) | op
        elif op <= 0x1F:
            self.col = ((op & 0x0F) << 4 | (self.col & 0x0F)) % self.columns
        else:
            self._run_own(c)

    def _run_own(self, c):                       # commands only this controller has
        op = c[0]
        if op == 0x8D:
            self.charge_pump = bool(c[1] & 0x04)
        elif op == 0x20:
            self.addressing = c[1] & 3
        elif op == 0x21:
            self.col0, self.col1 = c[1] & 127, c[2] & 127
            self.col = self.col0
        elif op == 0x22:
            self.page0, self.page1 = c[1] & 7, c[2] & 7
            self.page = self.page0

    def lit(self):
        """True if a real panel would be showing something."""
        return self.display_on and self.charge_pump

    def visible(self, pages, first_column=0, width=128):
        """The part of the memory that is behind the glass."""
        return b"".join(bytes(self.ram[p * self.columns + first_column:p * self.columns + first_column + width])
                        for p in range(pages))


class Sh1106Model(Ssd1306Model):
    """The SH1106 differs where it matters to a driver: 132 columns of memory, no
    rectangle-fill addressing, and a different command for its voltage converter."""

    PARAMS = {0x81: 1, 0xA8: 1, 0xD3: 1, 0xD5: 1, 0xD9: 1, 0xDA: 1, 0xDB: 1, 0xAD: 1}
    COLUMNS = 132

    def __init__(self, addr=0x3C, status=0x48):
        super().__init__(addr=addr, status=status)
        self.charge_pump = True                  # its converter is on after reset

    def _run_own(self, c):
        if c[0] == 0xAD:
            self.charge_pump = bool(c[1] & 0x01)


def uart_wave(data, tpb=8, lead=40, tail=40):
    """Pin levels, one per clock, for a UART sender (tpb = clocks per bit)."""
    w = [1] * lead
    for b in data:
        w += [0] * tpb
        for bit in range(8):
            w += [(b >> bit) & 1] * tpb
        w += [1] * tpb
    return w + [1] * tail


def uart_decode(w, begin=1, tpb=8):
    """Decode like a receiver: returns ([bytes], [start indices], framing_ok)."""
    got, starts, ok = [], [], True
    i = max(begin, 1)
    while i + 10 * tpb <= len(w):
        if w[i - 1] == 1 and w[i] == 0:
            mid = i + tpb + tpb // 2
            got.append(sum(w[mid + tpb * b] << b for b in range(8)))
            ok = ok and w[mid + 8 * tpb] == 1
            starts.append(i)
            i += 9 * tpb + tpb // 2
        else:
            i += 1
    return got, starts, ok


def ws_decode(w, begin=1):
    """Returns (high time of each pulse, index of each rising edge, longest low gap)."""
    highs, rises = [], []
    for i in range(max(begin, 1), len(w) - 12):
        if w[i - 1] == 0 and w[i] == 1:
            n = 0
            while w[i + n]:
                n += 1
            highs.append(n)
            rises.append(i)
    gap = max((rises[k] - rises[k - 1] - highs[k - 1] for k in range(1, len(rises))), default=0)
    return highs, rises, gap


def spi_decode(data, clock, begin=1):
    """Bytes seen by an SPI receiver sampling `data` on each rising edge of `clock`."""
    bits = [data[i] for i in range(max(begin, 1), len(clock)) if clock[i - 1] == 0 and clock[i] == 1]
    out = []
    for k in range(0, len(bits) - len(bits) % 8, 8):
        out.append(int("".join(str(b) for b in bits[k:k + 8]), 2))
    return out


def wave_text(log0, log1, begin=0, end=None, per_row=100):
    """The two pins drawn with one character per clock ( _ low, # high )."""
    end = len(log0) if end is None else min(end, len(log0))
    rows = []
    for a in range(begin, end, per_row):
        b = min(a + per_row, end)
        rows.append(f"clock {a - begin:>5}")
        rows.append("  pin0  " + "".join("#" if v else "_" for v in log0[a:b]))
        rows.append("  pin1  " + "".join("#" if v else "_" for v in log1[a:b]))
    return "\n".join(rows)


async def run_program(host, prog, tx=(), uart_in=(), clocks=300, clocks_per_bit=8):
    """Reset, load `prog`, start it, feed it `tx` bytes and (optionally) a UART signal on
    pin0, and let it run. Returns what happened, for printing."""
    await host.reset()
    await host.load(prog)
    wave = uart_wave(uart_in, tpb=clocks_per_bit, lead=20, tail=0) if uart_in else []
    pos = [0]

    def drive(h):
        h.ext0 = wave[pos[0]] if pos[0] < len(wave) else 1
        pos[0] += 1

    if wave:
        host.hook = drive
    host.run = 1
    mark = len(host.log0)
    received, dropped = [], 0

    async def drain():
        if host.rx_valid():
            received.append(await host.rx())

    for b in tx:
        await drain()
        if not await host.tx(b, timeout=2000):
            dropped += 1
            break
    while len(host.log0) - mark < max(clocks, len(wave) + 12 * clocks_per_bit if wave else 0):
        await drain()
        await host.tick()
    status = await host.status()
    return {"mark": mark, "received": received, "dropped": dropped, "status": status}


def describe_status(st):
    flags = [name for bit, name in ((ST_OVR, "overrun"), (ST_RXV, "rx_valid"),
                                    (ST_EMPTY, "tx_fifo_empty"), (ST_STALL, "stalled")) if st & bit]
    return f"pc={st & 0x0F} " + (" ".join(flags) if flags else "(no flags)")
