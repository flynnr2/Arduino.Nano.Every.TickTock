# 30 mm photogate wiring

The TSAL6100 shines continuously through the two aperture masks. The plain OPL561 has an inverted totem-pole output. A clear beam drives Nano D9 **low**. A flag entering the beam produces a **rising edge**, and its exit produces a **falling edge**. The existing SN74AHCT125N restores 5 V logic levels for the Nano. [Receiver datasheet, pp. 1–3](https://www.ttelectronics.com/TTElectronics/media/ProductFiles/Datasheet/OPL530-550-560.pdf) · [Station wiring](../../../Docs/Raspberry.Pi/WIRING.md#preferred-quad-buffer-pin-schedule-pps-clock-and-photogate)

![Schematic showing the LED series resistor, OPL561 receiver, local bypass capacitors and AHCT125 gate 3 feeding Nano D9](Circuit.svg)

## Parts for one beam

| Ref.   | Qty    | Part                                                  | Placement                                           |
| ------ | ------ | ----------------------------------------------------- | --------------------------------------------------- |
| D1     | 1      | Vishay TSAL6100, 5 mm, 940 nm                         | Emitter pocket, dome toward gap                     |
| U1     | 1      | TT Electronics / OPTEK OPL561, plain suffix-free part | Receiver pocket, raised lens toward gap             |
| R1     | 1      | 220 Ω, ¼ W metal film                                 | Stationary supply end of LED pair                   |
| C1     | 1      | 100 nF ceramic, 10 V or higher                        | Between receiver supply and ground at the lead exit |
| U2, C2 | 1 each | Existing SN74AHCT125N PDIP and 100 nF ceramic         | Capture breadboard                                  |
| Leads  | 5      | Fine insulated stranded wire, e.g. 30 AWG             | Two emitter wires and three receiver wires          |

Use separate ground returns for the emitter and receiver and join them at capture ground. Run the detector output alongside its return. Insulate each splice and anchor the cable to the fixed mount so cable movement cannot shift the optics. Use flying leads in the optical pockets. Put R1 where it can be changed without moving a mask. Put C1 immediately outside the receiver nest if there is no space inside.

## Lead identification and connections

**TSAL6100.** The longer original lead is the anode (A). The shorter lead next to the flange flat is the cathode (K, marked C on the Vishay drawing). Mark the wires before trimming. Connect capture +5 V through R1 to A, then K to capture ground. For a trimmed part, diode-test it out of circuit. Forward conduction with the red meter probe on A confirms polarity. [Vishay package drawing, p. 4](https://www.vishay.com/docs/81009/tsal6100.pdf)

**OPL561.** Hold the raised lens facing you with the three leads pointing down. From left to right the leads are **1 GND, 2 OUT, 3 VCC**. With the lens still facing you and the leads pointing right as assembled, read **3 VCC at the top, 2 OUT in the middle, 1 GND at the bottom**. Connect pin 1 to capture ground, pin 2 to U2 pin 9, and pin 3 to capture +5 V. Solder C1 across 3 and 1, keeping its leads clear of 2. The plain OPL561 actively drives both output states and needs no external pull-up. The OPL561-OC has a different output circuit. [TT Electronics package and output drawings, pp. 2–3](https://www.ttelectronics.com/TTElectronics/media/ProductFiles/Datasheet/OPL530-550-560.pdf)

**SN74AHCT125N.** Looking down at the PDIP with its notch at the top, pin 1 is at the upper left. The numbers increase counterclockwise. Pin 9 (3A) receives U1 OUT. Ground pin 10 (/3OE) and connect pin 8 (3Y) to Nano D9 / PB0. Pin 14 takes capture +5 V and pin 7 takes common ground, with C2 between them at the IC. Disconnect the old detector output from pin 9 before substituting this head. The 5 V signal terminates at the Nano. [TI datasheet, pin configuration and recommended operating conditions](https://www.ti.com/lit/ds/symlink/sn74ahct125.pdf)

## Set the LED current with the masks installed

1. Power off, check continuity and polarity, then fit R1 = 220 Ω. With 5.0 V and an assumed LED drop of 1.25 V, this gives about 17 mA. Measure the voltage across R1 and divide by its measured resistance for the actual current. At the nominal setting R1 dissipates about 64 mW. [TSAL6100 forward characteristics](https://www.vishay.com/docs/81009/tsal6100.pdf)
2. With the final masks seated and the gap clear, measure the supply at U1 pins 3 and 1. It must remain within the shared 4.5–5.5 V operating range. Measure signal voltage at U2 pin 9 with a high-impedance probe. A clear beam should give ≤0.8 V and complete obstruction should give ≥2.0 V. Check D9 follows. The receiver's specified rising-irradiance switching threshold spans 0.09–0.55 mW/cm² at 25 °C under the manufacturer's test conditions. Aperture losses and alignment determine what reaches the actual die. [OPL561 characteristics](https://www.ttelectronics.com/TTElectronics/media/ProductFiles/Datasheet/OPL530-550-560.pdf) · [AHCT input levels](https://www.ti.com/lit/ds/symlink/sn74ahct125.pdf)
3. Compare 470, 330, 220 and 150 Ω fixed resistors, changing them with power off. At the same assumed supply and LED drop these give about 8, 11, 17 and 25 mA respectively. Align first if the clear output stays high. If the blocked output stays low, disconnect the LED branch and check for ambient IR, light around the flag, or an electrical fault. A digital reading alone cannot measure optical margin.
4. Find the lowest measured current that repeatedly switches with the actual flag and lighting, starting each trial with the beam blocked. Aim for approximately twice that current if the flag still extinguishes the beam reliably. Keep the measured current at or below 30 mA for this prototype. If no setting has margin within that budget, revisit alignment, aperture and baffling. Record the installed R1, measured current and clear/blocked levels.
5. Sweep the actual flag in each direction, including its extremes of lateral motion. Scope U2 pin 9 and Nano D9. Check for exactly one transition on entry and one on exit under the brightest and dimmest intended lighting, including after the head warms up. At pin 9 check the transition through the input threshold region against TI's 20 ns/V maximum input transition rate. Count observed edges over repeated swings before using the head for timing. [AHCT operating conditions](https://www.ti.com/lit/ds/symlink/sn74ahct125.pdf)
