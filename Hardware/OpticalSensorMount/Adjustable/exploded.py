"""Create the separated STEP reference without changing the printable parts."""
from mount import OUT, base, cq, hardware, sensor, sled

LIFT = 52
# Distances here are for illustration only. Offsets are relative to the
# assembled positions, keeping each fastener on its own insertion axis.
OFFSETS = {
    "Base": (0, 0, 0),
    "Carriage": (0, 0, LIFT),
    "OPB912W55Z": (0, 0, 82),
    "Adjuster": (-26, 0, LIFT),
    "Drive nut": (0, 0, LIFT + 22),
    "Sensor screw": (0, 0, 106),
    "Sensor nut": (0, 0, LIFT - 21),
    "Lock": (0, 0, 79),
    "Washer": (0, 0, LIFT + 10),
    "Lock nut": (0, 0, -38),
}


def components():
    yield "Base", base(), "Base"
    yield "Carriage", sled(), "Carriage"
    yield "OPB912W55Z", sensor(), "OPB912W55Z"
    for name, solid, _ in hardware():
        yield name, solid, name.removesuffix(" -1").removesuffix(" 1")


def build():
    colors = {
        "Base": (.15, .35, .38),
        "Carriage": (.96, .56, .15),
        "OPB912W55Z": (.12, .14, .18),
        "Drive nut": (.82, .58, .19),
    }
    assembly = cq.Assembly(name="OPB912 exploded")
    parts = []
    for name, shape, kind in components():
        shifted = shape.translate(OFFSETS[kind])
        for other in parts:
            assert shifted.val().intersect(other).Volume() < 1e-5, name
        parts.append(shifted.val())
        assembly.add(shifted, name=name, color=cq.Color(*colors.get(kind, (.72, .74, .76))))
    step = str(OUT / "Exploded.step")
    assembly.export(step)
    solids = cq.importers.importStep(step).solids().vals()
    assert len(solids) == len(parts) and all(s.isValid() for s in solids)
    reference = cq.importers.importStep(str(OUT / "Fit-reference.step")).solids().vals()
    volumes = lambda items: sorted(round(s.Volume(), 4) for s in items)
    assert volumes(solids) == volumes(reference)
    print(len(solids), "valid solids, volumes match assembled STEP")


if __name__ == "__main__":
    build()
