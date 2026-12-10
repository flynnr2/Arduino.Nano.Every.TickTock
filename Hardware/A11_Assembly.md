# Reviewed A.11 carrier assembly and commissioning

These notes apply to the 18 November 2026 Reviewed A.11 prototype. Use the
matching [illustrated guide](NanoEveryCarrierA11/Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf),
[component placement drawing](NanoEveryCarrierA11/Reviewed/output/pdf/NanoEveryCarrier-Assembly-Drawing-A11.pdf)
and [schematic](NanoEveryCarrierA11/Reviewed/output/pdf/NanoEveryCarrier-Schematic-A11.pdf).
This is the companion for the detailed commissioning checks on page 8 of the
illustrated guide.

## Fabrication and assembly

The [Gerber archive](NanoEveryCarrierA11/Reviewed/output/NanoEveryCarrier-A11-Gerbers.zip)
contains nine Gerber X2 layers, a Gerber job file, separate plated and non-plated
Excellon files and an IPC-D-356 bare-board test netlist. The design calls for a
100 × 65 mm outline, two copper layers on 1.60 mm FR-4, 35 µm copper on each
side, green solder mask, white silkscreen on both sides and lead-free HASL.
Use the Edge.Cuts centreline as the finished outline, maintain the plated slots
and tent ordinary vias on both sides. Keep the quiet area around the bottom
silkscreen QR code clear. The bottom stencil has no apertures.

The [BOM](NanoEveryCarrierA11/Reviewed/output/assembly/Carrier-A11-BOM.csv)
covers 46 surface-mount components on the top side and 19 through-hole pieces.
The single A1 footprint takes two Samtec SSW-115-01-G-S female 15-way socket
strips. The test pads and mounting holes require no fitted parts. The
[SMD positions](NanoEveryCarrierA11/Reviewed/output/assembly/Carrier-A11-SMD-positions.csv)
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

| Connector | Connections                                                                                                                                 |
| --------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| J1        | 1 LED+, 2 LED ground, 3 detector supply, 4 detector output, 5 detector ground. Verify the actual lead and series resistance.                |
| J2        | 1 ground, 2 raw GNSS PPS, 3 GNSS TX. Monitor only.                                                                                          |
| J3        | TRS sleeve ground, ring optical input, tip optional power through JP3. J1 detector output is selected when J3 is empty.                     |
| J4        | TRS sleeve ground, ring conditioned external PPS, tip optional power through JP4. The input is grounded when J4 is empty.                   |
| J5        | 1 selected receiver power, 2 ground, 3 receiver PPS, 4 receiver TX, 5 receiver RX. Use nominal 3.3 V UART logic with either supply setting. |

| Header      | Starting position | Use                                                                                                                                    |
| ----------- | ----------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| JP2         | 1–2               | 3.3 V to J5. Use 2–3 for the USB-derived 5 V branch. Remove for a separately powered receiver.                                         |
| JP3 / JP4   | Fitted / open     | Enable J3 / J4 tip supply only for a compatible load.                                                                                  |
| JP5 / JP6   | Fitted / open     | Optical / external PPS pull-up to `5V_CAPTURE`. Open for an already pulled-up lead or a 3.3 V output that cannot tolerate the pull-up. |
| JP7         | Open              | Keeps the onboard 150 Ω resistor in series with the J1 LED. Bridge only for a lead whose own series resistor has been verified.        |
| JP8         | 1–2               | Enables receiver UART. Fit 2–3 to disable it.                                                                                          |
| JP9 / JP10  | Both 2–3          | Buffered PPS. Move both to 1–2 for direct-path comparison after verifying Nano input thresholds.                                       |
| JP11        | Open              | Optional pull-down on raw GNSS PPS. Check receiver startup before fitting.                                                             |
| JP12 / JP13 | 1–2 / open        | GNSS PPS. To select external PPS, move JP12 to 2–3 and bridge JP13. Change both together.                                              |

The [accessories list](NanoEveryCarrierA11/Reviewed/output/assembly/Carrier-A11-Accessories.csv)
specifies seven fitted shunts and four spares, with one spare parked on JP11
pin 2 only. JP12 routes the PPS to Nano A3 and JP13 changes the mode read on
Nano D3. In external mode an empty J4 leaves the input idle. Independently powered
TRS accessories need ground and signal with their tip-supply shunt open. Verify
overshoot and thresholds at the input under load. The J3/J4 inputs are intended
for 0–5.25 V signals with LOW ≤0.4 V and HIGH ≥2.2 V.

## First-article checks

1. **Start without accessories.** With power off, inspect orientation and
   joints, confirm TP8 has no short to ground and check A1 VIN isolation.
   Measure USB current and Nano-side VBUS at first power. Check attach inrush,
   sustained pre-configuration current and USB enumeration separately. On
   standard USB 2.0 the allowance before configuration is 100 mA, apart from
   attach inrush. Compare the running load against the configured USB device
   allowance, the host or hub budget and the measured voltage margin.
2. **Add and qualify intended loads.** Connect loads one at a time with power
   off. Record input current and rail minima during cold and warm starts,
   GNSS acquisition, logging and suspend if applicable. Verify at least 4.5 V
   at the Nano MCU and U1/U3/U6 for 16 MHz operation, with rated voltage and
   ripple limits respected. At the actual optical detector, aim for
   4.75–5.25 V, measure emitter current and verify blocked and clear logic.
   The branch current limits do not determine the USB allowance. Measure J5
   at the receiver, both TRS tip states and regulator temperature at the worst
   expected load. With USB removed, separately powered accessories must leave
   the carrier off. Check for back-power through PPS, UART and monitor paths.
3. **Verify the external clock.** Check 3.3 V ±2% at TP9 and the 16 MHz clock
   at TP1 and TP2 before the firmware selects it. Use a low-capacitance probe
   and record amplitude, duty cycle and stability. Provisional TCXO ripple goals
   are ≤1 mV RMS from 10 Hz to 100 kHz and ≤10 mV peak-to-peak for transients.
   Check TCXO rail collapse on USB removal. If U7 output stays above its input,
   check reverse current against the regulator’s 15 mA short-duration limit.
4. **Verify capture and recovery.** Exercise J1/J3 switching, optical polarity,
   GNSS UART and both paired PPS modes. Verify one capture per reference edge,
   missing-pulse and reacquisition behavior, and PPS source metadata from
   the identified firmware build. Run concurrent optical, PPS and USB capture
   with the intended accessories. Unplug and reconnect USB to verify that the
   logger records the discontinuity and resumes after a cold start.

Record the installed board, Nano and firmware revisions, shunts, cable, host,
accessory loads, measured limits and results. The [firmware setup guide](../Docs/Nano_Every_Setup.md)
covers building and identifying the binary.
