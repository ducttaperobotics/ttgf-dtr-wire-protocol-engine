# piolite on a Digilent Cmod A7

This folder runs the exact top module that goes on the chip (`tt_um_piolite`) on an FPGA,
with a small serial bridge so a PC can act as the host. Nothing here is part of the chip.

**Status.** An earlier 115200-baud build of the bridge ran on a Cmod A7-35T: blink, the
I2C scan and writes to an SSD1306 display. The bridge now defaults to **2 Mbaud**
(`cmod_a7_top.v`, `CLKS_PER_BIT=12`), which is fast enough to feed WS2812 LEDs without the
chip's FIFO underrunning. The second-version commands (08 to 0B in `piolite_bridge.v`),
`oled.py`, and the WS2812 drivers (`ws2812.py`, `demo_combo.py`) are verified in simulation
(`fpga/sim`). WS2812 output needs the 2 Mbaud bitstream and has not yet been confirmed on a
physical panel; the SH1106 display profile has not been tried on a real panel either.

## Wiring

| Board | Signal |
|---|---|
| USB cable | Power, programming, and the serial port to the PC |
| DIP pin 1 (`pio1`) | PIN0: UART TX or RX, SPI data, I2C SDA |
| DIP pin 2 (`pio2`) | PIN1: WS2812 data, SPI clock, I2C SCL |
| LED1 / LED2 | Follow PIN0 / PIN1 |
| BTN0 | Reset |

The pins are 3.3 V. I2C needs external pull-up resistors. WS2812 strips powered from 5 V
often accept a 3.3 V data signal, but a level shifter is the reliable way. Power a WS2812
panel from its own 5 V supply (a 16x16 panel can draw many amps at full brightness), never
through the Cmod, and share the ground. An OLED and a WS2812 strip can stay wired at the
same time: they share PIN1, so only one is driven sensibly at a time, but neither is harmed
(see "WS2812 LEDs" below).

## Build and load

    vivado -mode batch -source fpga/build.tcl                            # Cmod A7-35T
    vivado -mode batch -source fpga/build.tcl -tclargs xc7a15tcpg236-1   # Cmod A7-15T

This writes `fpga/build/piolite_cmod_a7.bit`. Load it with the Vivado Hardware Manager.
The bitstream runs the serial link at 2 Mbaud; the host tools default to 2000000 to match.
(To go back to the old rate, set `CLKS_PER_BIT(208)` in `cmod_a7_top.v`, rebuild, and pass
`--baud 115200`.)

## Run a program

    pip install pyserial
    python3 fpga/fpga_host.py --port COM5 programs/blink.asm --clock 16 --watch 12
    python3 fpga/fpga_host.py --port COM5 programs/uart_tx.asm --clock 921600 --text Hello
    python3 fpga/fpga_host.py --port COM5 programs/ws2812.asm --clock 8000000 --tx 0x20 0x00 0x00

Use your board's serial port in place of `COM5` (on Linux it is usually the second
`/dev/ttyUSB` device the board creates). `--clock` is the chip clock in Hz: the bridge
divides 24 MHz by a whole number, so the nearest available frequency is used and printed.
With `--clock 16` the blink program flashes LED2 once a second, ten times, and then leaves
it off. LED1 stays lit throughout: it follows PIN0, which this program does not drive and
which rests high. LED2 is also lit from reset until a program is loaded, because an undriven
pin is pulled high.

Receiving through the bridge is slow, because the PC polls over the serial port. Leave
gaps between bytes when trying `uart_rx.asm`.

Every tool here opens the port at 2 Mbaud by default (matching the bitstream). Pass
`--baud 115200` if you are running an older bitstream.

## I2C

Wire the device's SDA to DIP pin 1, SCL to DIP pin 2, and its ground to the board's ground.
Use a 3.3 V device. The chip clock is 12 times the bus rate, so 1200000 gives 100 kHz.

    python3 fpga/fpga_host.py --port COM5 programs/i2c.asm --clock 1200000 --i2c-scan
    python3 fpga/fpga_host.py --port COM5 programs/i2c.asm --clock 1200000 --i2c-scan 0x38 0x40
    python3 fpga/fpga_host.py --port COM5 programs/i2c.asm --clock 1200000 --i2c-write 0x50 0x00 0x12
    python3 fpga/fpga_host.py --port COM5 programs/i2c.asm --clock 1200000 --i2c-write 0x50 0x00 --i2c-read 0x50 4

- `--i2c-scan` lists the addresses that answer. Give two numbers to scan only that range.
- `--i2c-write ADDRESS BYTES...` writes the bytes to the device.
- `--i2c-read ADDRESS COUNT` reads bytes. After `--i2c-write` in the same command it uses a
  repeated START, which is how a register is read: write its number, then read.

The FPGA's own pull-ups are weak. If the device's board has no pull-up resistors, add
4.7 kilohms from each line to 3.3 V, or slow the bus down (`--clock 120000` is 10 kHz).
Devices that stretch the clock (hold SCL low to make the master wait) are not supported.

## OLED display

