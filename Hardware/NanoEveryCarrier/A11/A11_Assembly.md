<a id="reviewed-a11-carrier-assembly-and-commissioning"></a>

# A.11 Carrier assembly and commissioning

These notes apply to the 18 November 2026 A.11 Carrier prototype. Use the
matching [illustrated guide](Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf),
[component placement drawing](Reviewed/output/pdf/NanoEveryCarrier-Assembly-Drawing-A11.pdf)
and [schematic](Reviewed/output/pdf/NanoEveryCarrier-Schematic-A11.pdf).
Use the [printable bench checklist](Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf#page=9)
for first power-up, wiring and shunt setup.

## Fabrication and assembly

The [Gerber archive](Reviewed/output/NanoEveryCarrier-A11-Gerbers.zip)
contains nine Gerber X2 layers, a Gerber job file, separate plated and non-plated
Excellon files and an IPC-D-356 bare-board test netlist. The design calls for a
100 × 65 mm outline, two copper layers on 1.60 mm FR-4, 35 µm copper on each
side, green solder mask, white silkscreen on both sides and lead-free HASL.
Use the Edge.Cuts centreline as the finished outline, maintain the plated slots
and tent ordinary vias on both sides. Keep the quiet area around the bottom
silkscreen QR code clear. The bottom stencil has no apertures.

The [BOM](Reviewed/output/assembly/Carrier-A11-BOM.csv)
covers 46 surface-mount components on the top side and 19 through-hole pieces.
The single A1 footprint takes two Samtec SSW-115-01-G-S female 15-way socket
strips. The test pads and mounting holes require no fitted parts. The
[SMD positions](Reviewed/output/assembly/Carrier-A11-SMD-positions.csv)
are KiCad footprint origins in millimetres, using the same absolute origin as
the Gerbers, with negative Y and rotations in degrees. Verify machine placement
origins and rotations against the placement drawing and physical pin 1 before
using these coordinates.

Use the BOM’s specified packages. U1 and U5 use different VSSOP-8 footprints
and pin assignments. Verify D1’s SC-70/DCK orientation and handling. U14’s
centre pin and tab share the GNSS 3.3 V output, so check clearance to the
mounting hardware. Fit R9 at 226 kΩ ±1% and X1 at 16 MHz, 3.3 V HCMOS.
Confirm substituted capacitors’ effective capacitance under operating bias,
especially C4 for U7 and C34 for U14. C34 requires more than 0.5 µF effective.

The J1 design part is Würth 691210910005. For the conditional KEFA KF128-2.54-5P
alternate, confirm 1.30–1.40 mm finished plated holes at 2.54 ±0.03 mm adjacent
pitch, first-article seating and enclosure clearance. The KEFA part accepts
18–26 AWG, with a 5–6 mm strip length and maximum torque of 0.10 N·m. Use the
specified Würth terminal for 27–30 AWG. Seat J3/J4 flat and square, check panel
and plug clearance and confirm their switched contacts. Jig the two Nano socket
strips straight and at equal height, then dry-fit the Nano with Micro-USB at
the silkscreen arrow. Check the actual J1 wire-entry and strain relief with the
populated assembly mounted on insulated standoffs.

## Connections and shunts

Power the carrier through the Nano Every’s own Micro-USB data cable. The Nano’s
+5 V header at A1 pin 27 feeds `5V_CAPTURE`. Keep A1 VIN and the Nano’s +5 V pin
free of other power feeds. Unplug USB and switch off separately powered
equipment before connecting leads, inserting the Nano or moving shunts.

### Identify and wire the connectors

View the carrier from the component side with the Nano’s USB end at the arrow.
The [board locator](Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf#page=2)
marks the square pin-1 pad on J1, J2 and J5 and identifies the sleeves of J3 and
J4. Verify harness continuity against PCB pin numbers before connecting.
See the [wiring diagrams](Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf#page=5)
for the terminal and TRS plug orientation.

| Connector               | Pinout and switching                                                                                                                                                                              |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| J1 optical sensor       | 1 LED+ (out), 2 LED ground, 3 USB-derived 5 V detector supply out, 4 signal in from detector, 5 detector ground.                                                                                  |
| J2 receive-only monitor | 1 ground, 2 raw receiver PPS out, 3 receiver TX out.                                                                                                                                              |
| J3 optical TRS          | Sleeve ground, ring optical signal in, tip optional USB-derived 5 V power out via JP3 (fitted as delivered). An empty J3 selects J1. Inserting a plug selects the ring and leaves J1 powered.     |
| J4 external PPS TRS     | Sleeve ground, ring external PPS in (conditioned on the carrier), tip optional USB-derived 5 V power out via JP4 (open as delivered). The jack grounds the input when empty.                      |
| J5 GNSS receiver        | 1 receiver supply out (JP2), 2 ground, 3 PPS from receiver, 4 TX from receiver, 5 RX to receiver.                                                                                                 |

- **J1 optical lead.** The documented OPB912W55Z lead uses red, black, white,
  blue and green on pins 1–5 respectively. Verify the actual lead and its series
  resistor (145.5 Ω measured on the documented lead). For a bare LED, leave
  JP7 open to use the onboard 150 Ω resistor. Check for 4.75–5.25 V across
  detector pins 3 and 5 under load.
- **J2 monitor.** Share ground and use compatible inputs only. Leave the
  monitor’s TX and power disconnected. J2 continues to carry raw receiver PPS
  when the Nano selects J4.
- **J3/J4 TRS leads.** Power down both ends before inserting or removing a TRS
  plug. Contacts can bridge during insertion. For separately powered equipment,
  open the corresponding tip shunt and wire ring and sleeve only. At the
  loaded ring, including overshoot and undershoot, keep the signal within
  0–5.25 V, with LOW ≤0.4 V, HIGH ≥2.2 V and edges preferably ≤1 µs.
  Use a clean positive pulse at J4. Capture uses its rising edge.
- **J5 receiver.** Verify the selected supply at pin 1 before connecting the
  receiver. Use nominal 3.3 V PPS and UART logic with either supply setting. Use a
  suitable level shifter for a 1.8 V interface.

### Set the shunts with power off

Use the square pad in the board locator to identify pin 1. Bridge the named
pair with one shunt per three-pin header. A shunt parked on just one pin leaves
the header electrically open.

| Header | As delivered | Function and alternate setting                                                                                                                  |
| ------ | ------------ | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| JP2    | 1–2          | J5 pin 1 gets 3.3 V. Use 2–3 for the current-limited USB-derived 5 V branch. Remove JP2 for a separately powered receiver.                      |
| JP3    | Bridged      | Enables J3 tip power. Open for a separately powered optical accessory.                                                                          |
| JP4    | Open         | Bridge only to power a compatible accessory through the J4 tip.                                                                                 |
| JP5    | Bridged      | Adds a 10 kΩ optical pull-up to `5V_CAPTURE`. Open for a 3.3 V push-pull or already pulled-up lead unless 5 V pull-up tolerance is established. |
| JP6    | Open         | Adds a 10 kΩ external PPS pull-up to `5V_CAPTURE` when bridged. The JP5 compatibility rule also applies here.                                   |
| JP7    | Open         | Keeps the onboard 150 Ω LED resistor in series. Bridge only for a verified resistor-equipped lead.                                              |
| JP8    | 1–2          | Enables the receiver UART. Set 2–3 to disable it.                                                                                               |
| JP9    | 2–3          | Routes buffered PPS to Nano A3. Move to 1–2 only with JP10 for direct-path comparison after verifying Nano input thresholds.                    |
| JP10   | 2–3          | Connects the selected PPS signal to the buffer input. Keep paired with JP9 in either position.                                                  |
| JP11   | Open         | Optional 10 kΩ pull-down on raw receiver PPS. Check receiver startup before bridging.                                                           |
| JP12   | 1–2          | Routes receiver PPS to Nano A3. Set 2–3 for J4. Removing the shunt opens the PPS path.                                                          |
| JP13   | Open         | Nano D3 HIGH identifies GNSS mode. Bridging sets D3 LOW for external PPS. Change with JP12.                                                     |

The [accessories list](Reviewed/output/assembly/Carrier-A11-Accessories.csv)
specifies seven bridging shunts, one spare parked on JP11 pin 2 and three
loose spares. See the [shunt diagrams](Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf#page=6)
for the paired PPS settings. Plugging in J4 does not change the selected source.

**Receiver powered separately or switched off.** Remove JP2 for separate
receiver power. The Nano powers the UART translator independently. Before
running with receiver VCC off, power down both ends and set JP8 to 2–3 or
disconnect J5 pin 5 (receiver RX). Check PPS, UART and J2 for back-power when
either end is off.

### Two bench setups

Use the verified J1 optical lead with J3 empty and keep both JP9 and JP10 at
2–3 for these examples. Check the Nano and carrier power and clock with J1–J5
unplugged, then connect each load with power off as described below.

- **J1 optical with J5 GNSS.** Set JP12 to 1–2 and leave JP13 open. Select
  receiver power on JP2. Use 1–2 only for a receiver that accepts 3.3 V, or
  2–3 for one compatible with the USB-derived 5 V branch. Set JP8 to 1–2 for
  receiver UART. Use the matching firmware target and saved receiver profile.
  Verify D3 HIGH and receiver PPS at Nano A3 (TP7).
- **J1 optical with external PPS on J4.** Leave J5 unconnected. Wire sleeve
  to source ground and ring to the positive PPS signal. Leave the tip
  unconnected and JP4 and JP6 open. Set JP12 to 2–3 and bridge JP13. Verify D3
  LOW and one capture per J4 rising edge. An empty J4 stays idle. Use `pps-only`
  for this standalone setup. On GNSS builds, [qualify the source before setting
  `externalPpsQualified`](../../../Docs/Development/Firmware_Updates.md#persistent-settings).

## First-article checks

1. **Qualify unloaded power.** Leave J1–J5 unplugged. With power off, inspect
   orientation and joints, confirm TP8 has no short to ground and check
   A1 pin 30 (VIN) isolation.
   Use a qualified data port or current-limited 5 V bench source. Measure USB
   current, Nano-side VBUS and TP8 at first power. Check attach inrush,
   sustained pre-configuration current and USB enumeration separately.
   Standard USB 2.0 allows 100 mA before configuration, apart from attach
   inrush. Check unloaded operation before adding accessories.
2. **Verify the external clock.** Check 3.3 V ±2% at TP9 and 16 MHz at TP1
   (TCXO output) and TP2 (Nano D2). Use a low-capacitance probe and record
   amplitude, duty cycle and stability. Provisional TCXO ripple goals are
   ≤1 mV RMS from 10 Hz to 100 kHz and ≤10 mV peak-to-peak for transients.
   Check TCXO rail collapse on USB removal. If U7 output stays above its input,
   check reverse current against the regulator’s 15 mA short-duration limit.
3. **Add and qualify intended loads.** Connect loads one at a time with power
   off. Record input current and rail minima during cold and warm starts,
   GNSS acquisition, logging and suspend if applicable. Maintain at least
   4.5 V at TP8 and the Nano MCU, and 4.5–5.5 V at U1/U3/U6. Respect the rated
   voltage and ripple limits. Measure emitter current and verify blocked and
   clear logic at the detector. Measure J5 at the receiver, both TRS tip states
   and regulator temperature at the worst expected load.
   The provisional branch ceilings are 75 mA combined for both TRS tips and
   200 mA for the receiver plus antenna. Qualify the total against the Nano’s
   actual configured USB allowance, host or hub budget and loaded voltage and
   temperature. With USB removed, separately powered accessories must leave
   the carrier off. See the [rail measurements](Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf#page=7).
4. **Verify capture and recovery.** Exercise J1/J3 switching, optical polarity,
   GNSS UART and both paired PPS modes. Verify one capture per reference edge,
   missing-pulse and reacquisition behavior, and PPS source metadata from
   the identified firmware build. Run concurrent optical, PPS and USB capture
   with the intended accessories. Unplug and reconnect USB to verify that the
   logger records the discontinuity and resumes after a cold start. See the
   [signal checks and troubleshooting](Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf#page=8).

Record the installed board, Nano and firmware revisions, shunts, cable, host,
accessory loads, measured limits and results. The [Nano Quick Start](../../../Docs/Nano.Every/Nano_Every_Quick_Start.md)
covers building, flashing and making a trial recording.
