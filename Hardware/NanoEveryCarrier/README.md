# Nano Every carrier revisions

The three carriers are prototypes. Use the assembly, power and PPS wiring
instructions for the revision on your PCB. Each revision keeps its KiCad
project, local libraries and manufacturing files together.

After assembly, use the [Nano firmware quick start](../../Docs/Nano.Every/Nano_Every_Quick_Start.md)
to flash the Nano and make a first recording. The [full setup guide](../../Docs/Nano.Every/Nano_Every_Setup.md)
covers alternate builds and receiver settings.

## Nano Every carrier B.1 (compact prototype)

B.1 is a 75 × 55 mm, two-layer revision derived from Reviewed A.11. Start with
the [B.1 project notes](B1/README.md) for the KiCad project,
assembly guide, fabrication files and verification records. The project notes
also list the mechanical and electrical checks for the first assembled boards.

## Nano Every carrier A.11 (Reviewed)

Use the **18 November 2026 Reviewed edition** for new A.11 builds. Its Nano
Micro-USB cable supplies power and carries data. The board uses paired PPS
source shunts, which differ from A.9. See the [assembly and commissioning
notes](A11/A11_Assembly.md) and [illustrated assembly guide](A11/Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf).

Open the [KiCad project](A11/Reviewed/NanoEveryCarrier.kicad_pro)
with KiCad 10.0.4 or later. The five schematic sheets, routed PCB, symbols,
footprints and models are included. Some models show nominal envelopes. See
the [library attribution](A11/Reviewed/LICENSE-KiCad-libraries.txt).

- [Printable schematic](A11/Reviewed/output/pdf/NanoEveryCarrier-Schematic-A11.pdf)
- [Component placement drawing](A11/Reviewed/output/pdf/NanoEveryCarrier-Assembly-Drawing-A11.pdf)
- [PCB-component BOM](A11/Reviewed/output/assembly/Carrier-A11-BOM.csv)
- [Accessories](A11/Reviewed/output/assembly/Carrier-A11-Accessories.csv)
- [SMD positions](A11/Reviewed/output/assembly/Carrier-A11-SMD-positions.csv)
- [Gerbers, drills and electrical test netlist](A11/Reviewed/output/NanoEveryCarrier-A11-Gerbers.zip)

The Reviewed design passed schematic and PCB rules checks, including schematic
parity. First-article commissioning still needs to establish connector fit,
USB startup and running margins, and capture performance with the intended
host, cable, sensor and GNSS receiver.

## Nano Every carrier A.9 (earlier reference)

Start with the [A.9 Quick Start Steps](A9/Quick_Start_A9.md) for jumper
settings, sensor/GNSS connections, power and a first laptop recording.

Open [the KiCad project](A9/NanoEveryCarrier.kicad_pro) with
KiCad 10.0.4 or later. Native schematic sheets, PCB, local symbols, footprints
and 3D models are included. Edit these native files in KiCad; private generators
and historical bundles are not required to open them. The local library
[licence](A9/LICENSE-KiCad-libraries.txt) applies to included
KiCad library material.

- [Schematic PDF](A9/output/pdf/NanoEveryCarrier-Schematic-A9.pdf)
- [Wired schematic PDF](A9/output/pdf/NanoEveryCarrier-Schematic-A9-Wired.pdf)
- [Assembly and acceptance guide](A9/output/pdf/NanoEveryCarrier-Assembly-A9.pdf)
- [PCB-component BOM](A9/output/assembly/Carrier-A9-BOM.csv)
- [Accessories](A9/output/assembly/Carrier-A9-Accessories.csv)
- [SMD placements](A9/output/assembly/Carrier-A9-SMD-positions.csv)
- [Gerber/drill archive](A9/output/NanoEveryCarrier-A9-Gerbers.zip)

The saved PCB includes the 6 November 2026 via-clearance update. Before building,
read the assembly guide's supply-voltage, GNSS jumper, back-powering, power-path
and acceptance requirements. GNSS and TCXO regulators are separate. Remove JP2
for an independently powered GNSS receiver. Hardware files do not configure the
Nano firmware or the receiver.

Earlier A.6/A.8 wiring discussions describe their named revisions. Use the current
schematic and assembly guide for A.9 connector and power details. The
[system wiring guide](../../Docs/Nano.Every/Wiring.md) and
[Pi wiring schedule](../../Docs/Raspberry.Pi/WIRING.md) describe capture connections.

## Verify the carrier files

The [public checksums](Public_Carrier_Files.sha256) cover the selected A.9 and
Reviewed A.11 project and production files. Run from the repository root:

```sh
shasum -a 256 -c Hardware/NanoEveryCarrier/Public_Carrier_Files.sha256
```

B.1 has its own [project checksum manifest](B1/MANIFEST.sha256).
Run the check from its project directory.

```sh
cd Hardware/NanoEveryCarrier/B1
shasum -a 256 -c MANIFEST.sha256
```
