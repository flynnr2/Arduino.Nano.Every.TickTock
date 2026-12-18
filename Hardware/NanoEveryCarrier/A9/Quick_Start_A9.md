# Quick Start Steps — A.9 PCB

Use these steps for an **A.9 Nano Every carrier, OPB912W55Z optical sensor and
GNSS receiver**, recording to a computer over USB. A Raspberry Pi is not needed.
This guide supersedes the earlier A.8 quick-start draft: **do not reuse A.8
jumper settings on A.9**.

For current firmware tools, builds, upload and saved receiver settings, use the
[Nano firmware quick start](../../../Docs/Nano.Every/Nano_Every_Quick_Start.md) and
[full setup guide](../../../Docs/Nano.Every/Nano_Every_Setup.md). This page's power and connector
instructions apply to A.9, not A.11.

**Prototype status:** A.9 is documented as an unbuilt prototype. Before relying
on measurements, complete the first-board acceptance checks in the
[assembly guide](output/pdf/NanoEveryCarrier-Assembly-A9.pdf).
The steps below describe the intended setup, not a physically validated result.

## 1. Gather the parts

- Assembled A.9 carrier and a genuine Arduino Nano Every with headers.
- OPB912W55Z sensor, with its LED resistor arrangement identified.
- GNSS receiver and antenna, with the receiver's supply and signal voltages known.
- Short, numbered five-wire jumper harness for J5; ordinary 2.54 mm connections
  replace A.8's keyed GNSS connector. Support the receiver separately, for example
  on a secured 170-point breadboard.
- Regulated **5 V USB-C supply advertising at least 1.5 A over CC**, and a suitable
  cable. A USB-A adapter/default-current source will not enable the J6 input.
- Short USB Micro-B **data cable** from the Nano to the recording computer.
- Computer with this project downloaded, Arduino software and Python 3.9 or later.

J6 supplies power only. The Nano's Micro-USB connection carries measurements,
commands and firmware uploads, and provides fallback power.

## 2. Fit the Nano and check the board

Disconnect **all power**, including Nano USB, J6, optional J7 and receiver USB,
before inserting modules, changing leads or moving jumpers. Allow supplies to
discharge.

**First power-up of a newly assembled board:** complete the assembly guide's
initial current-limited power tests **with the Nano and receiver removed** before
continuing below. Switch off and discharge again before inserting the Nano.

1. Inspect for solder bridges, loose wire strands and damaged components.
2. Insert the Nano into both A1 socket rows. Point its USB connector towards the
   **USB-end arrow between the rows**. Check that neither row is offset.
3. Support the carrier on insulating spacers or a non-conductive surface.
4. Secure the receiver and antenna cable so cable movement cannot pull out jumpers.

## 3. Set the A.9 jumpers

Read pin numbers from the component side, using the square pad/pin-1 mark.
**Fitted** means a shunt bridges both pins; **open** means they are not bridged.

| Jumper | Standard setup                          | Purpose                                        |
| ------ | --------------------------------------- | ---------------------------------------------- |
| JP1    | Fitted                                  | External power feed to Nano VIN                |
| JP2    | 1–2 for 3.3 V; 2–3 for 5 V              | Select receiver supply; verify its rating      |
| JP3    | Fitted                                  | J3 optical jack tip power                      |
| JP4    | Open                                    | J4 external-reference tip power off            |
| JP5    | Fitted for the installed OPB912         | Optical 10 kΩ pull-up to 5 V                   |
| JP6    | Open                                    | External PPS pull-up off                       |
| JP7    | See LED choice below                    | Bypass or retain onboard LED resistor          |
| JP8    | 1–2 with receiver connected and powered | GNSS UART enabled; 2–3 disables it for service |
| JP9    | 2–3                                     | Buffered PPS into the Nano                     |
| JP10   | 2–3                                     | Selected PPS into the buffer                   |
| JP11   | Open                                    | Raw GNSS PPS pull-down off                     |

**Choose JP2 for the actual receiver board:** 1–2 supplies 3.3 V by default;
2–3 supplies 5 V. Removing the shunt disconnects J5 power. Fit only one shunt and
never bridge all three pins. This selection does not change the nominal 3.3 V
PPS/UART signal levels.

**Choose JP7 for the LED lead:**

- Existing lead with its measured **145.5 Ω series resistor**: fit JP7 and retain
  that resistor.
- Bare LED with no external resistor: remove JP7 to use onboard R3, **150 Ω**.

**Never fit JP7 with a bare LED:** it bypasses the onboard current limiting.

JP9 and JP10 always move together. Keep both at 2–3 for normal operation; direct
mode is a bench comparison, not the standard setup. Keep JP11 unbridged; a spare
shunt may be parked on one pin only.