Small I2C OLED modules (SSD1306, SSD1309, SH1106; address 0x3C or 0x3D) are wired the same
way as any I2C device. `oled.py` loads `programs/i2c.asm` and does everything else on the PC.
It needs a bitstream built from the current `piolite_bridge.v`; with an older one it says so.

    python3 fpga/oled.py --port COM5 probe
    python3 fpga/oled.py --port COM5 card
    python3 fpga/oled.py --port COM5 text "Hello" "from piolite"
    python3 fpga/oled.py --port COM5 fun
    python3 fpga/oled.py --port COM5 fun --message "your words here"

- `probe` finds the display, reads its status byte for a first guess at the controller,
  then draws a test card with each known set-up and asks which one looks right. The answer
  is saved in `.piolite_display.json` in your home folder and used by the other commands.
  `--profile` and `--addr` override it.
- `card` draws the test card, `text` shows lines of text (`--big` doubles the size).
- `fun` plays animations until Ctrl-C and prints the frame rate it reaches.

What can and cannot be detected: the address and the status byte can be read, and the status
byte usually tells an SSD1306 from an SH1106. The size of the glass cannot be read out at
all, which is why `probe` asks. Displays on SPI cannot be probed; they never answer.

The display code is in `tools/ssd1306.py` and `tools/font8x8.py`. It only needs something
with an `i2c_write_fast(address, bytes)` method, so a microcontroller driving the chip's
host pins can reuse it. A new panel type is one more entry in `PROFILES`.

A frame is sent with one USB round trip: the PC sends the whole frame, the bridge feeds it
to the chip at the pace the chip takes it. The ordinary `--i2c-write` path checks every
byte's acknowledge bit and takes several round trips per byte, so use it to check that a
device is there and the fast path to draw.

## WS2812 LEDs

Wire the strip or panel's DIN to DIP pin 2 (`pio2` / PIN1 — the pin LED2 mirrors), its 5 V
to its own supply, and its ground to that supply and to a Cmod ground. A 3.3 V -> 5 V level
shifter on DIN is recommended, especially for a panel. `ws2812.py` loads `programs/ws2812.asm`
at 8 MHz and does the colour work on the PC.

    python3 fpga/ws2812.py --port COM5 test                 # corner + first-pixel wiring check
    python3 fpga/ws2812.py --port COM5 wipe 0x20 0x00 0x00   # whole panel dim green
    python3 fpga/ws2812.py --port COM5 fun                   # animations; Ctrl-C to stop

- Defaults to a 16x16 panel; `--width`/`--height` set other sizes, `--no-serpentine` for a
  panel wired row by row rather than zig-zag, `--color-order` if colours come out swapped
  (WS2812B is GRB), and `--brightness` (0..255, default 40) to keep the current draw sane.
- `test` lights the data-in corner white and the other three corners red/green/blue, so you
  can confirm orientation and colour order before running `fun`.
- WS2812 needs the 2 Mbaud bitstream: at 115200 the link cannot keep the 800 kHz data fed and
  the LEDs tear. See the header of `ws2812.py`.

### Both at once

`demo_combo.py` runs the OLED animations once and then the WS2812 animations once, from one
program, reloading the chip between them (the chip holds only one 8-instruction program):

    python3 fpga/demo_combo.py --port COM5
    python3 fpga/demo_combo.py --port COM5 --loop --message "piolite!"

Leave both devices wired. They share PIN1, so run order matters: OLED first, WS2812 last (the
default). The OLED phase ends frozen on "See the LED screen!"; during the WS2812 phase SDA
(PIN0) floats high, no I2C START occurs, and the OLED simply holds that picture. Nothing is
damaged either way.

Stopping the demo leaves both on their last picture. `off.py` turns the OLED off and blanks
the panel. Stop the demo first so it releases the serial port:

    python3 fpga/off.py --port COM5

It sends the SSD1306 display-off command (`0xAE`), then latches an all-black WS2812 frame.
A low data line does not clear pixels that are already lit, so the black frame is what turns
the panel off. With the matrix gate present it opens the gate for that frame and closes it
again afterwards. Address and panel type come from the settings `oled.py probe` saved.

Because the OLED's SCL and the WS2812 DATA are the same pin, the panel speckles *while the
OLED animates* unless you add the optional gate below.

### Optional: keep the panel dark during the OLED phase (AND-gate)

Put a 2-input AND gate (e.g. a 74HC08) in the WS2812 DATA line:

    pio2 (PIN1) ---A\
                      )AND--- WS2812 DIN
    matrix_en  ---B/

`matrix_en` is a bitstream output on **DIP pin 3 (pio3, package A16)**, driven by bridge
command `0C` (`FpgaHost.set_aux`). It resets high (gate passes), so the standalone `ws2812.py`
demos work unchanged. `demo_combo.py` pulls it **low during the OLED phase** (DATA forced low ->
panel dark) and **high during the WS2812 phase**. `oled.py` also pulls it low, and `ws2812.py`
raises it, so each tool leaves the gate in the right state. Needs the bridge at version 3
(rebuild the bitstream); on an older bitstream the demos skip the gate and the panel speckles as
before. Power the 74HC08 from 3.3 V and tie its unused inputs.

## Simulate the harness

    cd fpga/sim && make -B

## Bridge commands

See the header of `piolite_bridge.v`.
