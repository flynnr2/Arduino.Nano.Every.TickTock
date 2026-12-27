"""Spring-loaded OPB912W55Z stage. Run alongside mount.py. Units are mm and N."""
import cadquery as cq
from mount import AXIS, OUT, TRAVEL, base, bolt, export_part, hardware, sensor, sled

SETBACK = 5
SEAT_X = -34 - SETBACK     # right face of the fixed slotted support
CROSSBAR = -23             # left face of the carriage at centre
WASHER = .5
FREE = 24                  # D11070, 0.4 wire, 5.4 OD, squared ends
RATE = .25                 # nominal N/mm, Springmasters D11070
LENGTH_1 = 6.4             # Febrotec 0D11070 catalogue load point


def axial_ring(x, length, od, bore):
    return (cq.Workplane("YZ", origin=(x, 0, AXIS))
            .circle(od/2).circle(bore/2).extrude(length))


def coil(x, length):
    """Illustrative constant pitch winding. Check clearance with a full sleeve."""
    rise = length - .4
    spine = cq.Wire.makeHelix(rise/10.5, rise, 2.5)
    wire = cq.Workplane("XZ").center(2.5, 0).circle(.2).sweep(spine, isFrenet=True)
    return wire.rotate((0, 0, 0), (0, 1, 0), 90).translate((x+.2, 0, AXIS))


def travel_length(offset):
    return CROSSBAR + offset - SEAT_X - 2*WASHER


def components():
    """Name, solid, follows carriage. The spring itself changes length separately."""
    yield "Spring base", base(SETBACK), False
    yield "Carriage", sled(), True
    yield "OPB912W55Z", sensor(), True
    for name, part, moving in hardware():
        if name == "Adjuster":
            part = bolt(30+SETBACK).rotate((0, 0, 0), (0, 1, 0), -90)
            part = part.translate((SEAT_X-5, 0, AXIS))
        if name == "Drive nut":
            # Spring pushes the carriage right. Nut bears on the left pocket wall.
            part = part.translate((-.2, 0, 0))
        yield name, part, moving
    yield "Fixed washer", axial_ring(SEAT_X, WASHER, 7, 3.2), False
    yield "Moving washer", axial_ring(CROSSBAR-WASHER, WASHER, 7, 3.2), True


def verify(parts):
    fixed, moving = ([(n, p.val()) for n, p, m in parts if m == group]
                     for group in (False, True))
    for group in (fixed, moving):
        for i, (n, s) in enumerate(group):
            for other, body in group[:i]:
                assert s.intersect(body).Volume() < 1e-5, (n, other)
    frame = cq.Compound.makeCompound([s for _, s in fixed])
    slide = cq.Compound.makeCompound([s for _, s in moving])
    for dx in range(-TRAVEL, TRAVEL+1):
        length = travel_length(dx)
        assert LENGTH_1 < length < FREE
        shifted = slide.translate((dx, 0, 0))
        assert shifted.intersect(frame).Volume() < 1e-5, dx
        # Clearance envelope larger than the coil OD and smaller than its ID.
        envelope = axial_ring(SEAT_X+WASHER, length, 6, 3.4).val()
        for group in (frame, shifted):
            assert group.intersect(envelope).Volume() < 1e-5, dx
        print(f"{dx:+} mm: spring {length:g} mm, {RATE*(FREE-length):.2f} N")

    # Fit at +5, holding the left washer 0.6 mm clear of the slotted wall.
    # The support and rails must clear the drop-in path, without the locks.
    fitting = []
    for name, part, moves in parts:
        if name.startswith(("Lock", "Washer", "Spring base")):
            continue
        shift = TRAVEL if moves else (.6 if name == "Fixed washer" else 0)
        fitting.append(part.val().translate((shift, 0, 0)))
    fitting.append(axial_ring(SEAT_X+WASHER+.6, travel_length(TRAVEL)-.6, 6, 3.4).val())
    subassembly = cq.Compound.makeCompound(fitting)
    for dz in range(11):
        assert subassembly.translate((0, 0, dz)).intersect(parts[0][1].val()).Volume() < 1e-5, dz
    print("Drop-in path clear with locks removed")


def build():
    parts = list(components())
    verify(parts)
    export_part(parts[0][1], 'SpringBase')
    colors = {"Spring base": (.15,.35,.38), "Carriage": (.96,.56,.15),
              "OPB912W55Z": (.12,.14,.18), "Drive nut": (.82,.58,.19),
              "D11070": (.85,.37,.10)}
    assembly = cq.Assembly(name="Spring-loaded OPB912")
    parts.append(("D11070", coil(SEAT_X+WASHER, travel_length(0)), False))
    for name, part, _ in parts:
        assembly.add(part, name=name, color=cq.Color(*colors.get(name, (.72,.74,.76))))
    path = str(OUT / 'SpringAssembly.step')
    assembly.export(path)
    imported = cq.importers.importStep(path).solids().vals()
    assert len(imported) == len(parts) == 18 and all(s.isValid() for s in imported)
    print("18 valid STEP solids")


if __name__ == '__main__':
    build()
