"""Pendulum photogate stage, mm. Run with Python 3.12, cadquery 2.8 and trimesh.
X along the swing, Y along the optical beam, Z up. Origin under the beam at mid travel.
"""
from math import cos, radians, sqrt
from pathlib import Path

import cadquery as cq
import trimesh

OUT = Path(__file__).resolve().parent
DECK = 4.8                  # stationary slide bed above shelf
SEAT = DECK + 8.0           # sensor flange underside
WING = DECK + 7.2           # lock washer seating plane
AXIS = DECK + 4.2           # horizontal drive screw
TOP = DECK + 8.4
GUIDE_GAP = 0.30            # per side
NUT_AF = 5.9                # printed hex pocket across flats
BORE = 3.6
PITCH = 25.4
LOCK_Y = 21.5
CHANNEL = 8.9               # half-width of open wire path
HEAD_GAP = 3.4              # M3 socket cap, 3 mm nominal head length
TRAVEL = 5
SIDES = (-1, 1)


def block(x0, x1, y0, y1, z0, z1, radius=0):
    b = cq.Workplane().box(x1-x0, y1-y0, z1-z0, centered=False)
    if radius:
        b = b.edges('|Z').fillet(radius)
    return b.translate((x0, y0, z0))


def pin(x, y, z, diameter, height):
    return cq.Workplane(origin=(x, y, z)).circle(diameter/2).extrude(height)


def nut(x, y, z, af, depth):
    return cq.Workplane(origin=(x, y, z)).polygon(6, af/cos(radians(30))).extrude(depth)


def fastening(x, y, bottom, top, depth):
    # Two 0.2 mm bridge layers turn a hexagonal recess into a round hole.
    # The first spans the hex on two sides. The second bridges the remaining slot.
    z = bottom+depth
    r = BORE/2
    recess = nut(x, y, bottom-1, NUT_AF, depth+1)
    strip = block(x-4, x+4, y-r, y+r, z, z+.2)
    bridge = nut(x, y, z, NUT_AF, .2).intersect(strip)
    square = block(x-r, x+r, y-r, y+r, z+.2, z+.4)
    return recess.union(bridge).union(square).union(pin(x, y, z, BORE, top-z+1))


def drive_hole(x, length):
    # A 45 degree roof over the horizontal bore avoids supports.
    w = cq.Workplane("YZ", origin=(x, 0, AXIS))
    r = BORE/2
    a = r/sqrt(2)
    return (w.moveTo(-a, a).threePointArc((0, -r), (a, a))
            .lineTo(0, 2*a).close().extrude(length))


def base(setback=0):
    b = block(-62, 54, -36, 36, 0, DECK, 5)
    for s in SIDES:
        y = s*20
        for x in (-46, 38):
            b = b.union(block(x-16, x+16, y-16, y+16, 0, 10.4, 5))
            b = b.cut(block(x-13, x+13, y-13, y+13, 2.4, 12, 3))
        edge = 26+GUIDE_GAP
        rail = block(-30, 22, edge, 29, DECK, WING, 0.7)
        for i in range(-TRAVEL, TRAVEL+1):
            tick = 2.35 if i == 0 else (1.9 if abs(i) == TRAVEL else 1.2)
            rail = rail.cut(block(i-.22, i+.22, edge-.1, edge+tick, WING-.6, WING+1))
        b = b.union(rail if s > 0 else rail.mirror("XZ"))
        b = b.cut(fastening(0, s*LOCK_Y, 0, DECK, 3.4))
        for x in (-23, 15):
            b = b.cut(pin(x, s*32.5, -1, 3.8, 7))

    # Shallow open trough under the two wire groups, tapering between trays.
    path = [(-13,-CHANNEL), (20,-CHANNEL), (25,-4.6), (55,-4.6),
            (55,4.6), (25,4.6), (20,CHANNEL), (-13,CHANNEL)]
    b = b.cut(cq.Workplane(origin=(0,0,2.4)).polyline(path).close().extrude(4))

    # Drop in the assembled screw and sled from above. The head bears against
    # the two faces of a pocket, with an axial key port through the outer wall.
    back = -39-HEAD_GAP
    boss = block(back-4, -34, -5, 5, DECK, TOP, 1)
    boss = boss.cut(block(back, -39, -6, 6, AXIS-3, TOP+1))
    boss = boss.cut(drive_hole(back-5, 14))
    boss = boss.cut(block(-39.1, -33, -BORE/2, BORE/2, AXIS, TOP+1))
    # The spring version moves only the screw support towards the left edge.
    return b.union(boss.translate((-setback, 0, 0)))


def sled():
    c = block(-23, -15, -16.8, 16.8, DECK, TOP, 1)
    for s in SIDES:
        cheek = block(-23, 15, CHANNEL, 26, DECK, WING, 2)
        pad = block(-23, 15, CHANNEL, 16.8, DECK, SEAT, 1.5)
        c = c.union(cheek.union(pad) if s > 0 else cheek.union(pad).mirror('XZ'))
        c = c.cut(fastening(0, s*PITCH/2, DECK, SEAT, 3.6))
        slot = cq.Workplane(origin=(0, s*LOCK_Y, DECK-1)).slot2D(14.6, BORE)
        c = c.cut(slot.extrude(10))
        pointer = [(0, s*26.1), (-1.2, s*24.4), (1.2, s*24.4)]
        c = c.cut(cq.Workplane(origin=(0,0,WING-.6)).polyline(pointer).close().extrude(1))
    c = c.cut(drive_hole(-24, 10))
    # Upright hex nut with vertical flats against the sides. Leave its top open.
    return c.cut(block(-20.4, -17.6, -NUT_AF/2, NUT_AF/2, AXIS-3.4, TOP+1))