## 4. Connect the optical sensor to J1

A.9 J1 is normally a **direct wire-entry screw terminal**; no loose mating plug
is required. Confirm the actual assembly if a header was fitted instead.

| J1 pin | OPB912 wire | Function        |
| ------ | ----------- | --------------- |
| 1      | Red         | LED feed        |
| 2      | Black       | LED return      |
| 3      | White       | Detector +5 V   |
| 4      | Blue        | Detector output |
| 5      | Green       | Detector ground |

Verify continuity against the numbered terminals; colours alone are not proof.
Check JP7 before applying power.

Leave **J3 empty** to select the J1 sensor. Position the sensor so the pendulum
flag passes through the beam without touching it. The specified OPB912 is
**HIGH when blocked and LOW when illuminated**. A different sensor polarity needs
matching firmware support; the board does not invert it automatically.

## 5. Prepare the GNSS receiver and check its supply

Verify the receiver's required timing configuration before relying on capture:

- One **positive PPS pulse per second**, preferably **100 ms HIGH**.
- Rising edge marks the second.
- Correct UTC/time-reference settings and receiver-specific timing mode.

Current firmware identifies and configures supported receivers in RAM when a
matching receiver profile is saved on the Nano. Follow the
[receiver setup instructions](../../../Docs/Nano.Every/Nano_Every_Quick_Start.md#6-check-identity-and-select-the-receiver)
and verify readiness after restart. For unsupported receivers or legacy builds,
configure the receiver separately and review compatibility before connection.
The Nano USB port is not a transparent GNSS configuration bridge.

Before connecting the receiver to J5:

1. With everything off, select its required supply with JP2 and put JP8 at 2–3
   to disable the UART while the receiver is absent.
2. Have the carrier's initial power checks completed, then power it from J6 and
   measure **J5 pin 1 relative to pin 2**. Confirm the voltage suits the receiver.
3. Disconnect all power and allow discharge before attaching the harness below.

| J5 pin | Carrier function | Receiver connection               |
| ------ | ---------------- | --------------------------------- |
| 1      | Selected VCC     | Verified 3.3 V or 5 V power input |
| 2      | Ground           | Ground                            |
| 3      | PPS input        | Receiver PPS output               |
| 4      | GNSS TX          | Receiver TX output                |
| 5      | GNSS RX          | Receiver RX input                 |

Map the lead from the receiver's actual pinout; receiver header orders vary.
Keep the harness short, ideally 150–200 mm, with PPS beside ground and away from
the boost inductor. Retain suitable bypass capacitors close to the receiver.
Do not power GNSS from the Nano's 3V3 pin or the TCXO supply.
Allow at most **200 mA for the receiver plus active antenna**, provisionally,
within the whole instrument's power budget. Check receiver startup voltage and
regulator temperature with the actual harness and load.

For normal carrier-powered operation, restore JP8 to **1–2** with power off.
Check that any receiver-board USB-to-UART bridge is isolated before another
controller transmits on that UART; unplugging its USB cable may not disable it.

Leave **J4 empty** to select GNSS PPS. Leave optional monitor **J2 disconnected**.
J2 is read-only: pin 1 ground, pin 2 raw GNSS PPS, pin 3 receiver TX; no power or
configuration-command input is provided.

## 6. Apply power and load the Nano firmware

1. Connect the qualified 5 V USB-C supply to **J6**.
2. Connect the Nano's **Micro-USB** data cable to the computer.
3. Follow the [firmware build and upload guide](../../../Docs/Nano.Every/Nano_Every_Setup.md) if the
   intended firmware is not already installed. Select Nano Every with
   **Registers emulation → None (ATMEGA4809)**. Default source needs the wrapper's
   diagnostic core overlay; ordinary unconfigured IDE Upload is insufficient.
4. Close the Arduino Serial Monitor before starting the recorder.

The carrier has a **16 MHz external oscillator**. Use `USE_EXTCLK_MAIN=1` and
ensure both `F_CPU` and `MAIN_CLOCK_HZ` are **16000000**. The oscillator must be
working before the firmware switches to it. Follow the
[board build instructions](../../../Docs/Development/Development_and_Validation.md#nano-board-build) for
toolchain setup and build details; A.9's power circuit needs no firmware change.

For first-board acceptance, check the loaded capture supply is preferably
**4.75–5.25 V**, the TCXO supply is **3.3 V ±2%**, and the actual receiver supply
stays within its specified range during startup. The AHCT devices require at
least **4.5 V at their supply pins**. Qualify the complete load and check for
overheating, resets, missing/double input edges and supply noise before a long run.

USB-only fallback depends on the computer, cable and load. It does not guarantee
uninterrupted precision capture during loss or transfer of external power.

## 7. Wait for a valid reference and make a trial recording

Allow the receiver to acquire a valid timing solution. Confirm validity through
its own timing/status information: regular PPS pulses alone do not prove a valid
UTC reference. Current firmware qualification also requires a matching saved
receiver profile and successful receiver startup. The PCB itself does not
configure or qualify a receiver.

Start the pendulum and use step 8 to make a short trial recording. Confirm that
both PPS and period records arrive before beginning the main recording in a fresh
folder. Metadata readiness means the recorder understands the stream; it does
not certify reference quality.

## 8. Record to the computer

Open a terminal in the **repository root**, the folder containing `Nano.Every`
and `tools`. Install the capture dependency once:

```bash
python3 -m pip install pyserial
```

Start a recording in a new folder:

```bash
python3 tools/nano_capture.py --out ./my-first-a9-recording
```

On Windows, use `python` instead of `python3`. The recorder uses **115200 baud**
and automatically selects a single confidently identified Nano Every. If it
cannot choose a port, list the ports:

```bash
python3 tools/nano_capture.py --list-ports
```

Then pass the actual listed port with `--port`; for example, on macOS:

```bash
python3 tools/nano_capture.py --port /dev/cu.usbmodem1234 --out ./my-first-a9-recording
```

Replace that example port with your own (`COM5` on Windows or `/dev/ttyACM0` on
Linux are other examples). Wait for metadata readiness. With the pendulum moving
and PPS present, check that these files receive data:

- `PCPS.CSV` — PPS capture records.
- `PCSW.CSV` — period capture records.
- `wire_raw.log` — original received serial data.

Configuration, schema and status files are also saved. Press **Ctrl+C** to stop
and close the files, then review the reported capture/error counts. Check sequence
gaps, resets and Nano drop counters before treating a run as continuous.

Use a **new output folder for every recording**, including the main run after
the trial. Existing capture files are not overwritten. After a USB disconnection,
reconnect and start another recording. See the
[capture tool guide](../../../tools/README.md) for file details and troubleshooting.

## Optional connections and servicing

### J3 optical and J4 external PPS jacks

Both use **tip = optional +5 V output, ring = signal input, sleeve = ground**.
The tip is never a supply input. Connect or remove plugs with all power off.

- A J3 plug replaces the J1 optical signal; a J4 plug replaces GNSS PPS.
- With current GNSS-control firmware, the source reported by software must also
  match the physical input. A.9 lacks A.11's paired source selectors; do not
  assume plugging J4 alone configures current firmware for external-reference
  operation. Review the source-mode wiring/build before that use.
- A dead plugged-in source still overrides the original input. There is no
  automatic fallback to GNSS while J4 remains occupied.
- Keep JP4 open until the external reference's power requirements are verified.
  For separately powered accessories, leave the relevant tip supply off and
  connect signal/ground only.
- JP5 controls the optical pull-up; JP6 controls the external PPS pull-up. Both
  pull up to **5 V**. Leave the relevant pull-up open for a 3.3 V push-pull source
  or its own 3.3 V pull-up unless it is explicitly rated for the added 5 V pull-up.
- Use qualified logic within **0–5.25 V**, LOW ≤0.4 V and HIGH ≥2.2 V under load.
  The jack tips share a provisional **75 mA combined** accessory allowance.

J4 expects positive 1 Hz PPS, initially 50–100 ms HIGH. An MSF/WWVB adapter must
provide a suitably conditioned reference; raw timecode is not automatically PPS.

### Receiver USB servicing or independent power

With all equipment off, **remove JP2** and set **JP8 to 2–3** before powering the
receiver separately. JP2 disconnects J5 power, not PPS/UART; follow the receiver's
isolation requirements to prevent signal back-powering. Restore the checked
carrier-powered settings only after disconnecting all power again.

### Optional J7 power input and supply recovery

J7 is normally not fitted. If fitted, pin 1 is **regulated +5 V IN**, pin 2 is
ground; use **4.75–5.25 V** with correct polarity. Never connect a 7–12 V Arduino
supply. J6/J7 have no fixed priority, and all grounds remain common.

After an input overvoltage trip, disconnect the affected supply, allow it to
discharge and reconnect. Returning to 5.25 V alone may not reset the protection.

## Further reference

- [Hardware overview and current A.9 build files](../../README.md)
- [A.9 schematic](output/pdf/NanoEveryCarrier-Schematic-A9.pdf)
- [A.9 assembly and acceptance guide](output/pdf/NanoEveryCarrier-Assembly-A9.pdf)
- [Firmware build and validation](../../../Docs/Development/Development_and_Validation.md#nano-board-build)
- [Laptop capture tool](../../../tools/README.md)
