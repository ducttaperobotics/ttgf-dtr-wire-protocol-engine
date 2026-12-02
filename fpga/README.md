# piolite on a Digilent Cmod A7

This folder runs the exact top module that goes on the chip (`tt_um_piolite`) on an FPGA,
with a small serial bridge so a PC can act as the host. Nothing here is part of the chip.

**Status.** The first version of the bridge has run on a Cmod A7-35T: blink, the I2C scan
and writes to an SSD1306 display. The second version (commands 08 to 0B in
`piolite_bridge.v`, which `oled.py` needs) and `oled.py` itself have so far only run in
simulation (`fpga/sim`). The SH1106 display profile has not been tried on a real panel.

## Wiring

| Board | Signal |
|---|---|
| USB cable | Power, programming, and the serial port to the PC |
| DIP pin 1 (`pio1`) | PIN0: UART TX or RX, SPI data, I2C SDA |
| DIP pin 2 (`pio2`) | PIN1: WS2812 data, SPI clock, I2C SCL |
| LED1 / LED2 | Follow PIN0 / PIN1 |
| BTN0 | Reset |

The pins are 3.3 V. I2C needs external pull-up resistors. WS2812 strips powered from 5 V
often accept a 3.3 V data signal, but a level shifter is the reliable way.

## Build and load

    vivado -mode batch -source fpga/build.tcl                            # Cmod A7-35T
    vivado -mode batch -source fpga/build.tcl -tclargs xc7a15tcpg236-1   # Cmod A7-15T

This writes `fpga/build/piolite_cmod_a7.bit`. Load it with the Vivado Hardware Manager.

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

## Simulate the harness

    cd fpga/sim && make -B

## Bridge commands

See the header of `piolite_bridge.v`.