def sensor():
    """Nominal W-series fit reference only. Conservative solid lower envelope."""
    flange = block(-3.175, 3.175, -15.495, 15.495, SEAT, SEAT+2.54, 3.15)
    body = flange.cut(block(-4, 4, -4.765, 4.765, SEAT+2.03, SEAT+3))
    body = body.union(block(-2.415, 2.415, -8.19, 8.19, SEAT-4.83, SEAT, .4))
    for s in SIDES:
        tower = block(-3.175, 3.175, 4.765, 9.335, SEAT, SEAT+10.8, .25)
        body = body.union(tower if s > 0 else tower.mirror('XZ'))
        body = body.cut(pin(0, s*PITCH/2, SEAT-1, 3.18, 5))
    beam = cq.Workplane('XZ', origin=(0,11,SEAT+8.01)).circle(.635).extrude(22)
    return body.cut(beam)


def bolt(length):
    # Plain shank and simplified socket, origin at under-head bearing face.
    shaft = pin(0,0,-length,3,length)
    head = pin(0,0,0,5.5,3).edges('>Z').chamfer(.2)
    return shaft.union(head).cut(nut(0,0,1.6,2.5,2))


def hex_nut(x, y, z):
    return nut(x, y, z, 5.5, 2.4).cut(pin(x, y, z-1, 3.05, 5))


def hardware():
    """Return (name, geometry, follows_sled) for dry fit and rendering."""
    yield "Adjuster", bolt(30).rotate((0,0,0),(0,1,0),-90).translate((-39,0,AXIS)), False
    yield "Drive nut", hex_nut(0,0,-1.2).rotate((0,0,0),(0,1,0),90).translate((-19,0,AXIS)), True
    for s in SIDES:
        y = s*LOCK_Y
        yield f"Lock {s}", bolt(12).translate((0,y,WING+.5)), False
        yield f"Washer {s}", cq.Workplane(origin=(0,y,WING)).circle(3.5).circle(1.6).extrude(.5), False
        yield f"Lock nut {s}", hex_nut(0,y,1), False
        y = s*PITCH/2
        yield f"Sensor screw {s}", bolt(10).translate((0,y,SEAT+2.54)), True
        yield f"Sensor nut {s}", hex_nut(0,y,DECK+1.2), True


def export_part(part, name):
    solid = part.val()
    assert solid.isValid() and len(solid.Solids()) == 1
    step = str(OUT / (name+'.step'))
    stl = str(OUT / (name+'.stl'))
    cq.exporters.export(part, step)
    imported = cq.importers.importStep(step)
    assert imported.val().isValid() and len(imported.solids().vals()) == 1
    assert abs(imported.val().Volume()-solid.Volume()) < .01
    solid.exportStl(stl, tolerance=.015, angularTolerance=.08, relative=False)
    mesh = trimesh.load_mesh(stl)
    assert mesh.is_volume and mesh.body_count == 1 and mesh.bounds[0,2] == 0
    assert abs(mesh.volume/solid.Volume()-1) < .001
    print(name, mesh.extents.round(2), round(mesh.volume/1000, 2), "cm³")


def build():
    b, c, gate = base(), sled(), sensor()
    parts = list(hardware())
    export_part(b, 'Base')
    export_part(c.translate((0,0,-DECK)), 'Carriage')
    stage = cq.Assembly(name='OPB912 stage')
    stage.add(b, name='Base', color=cq.Color(.15,.35,.38))
    stage.add(c, name='Carriage', color=cq.Color(.96,.56,.15))
    stage.export(str(OUT / 'Stage.step'))
    assert len(cq.importers.importStep(str(OUT / 'Stage.step')).solids().vals()) == 2
    stage.add(gate, name='OPB912W55Z envelope', color=cq.Color(.12,.14,.18))
    for name, part, _ in parts:
        stage.add(part, name=name, color=cq.Color(.72,.74,.76))
    stage.export(str(OUT / 'Fit-reference.step'))
    check = cq.importers.importStep(str(OUT / 'Fit-reference.step')).solids().vals()
    assert len(check) == 3+len(parts) and all(s.isValid() for s in check)

    # Check all solids, including the simplified fasteners. Threads are
    # represented by smooth shafts and mating bores with a small clearance.
    fixed = [b.val()] + [p.val() for _,p,moves in parts if not moves]
    moving = [c.val(), gate.val()] + [p.val() for _,p,moves in parts if moves]
    for group in (fixed, moving):
        for i, shape in enumerate(group):
            for j, other in enumerate(group[:i]):
                assert shape.intersect(other).Volume() < 1e-5, (i, j)
    frame = cq.Compound.makeCompound(fixed)
    for x in range(-TRAVEL, TRAVEL+1):
        shifted = cq.Compound.makeCompound(moving).translate((x,0,0))
        assert shifted.intersect(frame).Volume() < 1e-5, x
        print(f"Clear at {x:+} mm")


if __name__ == '__main__':
    build()
