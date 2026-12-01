# SPDX-License-Identifier: Apache-2.0
"""A small driver for SSD1306-family OLED displays behind an I2C bus.

It knows nothing about how the bus is reached. Give it a "port" with one method,

    async i2c_write_fast(address, data_bytes)

and optionally begin() / flush() to group several writes. fpga/fpga_host.py provides one
for the FPGA harness; a microcontroller driving the chip's host pins would provide another.

    display = Display(port, "ssd1306-128x32")
    await display.init()
    display.text(0, 0, "hello")
    await display.show()
"""

from font8x8 import FONT

# What differs between panels is the geometry, a handful of set-up values, and how a
# frame is sent:
#   "window"  SSD1306 / SSD1309: name a rectangle once, then stream every byte into it.
#   "pages"   SH1106: no rectangle command, so each 8-pixel-tall strip is addressed in
#             turn. Its memory is 132 columns wide and the glass shows columns 2..129.
# 8D 14 (SSD1306) turns on the charge pump that makes the panel's drive voltage.
PROFILES = {
    "ssd1306-128x32": {
        "width": 128, "height": 32, "send": "window", "column_offset": 0,
        "init": [0xAE, 0xD5, 0x80, 0xA8, 0x1F, 0xD3, 0x00, 0x40, 0x8D, 0x14, 0x20, 0x00,
                 0xA1, 0xC8, 0xDA, 0x02, 0x81, 0x8F, 0xD9, 0xF1, 0xDB, 0x40, 0xA4, 0xA6, 0x2E, 0xAF],
    },
    "ssd1306-128x64": {
        "width": 128, "height": 64, "send": "window", "column_offset": 0,
        "init": [0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0xD3, 0x00, 0x40, 0x8D, 0x14, 0x20, 0x00,
                 0xA1, 0xC8, 0xDA, 0x12, 0x81, 0xCF, 0xD9, 0xF1, 0xDB, 0x40, 0xA4, 0xA6, 0x2E, 0xAF],
    },
    "sh1106-128x64": {
        "width": 128, "height": 64, "send": "pages", "column_offset": 2,
        "init": [0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0xD3, 0x00, 0x40, 0xAD, 0x8B, 0xA1, 0xC8,
                 0xDA, 0x12, 0x81, 0x80, 0xD9, 0x22, 0xDB, 0x35, 0xA4, 0xA6, 0xAF],
    },
}

COMMANDS, DATA = 0x00, 0x40        # first byte of every write: what the rest means


def guess_from_status(status):
    """(description, profile to try first) from the status byte, by the rule of thumb the
    ss_oled library uses. The data sheets do not promise it, so it only decides which
    profile to try first; a person looking at the test card has the last word."""
    low = status & 0x0F
    if low == 0x8:
        return "SH1106", "sh1106-128x64"
    if low in (0x7, 0xF):
        return "SH1107 (no profile for it yet)", None
    if low == 0x6:
        return "SSD1306, 128x64", "ssd1306-128x64"
    if low == 0x3:
        return "SSD1306, smaller than 128x64", "ssd1306-128x32"
    return "a controller this rule does not know", None


class Display:
    def __init__(self, port, profile="ssd1306-128x32", addr=0x3C):
        self.port = port
        self.addr = addr
        self.profile = profile
        p = PROFILES[profile]
        self.width, self.height, self._init = p["width"], p["height"], p["init"]
        self._send, self._offset = p["send"], p["column_offset"]
        self.pages = self.height // 8
        # One byte per 8-pixel-tall column strip: index = page * width + x, bit 0 on top.
        self.fb = bytearray(self.width * self.pages)
        self.frames_sent = 0

    # ---- talking to the panel -------------------------------------------------------
    async def init(self):
        await self.port.i2c_write_fast(self.addr, [COMMANDS] + self._init)

    async def command(self, *values):
        await self.port.i2c_write_fast(self.addr, [COMMANDS] + list(values))

    async def show(self):
        """Send the whole frame buffer."""
        grouped = hasattr(self.port, "begin")
        if grouped:
            self.port.begin()
        w = self.width
        if self._send == "window":
            await self.port.i2c_write_fast(self.addr, [COMMANDS, 0x21, 0, w - 1, 0x22, 0, self.pages - 1])
            await self.port.i2c_write_fast(self.addr, bytes([DATA]) + bytes(self.fb))
        else:
            for page in range(self.pages):
                await self.port.i2c_write_fast(
                    self.addr, [COMMANDS, 0xB0 | page, self._offset & 0x0F, 0x10 | (self._offset >> 4)])
                await self.port.i2c_write_fast(self.addr, bytes([DATA]) + bytes(self.fb[page * w:(page + 1) * w]))
        if grouped:
            await self.port.flush()
        self.frames_sent += 1

    # ---- drawing into the frame buffer ----------------------------------------------
    def clear(self, on=False):
        self.fb[:] = bytes([0xFF if on else 0x00]) * len(self.fb)

    def pixel(self, x, y, on=True):
        if 0 <= x < self.width and 0 <= y < self.height:
            i, bit = (y >> 3) * self.width + x, 1 << (y & 7)
            self.fb[i] = (self.fb[i] | bit) if on else (self.fb[i] & ~bit)

    def get(self, x, y):
        return bool(self.fb[(y >> 3) * self.width + x] & (1 << (y & 7)))

    def hline(self, x, y, length, on=True):
        for i in range(length):
            self.pixel(x + i, y, on)

    def vline(self, x, y, length, on=True):
        for i in range(length):
            self.pixel(x, y + i, on)

    def rect(self, x, y, w, h, on=True):
        self.hline(x, y, w, on)
        self.hline(x, y + h - 1, w, on)
        self.vline(x, y, h, on)
        self.vline(x + w - 1, y, h, on)

    def fill_rect(self, x, y, w, h, on=True):
        for j in range(h):
            self.hline(x, y + j, w, on)

    def line(self, x0, y0, x1, y1, on=True):
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx + dy
        while True:
            self.pixel(x0, y0, on)
            if x0 == x1 and y0 == y1:
                return
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def text(self, x, y, string, scale=1, on=True):
        """8x8 characters; scale 2 makes them 16x16."""
        for ch in string:
            glyph = FONT[ord(ch) if ord(ch) < 128 else ord("?")]
            for row in range(8):
                for col in range(8):
                    if glyph[row] >> col & 1:
                        if scale == 1:
                            self.pixel(x + col, y + row, on)
                        else:
                            self.fill_rect(x + col * scale, y + row * scale, scale, scale, on)
            x += 8 * scale

    def test_card(self):
        """A picture that makes a wrong geometry obvious: border, corner marks, the size."""
        self.clear()
        self.rect(0, 0, self.width, self.height)
        for cx, cy in ((2, 2), (self.width - 6, 2), (2, self.height - 6), (self.width - 6, self.height - 6)):
            self.fill_rect(cx, cy, 4, 4)
        label = f"{self.width}x{self.height}"
        self.text((self.width - 8 * len(label)) // 2, (self.height - 8) // 2, label)

    def ascii(self):
        """The frame buffer as text, for looking at it without a display."""
        return "\n".join("".join("#" if self.get(x, y) else "." for x in range(self.width))
                         for y in range(self.height))
