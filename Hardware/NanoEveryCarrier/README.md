<a id="nano-every-carrier-a11-reviewed"></a>

# A.11 Carrier

Use the **18 November 2026** A.11 Carrier files. The Nano's Micro-USB data cable
supplies power and carries measurements. Follow the
[assembly and commissioning notes](A11/A11_Assembly.md) and
[illustrated assembly guide](A11/Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf)
for connectors, power, the paired PPS shunts and first power-up.

After assembly, follow the [Nano firmware quick start](../../Docs/Nano.Every/Nano_Every_Quick_Start.md)
to flash the Nano and record over USB. For a Pi receiver, use the
[Pi wiring guide](../../Docs/Raspberry.Pi/WIRING.md). A discrete build uses
the [breadboard wiring guide](../../Docs/Nano.Every/Wiring.md).

## Design and fabrication files

Open the [KiCad project](A11/Reviewed/NanoEveryCarrier.kicad_pro) with KiCad
10.0.4 or later. It includes the five schematic sheets, routed PCB, symbols,
footprints and models. Some models show nominal envelopes. See the
[library attribution](A11/Reviewed/LICENSE-KiCad-libraries.txt).

- [Printable schematic](A11/Reviewed/output/pdf/NanoEveryCarrier-Schematic-A11.pdf)
- [Component placement drawing](A11/Reviewed/output/pdf/NanoEveryCarrier-Assembly-Drawing-A11.pdf)
- [PCB-component BOM](A11/Reviewed/output/assembly/Carrier-A11-BOM.csv)
- [Accessories](A11/Reviewed/output/assembly/Carrier-A11-Accessories.csv)
- [SMD positions](A11/Reviewed/output/assembly/Carrier-A11-SMD-positions.csv)
- [Gerbers, drills and electrical test netlist](A11/Reviewed/output/NanoEveryCarrier-A11-Gerbers.zip)

The A.11 Carrier design passed schematic and PCB rules checks, including schematic
parity. Use the commissioning sequence to check connector fit, USB startup and
running margins, and capture with the intended host, cable, sensor and receiver.

## Verify the carrier files

The [public checksums](Public_Carrier_Files.sha256) cover the A.11 Carrier
project and fabrication files. Run this command from the repository root.

```sh
shasum -a 256 -c Hardware/NanoEveryCarrier/Public_Carrier_Files.sha256
```
