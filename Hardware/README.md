# Hardware designs

The hardware designs include the compact B.1 Nano Every carrier, the Reviewed
A.11 carrier, the earlier A.9 carrier and the optical sensor mount. The carriers
are prototypes. Use the assembly, power and PPS wiring instructions for the
revision on your PCB.

## Nano Every carrier B.1 (compact prototype)

B.1 is a 75 × 55 mm, two-layer revision derived from Reviewed A.11. Start with
the [B.1 project notes](NanoEveryCarrierB1/README.md) for the KiCad project,
assembly guide, fabrication files and verification records. The project notes
also list the mechanical and electrical checks for the first assembled boards.

## Nano Every carrier A.11 (Reviewed)

Use the **18 November 2026 Reviewed edition** for new A.11 builds. Its Nano
Micro-USB cable supplies power and carries data. The board uses paired PPS
source shunts, which differ from A.9. See the [assembly and commissioning
notes](A11_Assembly.md) and [illustrated assembly guide](NanoEveryCarrierA11/Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf).

Open the [KiCad project](NanoEveryCarrierA11/Reviewed/NanoEveryCarrier.kicad_pro)
with KiCad 10.0.4 or later. The five schematic sheets, routed PCB, symbols,
footprints and models are included. Some models show nominal envelopes. See
the [library attribution](NanoEveryCarrierA11/Reviewed/LICENSE-KiCad-libraries.txt).

- [Printable schematic](NanoEveryCarrierA11/Reviewed/output/pdf/NanoEveryCarrier-Schematic-A11.pdf)
- [Component placement drawing](NanoEveryCarrierA11/Reviewed/output/pdf/NanoEveryCarrier-Assembly-Drawing-A11.pdf)
- [PCB-component BOM](NanoEveryCarrierA11/Reviewed/output/assembly/Carrier-A11-BOM.csv)
- [Accessories](NanoEveryCarrierA11/Reviewed/output/assembly/Carrier-A11-Accessories.csv)
- [SMD positions](NanoEveryCarrierA11/Reviewed/output/assembly/Carrier-A11-SMD-positions.csv)
- [Gerbers, drills and electrical test netlist](NanoEveryCarrierA11/Reviewed/output/NanoEveryCarrier-A11-Gerbers.zip)

The Reviewed design passed schematic and PCB rules checks, including schematic
parity. First-article commissioning still needs to establish connector fit,
USB startup and running margins, and capture performance with the intended
host, cable, sensor and GNSS receiver.

## Nano Every carrier A.9 (earlier reference)

Start with the [A.9 Quick Start Steps](../Docs/Quick_Start_A9.md) for jumper
settings, sensor/GNSS connections, power and a first laptop recording.

Open [the KiCad project](NanoEveryCarrierA9/NanoEveryCarrier.kicad_pro) with
KiCad 10.0.4 or later. Native schematic sheets, PCB, local symbols, footprints
and 3D models are included. Edit these native files in KiCad; private generators
and historical bundles are not required to open them. The local library
[licence](NanoEveryCarrierA9/LICENSE-KiCad-libraries.txt) applies to included
KiCad library material.

- [Schematic PDF](NanoEveryCarrierA9/output/pdf/NanoEveryCarrier-Schematic-A9.pdf)
- [Wired schematic PDF](NanoEveryCarrierA9/output/pdf/NanoEveryCarrier-Schematic-A9-Wired.pdf)
- [Assembly and acceptance guide](NanoEveryCarrierA9/output/pdf/NanoEveryCarrier-Assembly-A9.pdf)
- [PCB-component BOM](NanoEveryCarrierA9/output/assembly/Carrier-A9-BOM.csv)
- [Accessories](NanoEveryCarrierA9/output/assembly/Carrier-A9-Accessories.csv)
- [SMD placements](NanoEveryCarrierA9/output/assembly/Carrier-A9-SMD-positions.csv)
- [Gerber/drill archive](NanoEveryCarrierA9/output/NanoEveryCarrier-A9-Gerbers.zip)

The saved PCB includes the 6 November 2026 via-clearance update. Before building,
read the assembly guide's supply-voltage, GNSS jumper, back-powering, power-path
and acceptance requirements. GNSS and TCXO regulators are separate. Remove JP2
for an independently powered GNSS receiver. Hardware files do not configure the
Nano firmware or the receiver.

Earlier A.6/A.8 wiring discussions describe their named revisions. Use the current
schematic and assembly guide for A.9 connector and power details. The
[system wiring guide](../Docs/Wiring.md) and
[Pi wiring schedule](../Raspberry.Pi/WIRING.md) describe capture connections.

## Verify the carrier files

The [public checksums](Public_Carrier_Files.sha256) cover the selected A.9 and
Reviewed A.11 project and production files. Run from the repository root:

```sh
shasum -a 256 -c Hardware/Public_Carrier_Files.sha256
```

B.1 has its own [project checksum manifest](NanoEveryCarrierB1/MANIFEST.sha256).
Run the check from its project directory.

```sh
cd Hardware/NanoEveryCarrierB1
shasum -a 256 -c MANIFEST.sha256
```

## Optical sensor mount

The [mount guide](OpticalSensorMount/README.md) describes the parametric OpenSCAD
source, printable meshes and fit coupon. Confirm actual sensor dimensions and
pendulum clearances before printing a final mount.
