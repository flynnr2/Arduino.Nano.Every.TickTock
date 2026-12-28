# Raspberry Pi Zero 2 W wiring schedule

USB is the only connection between the Pi and Nano required for capture. Start
with the [USB connection](#usb-between-nano-every-and-pi). If fitted, wire the
[OLED and environmental sensors](#environmental-sensors-and-oled) or
[SEN0405 accelerometer](#optional-case-motion).
Use the GNSS wiring for your capture hardware if you also want GNSS to set Pi UTC.
The [OS device setup](#raspberry-pi-os-configuration) covers I²C-1 and optional GNSS time.

## USB between Nano Every and Pi

Connect the Nano to the Pi Zero 2 W port labelled **USB**. Power the Pi
through **PWR IN**.

```text
5 V supply → Pi PWR IN
Pi USB → micro-USB OTG host adapter → USB-A to micro-USB DATA cable → Nano USB
```

Use an OTG host adapter and a data cable. Leave the Pi in normal USB host mode.
The Nano's onboard USB-to-serial bridge handles the electrical interface.
Leave Nano **D0/RX1 and D1/TX1 unconnected to the Pi**. If upgrading a setup
with a GPIO UART translator, remove those connections. Pi pins 8 and 10 are
available for the GNSS receiver.
See the [Nano Every schematic](https://docs.arduino.cc/resources/schematics/ABX00028-schematics.pdf)
and [Arduino serial mapping](https://github.com/arduino/ArduinoCore-megaavr/blob/master/variants/nona4809/pins_arduino.h).

The USB cable also carries ground and nominal 5 V. Follow the carrier's power
instructions if fitted. The Nano remains a **5 V board**, including its capture
inputs, and its 3.3 V pin is a regulator output. The 16 MHz capture clock
requires at least 4.5 V at the ATmega4809.
[Processor speed grades, p. 5](https://ww1.microchip.com/downloads/en/DeviceDoc/ATmega4808-09-DataSheet-DS40002173C.pdf)

### Nano acquisition device and firmware

- Keep **both** `DATA_SERIAL` and `CMD_SERIAL` set to `Serial`, consistently
  across all compilation units. These are the current USB defaults in
  [SerialParser.h](../../Nano.Every/src/SerialParser.h).
- Keep the Nano protocol baud setting at **115200**. Connect the cable and
  identify its device with `ls -l /dev/serial/by-id/`; it will normally appear
  as `/dev/ttyACM0`, but that number can change. Use the observed by-id path
  for installation. If it is missing, check the OTG adapter and data cable.
  If ModemManager is installed and probing the Nano, disable it on this
  dedicated Pi with `sudo systemctl disable --now ModemManager.service`.
- Set `serial_port` to that **Nano USB** path for `pendulum-raw`. Reserve `/dev/serial0` for the GNSS receiver if fitted.
- Check that opening/reopening USB serial and rebooting the Pi do not reset
  the Nano unexpectedly. Avoid bootloader-touch operations during recording.
  Capture timestamps remain Nano-generated; USB arrival time is diagnostic only.

## Choose the capture wiring

- **A.11 Carrier with Nano-owned GNSS UART.** Use the
  [assembly guide](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md) for power,
  input conditioning, connectors and shunts. The carrier conditions the Nano
  inputs. If the Pi needs GNSS time, use its
  [receive-only monitor](#nano-owned-gnss-receive-only-monitor).
- **Discrete breadboard with Pi-owned GNSS UART.** Use the buffer and pin
  schedules below. Build the Nano with `--gnss-target pps-only` so it captures
  PPS and optical edges while the Pi owns the GNSS UART.
  [Build and flash](../Nano.Every/Nano_Every_Quick_Start.md)

Pi header numbers below are physical positions. Identify pin 1 on the
[40-pin header diagram](https://www.raspberrypi.com/documentation/computers/images/GPIO-Pinout-Diagram-2.png)
and wire with power off.

## Selected signal and supply arrangement

For the breadboard, use one 5 V **SN74AHCT125N** (14-pin PDIP) with a separate
non-inverting channel for PPS, TCXO and photogate. A single-gate SN74AHCT1G125 is
an alternative per channel. Keep the existing LED current-limiting circuit
separate from the photogate's blue detector output.

- Connect the Nano to the Pi's **USB** data port through an OTG host adapter.
- Connect GPS TX to Pi RX (pin 10) and GPS RX to Pi TX (pin 8) for this Pi-owned
  arrangement. Share ground.
- Branch raw 3.3 V GPS PPS to Pi GPIO17 (pin 11) and to the buffer. The translated
  5 V PPS goes only to Nano A3 / D17.
- Use independent buffer channels for the 3.3 V TCXO to Nano D2 / PA0 and for
  the blue photogate output to Nano D9 / PB0.

### Preferred quad-buffer pin schedule: PPS, clock and photogate

**All pin numbers in this table belong to the SN74AHCT125N IC**, except where
explicitly labelled as Nano pins or TCXO pads. Identify pin 1 from the package
notch/dot and the [datasheet top view](https://www.ti.com/lit/ds/symlink/sn74ahct125.pdf), p. 3.

| Circuit            | Buffer input connection | Buffer output connection         | Enable / other connection                                   |
| ------------------ | ----------------------- | -------------------------------- | ----------------------------------------------------------- |
| GPS PPS, gate 1    | GPS PPS → pin 2 (1A)    | Pin 3 (1Y) → Nano A3 / D17 / PD0 | Pin 1 (/1OE) → GND                                          |
| TCXO clock, gate 2 | TCXO pad 3 → pin 5 (2A) | Pin 6 (2Y) → Nano D2 / PA0       | Pin 4 (/2OE) → GND                                          |
| Photogate, gate 3  | Blue lead → pin 9 (3A)  | Pin 8 (3Y) → Nano D9 / PB0       | Pin 10 (/3OE) → GND                                         |
| Unused gate 4      | Pin 12 (4A) → GND       | Pin 11 (4Y) unconnected          | Pin 13 (/4OE) → 5 V                                         |
| IC power           | —                       | —                                | Pin 14 (VCC) → Nano/capture 5 V; pin 7 → common GND         |
| IC bypass          | —                       | —                                | 100 nF ceramic capacitor between pins 14 and 7, close to IC |

Keep all three signal paths separate. Remove any direct source-to-Nano bypass
wires when inserting the buffer; never join buffer outputs. Ground is common
between the Nano, Pi, GPS, oscillator, detector and buffer. The 5 V buffer
outputs go only to the Nano, not Pi GPIO.

The AHCT125 restores suitable logic levels and provides driven output edges.
**It is not a Schmitt-trigger input or a debounce/noise filter.** Its inputs
still need valid levels and sufficiently fast transitions (specified maximum
20 ns/V input transition time in the [operating conditions](https://www.ti.com/lit/ds/symlink/sn74ahct125.pdf),
p. 5). Check the source and Nano-side waveforms, particularly on the 16 MHz
clock and photogate, rather than assuming the buffer removes all noise.
Use short wiring, nearby ground returns and the supply bypass capacitor.

## Voltage audit and rail schedule

**Use a mixed 5 V / 3.3 V system.** The Pi takes 5 V power but its GPIO is 3.3 V;
the Nano Every remains a 5 V capture board. The OLED and environmental breakouts
can run from the Pi's 3.3 V rail. Do not lower the Nano supply to 3.3 V to avoid
translation, or connect the Pi GPIO to 5 V merely because the Pi itself takes 5 V.

The manufacturer references identify the following devices. Match the markings on your
actual boards before applying the breakout-specific connections. Page numbers
below are PDF page numbers, counted from the first page.

| Component                                      | Documented supply                             | Rail to use here                   | Signal-level consequence                                 |
| ---------------------------------------------- | --------------------------------------------- | ---------------------------------- | -------------------------------------------------------- |
| Pi Zero 2 W                                    | 5 V power input; 3.3 V GPIO                   | 5 V to PWR IN                      | UART and shared I²C bus remain 3.3 V                     |
| Nano Every                                     | 5 V board                                     | USB cable from Pi                  | Main processor/GPIO remain nominally 5 V                 |
| Adafruit OLED product 938                      | 3 V or 5 V breakout, regulator/level shifting | Pi 3.3 V → VIN                     | Use 3.3 V I²C; 3Vo is an output                          |
| Adafruit BMP280 breakout                       | VIN 3–5 V, regulator/level shifting           | Pi 3.3 V → VIN                     | SDA = SDI; SCL = SCK; 3Vo is an output                   |
| Adafruit SHT41 product 5776, if fitted         | Breakout 3.3–5 V                              | Pi 3.3 V → VIN                     | 3.3 V I²C; exact installed breakout unconfirmed          |
| Adafruit Ultimate GPS breakout                 | VIN 3–5 V                                     | Clean capture-side 5 V → VIN       | PPS and TX remain 3.3 V outputs                          |
| OPB912W55Z (confirmed)                         | Detector VCC 4.5–16 V                         | Capture-side regulated 5 V         | TTL inverted totem-pole output; condition for Nano input |
| ECS-TXO-5032-160-TR, if fitted                 | 3.3 V ±5%                                     | Capture-side regulated 3.3 V       | HCMOS clock needs 3.3 V → 5 V conditioning               |
| SN74AHCT125 / SN74AHCT1G125 toward Nano inputs | VCC 4.5–5.5 V; VIH minimum 2 V                | Capture-side 5 V → VCC             | Accepts 3.3 V / TTL input, produces 5 V output           |
| AD5693R breakout, if retained separately       | VIN 3–5 V                                     | Depends on required analogue range | Not used by this Pi application; see note below          |

Sources and distinctions:

- [OLED product 938 page](https://www.adafruit.com/product/938):
  SSD1306, regulator and level shifting; the 2019 revision has auto-reset and
  defaults to I²C. Older boards may need interface jumpers and reset wiring.
- [BMP280 breakout guide](https://cdn-learn.adafruit.com/downloads/pdf/adafruit-bmp280-barometric-pressure-plus-temperature-sensor-breakout.pdf),
  pp. 6–7 and 19: connect Pi 3V3 to **VIN**, not the regulator output `3Vo`.
- [SHT41 breakout manufacturer page](https://www.adafruit.com/product/5776):
  the Adafruit breakout supports 3.3–5 V. The **bare SHT4x chip** has a
  1.08–3.6 V supply range ([Sensirion datasheet](https://cdn-shop.adafruit.com/product-files/5776/Datasheet_SHT4x.pdf),
  p. 9); breakout input ratings do not apply to a bare chip.
- [GPS breakout guide](https://cdn-learn.adafruit.com/downloads/pdf/adafruit-ultimate-gps.pdf), pp. 6 and
  11–13: the board accepts 3–5 V on VIN, but its PPS remains 3.3 V. Its `3.3V`
  pin is a regulator **output**. These are breakout ratings, not permission to
  power a bare PA1616D/other GPS module at 5 V.
- [IR sensor datasheet](https://www.ttelectronics.com/TTElectronics/media/ProductFiles/Datasheet/OPB900-913.pdf), pp. 1–3:
  OPB912 is the inverted totem-pole option, and its detector requires at least
  4.5 V. The emitter is a separate LED and needs its existing correctly sized
  series resistor/current driver; do not put 5 V directly across it. The fitted
  **OPB912W55Z** is confirmed; the older OPB718Z reference has been corrected in
  [the capture wiring guide](../Nano.Every/Wiring.md).
- [ECS oscillator specification](https://ecsxtal.com/store/pdf/ECS-TXO-5032.pdf),
  p. 1: the documented TCXO uses 3.3 V. Keep its supply on the capture side so
  an ordinary Pi reboot does not interrupt the clock. With USB-powered capture,
  removing Pi power also removes capture power.
- [SN74AHCT125 datasheet](https://www.ti.com/lit/ds/symlink/sn74ahct125.pdf), pp. 3–6, and
  [SN74AHCT1G125 datasheet](https://www.ti.com/lit/ds/symlink/sn74ahct1g125.pdf), pp. 3–5: a suitable family for the 3.3 V → 5 V direction. Check the actual
  package pinout, output enable, unused inputs, decoupling and power-off behaviour;
  this is a directional buffer, not a bidirectional I²C translator.
- [Nano Every datasheet](https://docs.arduino.cc/resources/datasheets/ABX00028-datasheet.pdf),
  pp. 4–6, describes the board's 5 V domain and separate 3.3 V circuitry.
  [Pi power guidance](https://www.raspberrypi.com/documentation/computers/getting-started.html#power-supply)
  recommends a 5 V, 2.5 A supply for Zero models.
- [AD5693R breakout guide](https://cdn-learn.adafruit.com/downloads/pdf/adafruit-ad5693r-16-bit-dac-breakout-board.pdf),
  pp. 4–5 and 8: 3.3 V operation is possible but cannot deliver a 5 V analogue
  output range. If it remains powered at 5 V, do not connect its I²C pull-ups
  directly to the Pi. The Pi receiver does not currently control this DAC.

USB handles communication between the Nano and Pi without external UART level
converters. **GPS PPS, TCXO and TTL photogate inputs to the Nano still need
appropriate conditioning.** GPS UART signals to the Pi remain 3.3 V even when
the GPS breakout is powered at 5 V. No Nano D0/D1 connection to the Pi is used.

Keep the Pi's 3.3 V regulator output separate from the Nano/GPS regulator
outputs. Sharing ground is required; joining independent regulator outputs is
not. A common upstream 5 V supply is possible with a designed power distribution
and sufficient current capacity, but separate supplies must not be paralleled.

### Confirmed OPB912W55Z photogate

The resistors already fitted in the **red lead** are confirmed to limit
infrared LED current. Their measured resistance is **145.5 Ω**, reported
28 September 2026; this is the fitted resistance, not a nominal replacement-part
value. Retain that working emitter circuit. They are separate
from the detector's 5 V supply and do not raise the blue output's logic level.
In the revised wiring, blue connects through **quad-buffer gate 3** before D9.

The manufacturer lead schedule (local IR datasheet p. 2) is:

| Lead / manufacturer pin | Function                       | Connection                                                      |
| ----------------------- | ------------------------------ | --------------------------------------------------------------- |
| White / 3               | Detector VCC                   | Capture-side regulated 5 V                                      |
| Green / 5               | Detector GND                   | Capture-side common ground                                      |
| Blue / 4                | Inverted TTL totem-pole output | AHCT125 pin 9 (3A); pin 8 (3Y) → Nano D9 / PB0                  |
| Red / 1                 | Infrared LED anode             | Existing LED supply through confirmed red-lead series resistors |
| Black / 2               | Infrared LED cathode           | LED circuit return; normally common ground                      |

Unblocked light drives the output **low**; blocking the light drives it **high**.
This is a driven totem-pole output, not an open-collector output needing a
pull-up to create a high level. Do not add a 3.3 V pull-up as a substitute for
proper conditioning.

The detector supply is separate from the LED: the latter has a 40 mA absolute
maximum, a 1.0–1.7 V forward drop at 20 mA, and a maximum positive-going optical
switching threshold specified at 20 mA (p. 3). Retain a verified current-limited
emitter circuit; choose its resistor/current driver using actual rail tolerance,
LED drop, required switching current and power dissipation. Never connect the
red/black emitter pair directly across 5 V.

The photogate's high output is specified as low as `VCC − 2.1 V` under the stated
load, while the [ATmega4809 I/O specification](https://ww1.microchip.com/downloads/en/DeviceDoc/ATmega4808-09-DataSheet-DS40002173C.pdf)
(p. 470, table 32-17) requires `VIH ≥ 0.7 × VDD`: 3.5 V at a 5 V Nano supply.
Thus a direct connection is **not guaranteed by the published limits**, even if
it works on a particular lightly loaded unit. Retain or add a non-inverting
**5 V SN74AHCT125 TTL-input buffer** (or equivalent with verified input/output
limits) between blue/output and D9. Its 2 V high-input threshold is suitable for
the photogate's TTL output, and its output reaches the Nano's 5 V domain.
Confirm actual buffer package, enables and decoupling; do not assume the
SN74LVC1G17 is an interchangeable part for this direction.

<a id="a8-receive-only-gps-monitor-variant"></a>

## Nano-owned GNSS receive-only monitor

On the A.11 Carrier, J2 exposes raw GNSS PPS and receiver TX for monitoring. Use
the [A.11 assembly guide](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md)
for connector, power and shunt details.

- Share ground. Connect the verified 3.3 V GNSS TX signal to Pi RX (GPIO15,
  pin 10) and raw GNSS PPS to Pi GPIO17 (pin 11).
- Leave Pi TX (GPIO14, pin 8) and monitor power disconnected. The Nano alone
  drives receiver RX through the carrier's conditioned `Serial1` path.
- The Pi's PPS branch remains on raw GNSS PPS when the Nano selects external
  PPS. Select the Nano source with the A.11 shunts JP12 and JP13.
- Connect the Nano to the Pi separately over USB. Run gpsd in receive-only
  mode (`-n -b`) on the GPS UART at the receiver baud shown by Nano
  `reference status`. The Nano's USB connection remains at 115200 baud.

Follow the [timekeeping procedure](TIMEKEEPING.md#nano-owned-gnss-receiver)
and [receive-only acceptance checks](HARDWARE_TESTS.md#receive-only-gnss-monitor-acceptance).

## GPS: serial to Pi, PPS to both boards

These connections apply to the documented **Adafruit Ultimate GPS breakout**.
The selected supply remains a clean capture-side **5 V to VIN**. A clean 3.3 V
supply to VIN is also supported, but changing supply is unnecessary: TX and PPS
are already 3.3 V signals, and RX accepts the Pi's 3.3 V TX.
The breakout's **3.3V pin is an output; leave it unconnected here**.
See [Adafruit's pin specifications](https://learn.adafruit.com/adafruit-ultimate-gps/pinouts).

| GPS pin | Destination                                                                                             |
| ------- | ------------------------------------------------------------------------------------------------------- |
| VIN     | Clean capture-side 5 V rail; 3.3 V to VIN is an allowed alternative                                     |
| GND     | Common ground: Nano GND, PPS buffer GND and Pi physical pin 6                                           |
| TX      | Pi physical pin 10, GPIO15 / RXD                                                                        |
| RX      | Pi physical pin 8, GPIO14 / TXD                                                                         |
| PPS     | Branch to Pi physical pin 11 / GPIO17 AND AHCT gate 1 input (IC pin 2); IC pin 3 output → Nano A3 / D17 |
| 3.3V    | No connection; onboard regulator output                                                                 |

GPS TX crosses to Pi RX, and Pi TX crosses to GPS RX. No external level
converter is needed on these two lines for this breakout. Do not join GPS TX
to Nano TX. Start the GPS reader at its configured baud rate, **9600 by default**;
that is independent of the Nano's 115200-baud USB stream. The gpsd service will be the sole GPS UART owner; application GPS data should
come from gpsd, not a second serial reader. Disable the serial login console
as described below.

### Shared PPS for Pi UTC and Nano capture

```text
GPS PPS (3.3 V) ──┬── Pi GPIO17 / physical pin 11 → Linux PPS → chrony
                 └── AHCT125 pin 2 → pin 3 (5 V) → Nano A3 / D17
GPS TX/RX ─────────── Pi UART → gpsd → UTC date/second for chrony
```

Take both branches from the GPS output **before** level conversion. Keep the
branches short and share ground; check the rising edge at both receiving pins
with both inputs connected. GPIO17 is dedicated to PPS and does not conflict
with the UART or the shared I²C bus in this schedule. No fourth AHCT gate is
needed for the Pi branch. Never feed Pi GPIO from the 5 V buffer output.

The Pi uses NMEA for the UTC second and the kernel PPS timestamp for its
boundary. Nano USB report arrival is a separate receipt coordinate.
[Pi UTC, fallback and holdover](TIMEKEEPING.md) ·
[Nano capture build and PPS-only setting](../Nano.Every/Nano_Every_Quick_Start.md#check-the-hardware)

### Correct the PPS input level

The GPS PPS output is nominally **3.3 V**, whether VIN is 3.3 V or 5 V. The
ATmega4809 guarantees a HIGH only at **0.7 × VDD**, or **3.5 V at VDD = 5 V**
([table 32-17, p. 470](https://ww1.microchip.com/downloads/en/DeviceDoc/ATmega4808-09-DataSheet-DS40002173C.pdf)).
The existing direct connection can work, as observed, but does not meet the
guaranteed HIGH-level margin at nominal 5 V. This is a logic-reliability issue,
not an overvoltage issue or evidence that earlier measurements are invalid.

Replace the direct GPS PPS-to-Nano wire with **either SN74AHCT1G125 or
SN74AHCT125, powered from the Nano's 5 V rail**. Both are non-inverting, accept
HIGH from 2.0 V upwards, and output a 5 V-domain pulse. Their specified supply
range is 4.5–5.5 V; do not power them from 3.3 V for this purpose. Use **one**
buffer stage and preserve rising-edge polarity.

| Part          | PPS suitability                         | Practical choice                                                                      |
| ------------- | --------------------------------------- | ------------------------------------------------------------------------------------- |
| SN74AHCT1G125 | Yes, powered at 5 V                     | Single gate; small surface-mount package or suitable breakout                         |
| SN74AHCT125   | Yes, powered at 5 V                     | Four gates; N/PDIP version convenient for breadboard wiring                           |
| SN74LVC1G17   | Not the preferred 3.3 V-to-5 V solution | At 3.3 V its output stays 3.3 V; at 5 V its input lacks the AHCT 2.0 V HIGH guarantee |

The [single-gate datasheet](https://www.ti.com/lit/ds/symlink/sn74ahct1g125.pdf), pp. 3–5,
and [quad-gate datasheet](https://www.ti.com/lit/ds/symlink/sn74ahct125.pdf), pp. 3–6,
confirm the AHCT pinouts and levels. The
[LVC Schmitt-buffer datasheet](https://www.ti.com/lit/ds/symlink/sn74lvc1g17.pdf), pp. 5–6,
specifies supply-dependent switching thresholds, reaching a maximum rising
threshold of 3.33 V at 5.5 V supply. It may work in some 5 V arrangements, but
is not an interchangeable TTL-input substitute here. Powering it at 3.3 V
would leave the original Nano input-level issue unresolved.

#### Option A: SN74AHCT1G125, single gate

The following IC pin numbers apply to the **5-pin DBV, DCK and DRL packages**
in the local datasheet. Confirm package orientation; on a breakout, use its
labelled signals rather than assuming header positions equal IC pin numbers.

| Buffer pin | Function               | Connection                               |
| ---------- | ---------------------- | ---------------------------------------- |
| 5          | VCC                    | Nano/capture 5 V rail                    |
| 3          | GND                    | Common ground                            |
| 1          | /OE, active-low enable | GND, enabling the buffer                 |
| 2          | A input                | GPS PPS                                  |
| 4          | Y output               | Nano A3 / D17 / PD0                      |
| 5 to 3     | Supply bypass          | 100 nF ceramic capacitor close to the IC |

#### Option B: SN74AHCT125N, one gate of four

This example uses gate 1 of an **SN74AHCT125N, 14-pin PDIP, viewed from the
top**; identify the notch/pin 1. This is the preferred assignment: gate 1 for
PPS, gate 2 for clock, gate 3 for photogate, as in the combined schedule above. **Its pin numbering differs from the single-gate
part above.**

| Buffer pin | Function                | Connection                               |
| ---------- | ----------------------- | ---------------------------------------- |
| 14         | VCC                     | Nano/capture 5 V rail                    |
| 7          | GND                     | Common ground                            |
| 1          | /1OE, active-low enable | GND, enabling gate 1                     |
| 2          | 1A input                | GPS PPS                                  |
| 3          | 1Y output               | Nano A3 / D17 / PD0                      |
| 14 to 7    | Supply bypass           | 100 nF ceramic capacitor close to the IC |

For unused gates only, hold their enable inputs high, tie their data inputs to
ground, and leave outputs disconnected. Gates used for other signals retain
their own connections.

For either option, keep the buffer and Nano on the same supply; its 5 V
output must never connect to Pi GPIO. Keep PPS wiring short and verify its
waveform at the Nano during bring-up. The buffer adds propagation delay; retain
it consistently in the measurement path and account for it if absolute PPS
phase becomes a measurement requirement.

The Nano's IR input remains **D9 / PB0**, and its external clock remains
**D2 / PA0**. GPS serial monitoring on the Pi does not replace Nano hardware
PPS capture, and serial sentence arrival is not a precision PPS timestamp.

## TCXO: 3.3 V oscillator through a 5 V clock buffer

**The ECS-TXO-5032-160-TR also requires level conversion for guaranteed
operation with the 5 V Nano. Do not connect its output directly to D2/PA0.**
Keep the oscillator itself at **3.3 V** and use a **non-inverting
SN74AHCT1G125 or a separate SN74AHCT125 channel powered at 5 V**.

The [ECS specification](https://ecsxtal.com/store/pdf/ECS-TXO-5032.pdf), pp. 1–2,
identifies `160` as 16.000 MHz and specifies a 3.135–3.465 V supply. Its minimum
HIGH output is 0.8 × VDD: 2.64 V at nominal 3.3 V, or about 2.51 V at the lowest
specified supply. This meets the AHCT's 2.0 V HIGH requirement but does not
meet the Nano's 3.5 V guaranteed HIGH at a 5 V supply. The AHCT buffer is fast
enough for 16 MHz with appropriate loading and wiring; see the
[single-gate switching specifications](https://www.ti.com/lit/ds/symlink/sn74ahct1g125.pdf), p. 6.

```text
Capture-side 3.3 V → TCXO VDD
TCXO output → AHCT input A → AHCT output Y → Nano D2 / PA0 / EXTCLK
Capture-side 5 V → AHCT VCC
Common ground → TCXO GND, AHCT GND, AHCT /OE and Nano GND
```

### Oscillator connections

These are **oscillator package pad numbers**, not Pi header positions. Identify
pad 1 and the viewing orientation using the ECS package drawing; do not mirror
the bottom view when wiring a breakout. This is the **TXO** part, not the
voltage-controlled **VTXO** variant.

| TCXO pad | Function            | Connection                                       |
| -------- | ------------------- | ------------------------------------------------ |
| 1        | N/C on ECS-TXO      | Leave unconnected                                |
| 2        | GND                 | Common capture ground                            |
| 3        | Clock output        | Dedicated AHCT clock-channel input A             |
| 4        | VDD                 | Regulated capture-side 3.3 V; never 5 V          |
| 4 to 2   | Local supply bypass | 100 nF ceramic capacitor close to the oscillator |

### Option A: a separate SN74AHCT1G125 for the clock

Use a **second IC** if PPS already uses an SN74AHCT1G125. For its 5-pin
DBV/DCK/DRL packages, wire the following; use signal labels if a breakout has
different header numbering.

| Clock buffer pin | Function      | Connection                                   |
| ---------------- | ------------- | -------------------------------------------- |
| 5                | VCC           | Nano/capture 5 V rail                        |
| 3                | GND           | Common capture ground                        |
| 1                | /OE           | GND, permanently enabling the clock buffer   |
| 2                | A input       | TCXO pad 3, clock output                     |
| 4                | Y output      | Nano D2 / PA0 / EXTCLK                       |
| 5 to 3           | Supply bypass | 100 nF ceramic capacitor close to the buffer |

### Preferred option: one SN74AHCT125N shared by all three inputs

Use the [combined quad-buffer schedule](#preferred-quad-buffer-pin-schedule-pps-clock-and-photogate)
above: **gate 1 for PPS, gate 2 for TCXO, gate 3 for photogate**. For the clock,
TCXO pad 3 goes to buffer pin 5 (2A), buffer pin 6 (2Y) goes to Nano D2/PA0,
and buffer pin 4 (/2OE) goes to ground. Pins 14 and 7 supply the IC at 5 V
with the local 100 nF bypass capacitor. Gate 4 is disabled and terminated as
shown in that schedule. Each signal gets a separate channel; no inputs or
outputs are combined.

### Clock layout and startup checks

Keep the oscillator-to-buffer and buffer-to-Nano connections short, with nearby
ground returns. The TCXO is specified for a **15 pF load**; allow for buffer
input, wiring and probe capacitance rather than attaching a long cable or a
heavy probe directly to its output. Check clock amplitude and edges at Nano D2
with a suitable low-capacitance probe during bring-up.

Power the clock buffer from the same rail as the Nano and derive the TCXO's
3.3 V from the capture-side supply. The clock must be running when firmware
switches to EXTCLK; do not gate it with Pi GPIO or wait for Pi software to enable
it. For this oscillator, build with **F_CPU = MAIN_CLOCK_HZ = 16000000** and
**USE_EXTCLK_MAIN=1**. The buffer changes signal voltage, not clock frequency.
A Pi software reboot should leave the capture power/clock intact; removal of
the shared USB power stops this USB-powered capture assembly.

<a id="environmental-sensors-and-oled"></a>

## Environmental sensors and OLED: shared hardware I²C bus 1

All three peripherals share **GPIO2/SDA (physical pin 3)** and **GPIO3/SCL
(physical pin 5)** on `/dev/i2c-1`. Set both `sensor_bus` and `oled_bus` to `1`;
these are the software defaults. Their addresses are distinct: BMP280 at
`0x77`, SHT4x/SHT41 at `0x44`, and SSD1306 OLED at `0x3D`. BMP280 `0x76` and
OLED `0x3C` are configurable.

The documented Adafruit BMP280 uses **VIN = 3.3 V**, **SDI = SDA** and
**SCK = SCL**; leave SDO and CS disconnected for its default I²C arrangement.
The SHT41 connection assumes the Adafruit breakout described above; confirm
its markings. Keep the sensors away from Pi heat and airflow disturbances.

The OLED is a **128 × 64 SSD1306**. The local product 938 sheet confirms 3.3 V
operation. On its header, **Data is SDA**, **Clk is SCL**, and **VIN is the
power input**; leave `3Vo` unconnected. Confirm your revision is configured
for I²C and has auto-reset.

| Pi physical pin | GPIO / rail | Connect to                                      |
| --------------- | ----------- | ----------------------------------------------- |
| 3               | GPIO2 / SDA | BMP280 SDI / SDA, SHT4x SDA and OLED Data / SDA |
| 5               | GPIO3 / SCL | BMP280 SCK / SCL, SHT4x SCL and OLED Clk / SCL  |
| 1               | 3.3 V       | Both sensor breakout VIN pins                   |
| 9               | GND         | Both sensor breakout grounds                    |
| 17              | 3.3 V       | OLED VIN (not 3Vo)                              |
| 20              | GND         | OLED GND                                        |

Use distribution terminals for the shared SDA, SCL and sensor supply
connections. GPIO2 and GPIO3 already have fixed pull-ups to **3.3 V**;
account for the parallel pull-ups on all three breakouts before adding more.
Follow each breakout's instructions for I²C mode and address selection.
GPIO23 and GPIO24 are no longer used for the OLED.

The sensor and OLED workers remain separate processes with independent retries,
but a stuck bus can stop sensor readings, display updates and any motion
logger sharing that bus. Serial capture and logging remain independent of
I²C. General electrical guidance is in the
[official GPIO documentation](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#gpio-and-the-40-pin-header).

Use one fixed **400 kHz** clock for the shared bus; never switch speeds between
OLED and sensor transactions. All three devices support fast-mode I²C. If
commissioning shows errors, select **100 kHz for the entire bus** and reboot.
See [bus recovery and speed](I2C_RECOVERY.md) for device specifications,
recovery limits and hardware acceptance.

## Optional case motion

With power off, connect the SEN0405 to **one** bus.

- **Shared I²C-1** (default) — use GPIO2/3 with the environmental sensors
  and OLED. Leave `motion_bus` at `1`.
- **Dedicated I²C-0** — if the HAT ID pins and camera interface are free,
  follow the [motion wiring and boot settings](MOTION_LOGGER.md) and set
  `motion_bus` to `0`. The helper monitors this bus by default.
  [Automatic clearing](I2C_RECOVERY.md#dedicated-motion-recovery) requires
  separate commissioning.

Check [motion samples](MOTION_LOGGER.md#continuous-recordings) after startup.

## Raspberry Pi OS configuration

For I²C-1 and optional Pi GNSS time, use `/boot/firmware/config.txt` on
Bookworm and newer or `/boot/config.txt` on older releases. Add the settings
for the hardware you are using in an applicable `[all]` section and remove
conflicting entries. Reboot after boot configuration changes, then check
the device paths below.
[Official overlay reference](https://github.com/raspberrypi/firmware/blob/master/boot/overlays/README)

### I²C for the OLED and environmental sensors

Enable the shared hardware bus when using environmental sensors, motion or an
OLED. Leave it off on a receiver with all three peripheral services disabled.

1. Enable I²C in `sudo raspi-config` → Interface Options → I²C, or add
   `dtparam=i2c_arm=on` to `config.txt`. For attached peripherals, add
   `dtparam=i2c_arm_baudrate=400000` for one fixed 400 kHz bus speed. Use
   `100000` for the entire bus if commissioning requires the fallback.
2. For manual setup, load the userspace driver at boot.

   ```sh
   echo i2c-dev | sudo tee /etc/modules-load.d/pendulum-i2c.conf
   ```

3. If fitting peripherals, use the [shared bus wiring](#environmental-sensors-and-oled).
   When moving an older OLED to bus 1, remove its `dtoverlay=i2c-gpio,bus=3,...`
   boot entry and set both `sensor_bus` and `oled_bus` to `1` in existing
   application configuration.
4. After reboot, check `ls -l /dev/i2c-1`. If the device is missing, use
   `sudo modprobe i2c-dev` and check the boot setting. Verify attached devices
   with the [peripheral discovery checks](HARDWARE_TESTS.md#2-os-and-peripheral-discovery).

### UART and PPS for Pi GNSS time

1. Run `sudo raspi-config` → Interface Options → Serial Port. Answer **No** to a
   login shell and **Yes** to serial hardware. Include these lines in
   `config.txt`.

   ```ini
   enable_uart=1
   dtoverlay=disable-bt
   dtoverlay=pps-gpio,gpiopin=17
   ```

2. In `cmdline.txt` in the same boot directory, remove serial console entries
   such as `console=serial0,115200` and `console=ttyAMA0,115200`. Keep it on one
   line and retain unrelated entries, including `console=tty1`. Disable the
   serial login units and Bluetooth UART service. Wi-Fi remains available.

   ```sh
   sudo systemctl disable --now hciuart.service
   sudo systemctl disable --now serial-getty@serial0.service serial-getty@ttyAMA0.service
   ```

   A missing-unit message is expected if the corresponding unit is absent.
3. Reboot, then check `readlink -f /dev/serial0` and `ls -l /dev/pps0`.
   On the Zero 2 W this UART normally resolves to `/dev/ttyAMA0`. Its
   serial-getty should be inactive. Follow the
   [fresh-host timekeeping procedure](TIMEKEEPING.md#fresh-host-os-commissioning)
   before activating the receiver application.

The application installer adds its `pendulum` account to `dialout` and `i2c`.
Verify those memberships with `id pendulum` after installation.

## Power and reboots

Power the Pi through **PWR IN** and verify voltage and current margin with the
intended USB load. The breadboard here powers the Nano through its USB data
connection. Use the carrier's documented power path when fitted and keep
independent supply outputs isolated.
[Pi micro-USB supply](https://www.raspberrypi.com/products/micro-usb-power-supply/)

The Nano's capture-side rail supplies the PPS buffer and the existing modest
capture loads, with appropriate regulation for the TCXO, LED current limiting
for the photogate, and clean power for GPS VIN. Check voltage at the loads:
USB cable and board losses reduce the nominal supply, while the Nano at 16 MHz,
AHCT buffer and OPB912 detector require at least 4.5 V. Keep independent 3.3 V
regulator outputs separate. OLED and environmental sensors use the Pi rail.

Use `sudo poweroff` before removing Pi power. An ordinary software reboot is
expected to leave USB power present, but confirm Nano/GPS/clock continuity and
USB-bridge behaviour on the assembled system. Disconnecting the Nano USB cable
or removing the shared supply stops a USB-powered Nano. The Pi can replay receipts already
committed to its inbox. Measurements missed while the Pi is down or the cable
is disconnected cannot be recovered. On reconnect, `pendulum-raw` requests
`emit meta` over USB. Enrichment validates the contract and starts a new
continuity interval without deliberately resetting the Nano.

Complete the [hardware acceptance checks](HARDWARE_TESTS.md) before unattended use.
