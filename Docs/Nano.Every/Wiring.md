# Wiring Information

This guide covers the **discrete breadboard**. For the PCB, use the
[A.11 Carrier assembly guide](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md)
for its connectors, conditioning, shunts and supply rails.

The breadboard below gives the Pi control of the GPS UART. Build the Nano with
[the `pps-only` target](Nano_Every_Setup.md#choose-a-build). The Nano validates
PPS and disciplines frequency, while the Pi reads GPS data and runs gpsd and
chrony. For Nano-controlled GNSS, follow the Pi's
[receive-only GPS monitor wiring](../Raspberry.Pi/WIRING.md#nano-owned-gnss-receive-only-monitor)
and use a matching Nano receiver target and saved profile.

## Conceptual Signal Flow

Use a 5 V SN74AHCT125N with an independent gate for each Nano input.

```text
GPS PPS (3.3 V) ──┬── AHCT125 gate 1 → Nano A3 / D17 / PD0
                 └── Pi GPIO17 / physical pin 11 → Linux PPS → chrony
TCXO output → AHCT125 gate 2 → Nano D2 / PA0 / EXTCLK
Photogate blue → AHCT125 gate 3 → Nano D9 / PB0

Nano USB (Serial) ↔ Pi USB data port (OTG host)
GPS TX/RX ↔ Pi GPIO UART (3.3 V logic)
```

## Hardware Components

The documented breadboard uses a Nano Every, an Adafruit PA1616D GPS breakout,
an OPB912W55Z photogate, a 16 MHz ECS-TXO-5032-160-TR TCXO, and one
SN74AHCT125N. The Pi guide includes the [quad-buffer pin schedule](../Raspberry.Pi/WIRING.md#preferred-quad-buffer-pin-schedule-pps-clock-and-photogate)
and single-gate alternatives.

## Wiring

Share ground between the Nano, Pi, receiver and buffers. Use a Micro-USB data
cable and 115200 baud for Nano capture and commands. Point Pi acquisition at
the Nano's USB device and reserve `/dev/serial0` for gpsd. Leave the Nano's
D0/RX1 and D1/TX1 disconnected from the Pi. For USB recording on a laptop,
use the [capture tool](../../tools/README.md).

The [Pi wiring schedule](../Raspberry.Pi/WIRING.md) gives the power rails,
physical header pins, buffer enables and decoupling. Apply the
[timekeeping setup](../Raspberry.Pi/TIMEKEEPING.md) for Pi GPS/PPS UTC.

## TCXO level conversion

Power the specified 16 MHz TCXO at 3.3 V. Route its output through a 5 V AHCT
gate to D2; the TCXO's guaranteed HIGH is below the Nano's guaranteed threshold
at 5 V. The normal firmware needs this clock at boot. If your bench setup has
no external 16 MHz clock on D2/PA0, use the
[internal-clock bench build](../Development/Development_and_Validation.md#custom-arduino-cli-build).

See the [TCXO wiring schedule](../Raspberry.Pi/WIRING.md#tcxo-33-v-oscillator-through-a-5-v-clock-buffer)
for oscillator pads, buffer pinouts and layout checks.

## GPS PPS level correction

Route the breakout's 3.3 V PPS through a non-inverting 5 V AHCT gate to Nano
A3. The Nano's guaranteed HIGH threshold at 5 V is 3.5 V. Branch the original
3.3 V signal to Pi GPIO17 (physical pin 11) **before** the buffer. Keep the
buffer's 5 V output off all Pi inputs.

See the [PPS pin schedules](../Raspberry.Pi/WIRING.md#correct-the-pps-input-level)
and the [shared PPS arrangement](../Raspberry.Pi/WIRING.md#shared-pps-for-pi-utc-and-nano-capture).

## Confirmed photogate supply and interface

The OPB912W55Z uses a separate emitter and detector. Power the detector from
regulated capture-side 5 V. Its inverted TTL totem-pole output is high when
blocked. Buffer the blue lead through AHCT125 gate 3 (pins 9 and 8) before
Nano D9. Use `opticalBlockedHigh=1` for this sensor and non-inverting path.
Check the [manufacturer datasheet](https://www.ttelectronics.com/TTElectronics/media/ProductFiles/Datasheet/OPB900-913.pdf)
when identifying the leads.

| Lead / pin | Function            | Connection                                       |
| ---------- | ------------------- | ------------------------------------------------ |
| White / 3  | Detector VCC        | Regulated capture-side 5 V                       |
| Green / 5  | Detector ground     | Common ground                                    |
| Blue / 4   | Inverted TTL output | AHCT125 pin 9 input; pin 8 output to Nano D9/PB0 |
| Red / 1    | LED anode           | Current-limited emitter supply                   |
| Black / 2  | LED cathode         | Emitter circuit return, normally ground          |

Keep the emitter's current limiter in series with the red lead. The 145.5 Ω
measured on the fitted instrument on 28 September 2026 records that installation.
Use the [Pi photogate wiring](../Raspberry.Pi/WIRING.md#confirmed-opb912w55z-photogate)
for component limits and emitter details.
