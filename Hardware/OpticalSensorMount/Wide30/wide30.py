"""30 mm optical head, centred stage and original stage conversion. All units mm."""
from math import sqrt
from pathlib import Path
import sys

import cadquery as cq
import ezdxf

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "Adjustable"))
import mount as old
import preload as drive
from mount import block, pin, fastening, nut, hex_nut, drive_hole, DECK, SEAT, WING, AXIS, TOP, SIDES

BEAM = 8.0  # above the head underside
FLOOR = 3.2
LOCKS = [(-17, -25), (17, 25)]
HOLDDOWNS = [(-17, 25), (17, -25)]
LEAF_BOLTS = [(-4.25, -40.3), (4.25, -40.3)]
X_SEAT = -45
Z_LENGTH = 8.0
LEAF_FLEX = .30
WIDTHS = (.25, .5, 1.0, 1.5)


def base():
    b = block(-70, 67, -45, 45, 0, DECK, 5)
    for s in SIDES:
        for x in (-53, 50):
            y = s*26
            b = b.union(block(x-17, x+17, y-17, y+17, 0, 10.4, 4))
            b = b.cut(block(x-14, x+14, y-14, y+14, 2.4, 11, 2.5))
        for x in (-21, 21):
            b = b.cut(pin(x, s*41, -1, 3.8, 7))
    # The rear rail is the only lateral reference. Leave two broad bearing
    # strips directly under the locks and relieve the centre of the bed.
    rail = block(-36, 33, 34, 37.3, DECK, WING, .7)
    for i in range(-5, 6):
        length = 2.6 if not i else (2 if abs(i) == 5 else 1.3)
        rail = rail.cut(block(i-.22, i+.22, 33.9, 34+length, WING-.6, WING+1))
    b = b.union(rail).cut(block(-35,32,-17.5,17.5,DECK-.6,DECK+1,1))
    # Front fence for setting the side spring with a feeler gauge.
    b = b.union(block(-9,9,-45,-44,DECK,8.8))
    for x, y in LOCKS + HOLDDOWNS + LEAF_BOLTS:
        b = b.cut(fastening(x, y, 0, DECK, 3.4))
    # Move the fixed support 5 mm toward the key, leaving the tip unchanged.
    boss = block(-52.4, -40, -5, 5, DECK, TOP, 1)
    boss = boss.cut(block(-48.4, -45, -6, 6, AXIS-3, TOP+1))
    boss = boss.cut(drive_hole(-53, 14))
    boss = boss.cut(block(-45.1, -39, -1.8, 1.8, AXIS, TOP+1))
    return b.union(boss.translate((-drive.SETBACK,0,0)))


def sled():
    c = block(-29, 26, -34, 33.6, DECK, WING, 2)
    for x in (-18.5,18.5):
        c = c.union(block(x-4,x+4,32.8,34,DECK,WING,.5))
    c = c.union(block(-29, -21, -8, 8, DECK, TOP, 1))
    c = c.union(block(-20.9, 20.9, -16.7, 16.7, WING, SEAT, 1))
    c = c.union(block(-8.5, 8.5, -33.3, 33.3, WING, SEAT, 1))
    # Blind relief behind the drive nut clears the screw tip at both limits.
    c = c.cut(drive_hole(-30, 22))
    c = c.cut(block(-26.4, -23.6, -2.95, 2.95, AXIS-3.4, TOP+1))
    for x, y in LOCKS + HOLDDOWNS:
        c = c.cut(cq.Workplane(origin=(x, y, DECK-1)).slot2D(14.6, 3.6).extrude(10))
    for s in SIDES:
        for x in (-17, 17):
            c = c.cut(fastening(x, 12.7*s, DECK, SEAT, 3.6))
    arrow = [(0,33.65),(-1.3,32.25),(1.3,32.25)]
    return c.cut(cq.Workplane(origin=(0,0,WING-.6)).polyline(arrow).close().extrude(1))


def leaf(flex=0):
    """Print relaxed. Installed curve approximates a tip-loaded cantilever."""
    height = 5.6
    a = block(-8,8,-43.5,-37.1,0,height,.6)
    a = a.union(block(-2.5,2.5,-38,-34.9,0,height))
    for x,y in LEAF_BOLTS:
        slot = cq.Workplane(origin=(x,y,-1)).slot2D(4.6,3.6,90)
        a = a.cut(slot.extrude(height+2))
    # Cubic tip deflection, zero slope at the central anchorage.
    for side in SIDES:
        edge = []
        for i in range(13):
            t = i/12
            edge.append((side*(2.5+16*t), -35.4-flex*t*t*(3-t)/2))
        upper = [(x,y+.5) for x,y in edge]
        lower = [(x,y-.5) for x,y in reversed(edge)]
        arm = cq.Workplane().polyline(upper+lower).close().extrude(height)
        a = a.union(arm).union(pin(18.5*side,-35.4-flex,0,3.4,height))
    return a.clean()


def washer(x,y,z):
    return cq.Workplane(origin=(x,y,z)).circle(3.5).circle(1.6).extrude(.5)


def z_coil(x,y):
    spine = cq.Wire.makeHelix((Z_LENGTH-.32)/5.5, Z_LENGTH-.32, 2)
    spring = cq.Workplane("XZ").center(2,0).circle(.16).sweep(spine,isFrenet=True)
    return spring.translate((x,y,WING+.5+.16))


def preload_parts():
    yield "Adjuster", old.bolt(35).rotate((0,0,0),(0,1,0),-90).translate((X_SEAT-5,0,AXIS)), "metal", False
    dn = hex_nut(0,0,-1.2).rotate((0,0,0),(0,1,0),90).translate((-25.2,0,AXIS))
    yield "Drive nut", dn, "metal", True
    yield "X seat", drive.axial_ring(X_SEAT,.5,7,3.2), "metal", False
    yield "X moving", drive.axial_ring(-29.5,.5,7,3.2), "metal", True
    yield "Side spring", leaf(LEAF_FLEX).translate((0,0,DECK)), "leaf", False
    for group,points,length,z in [("Lock",LOCKS,12,WING),("Z",HOLDDOWNS,20,WING),
                                  ("Leaf",LEAF_BOLTS,10,DECK+5.6)]:
        for i,(x,y) in enumerate(points):
            name = f"{group} {i+1}"
            yield name+" nut", hex_nut(x,y,1), "metal", False
            yield name+" washer", washer(x,y,z), "metal", False
            top = z+.5
            if group == "Z":
                top += Z_LENGTH
                yield name+" upper", washer(x,y,top), "metal", False
                top += .5
            assert .4 <= top-length <= 1.001
            yield name+" screw", old.bolt(length).translate((x,y,top)), "metal", False


def cone(x, y, z, r1, r2, h):
    return cq.Workplane(obj=cq.Solid.makeCone(r1, r2, h, (x,y,z)))


def head(retro=False):
    # Local z=0 is the printed bottom. All X coordinates reference the same ray.
    h = block(-21, 7.5 if retro else 21, -16.6, 16.6, 0, FLOOR, 1.5)
    for s in SIDES:
        for x in ([-17] if retro else [-17, 17]):
            h = h.cut(pin(x, s*12.7, -1, 3.6, 5))
            h = h.cut(cone(x, s*12.7, 1.8, 1.8, 3.4, 1.6))
        # Two identical top entry mask tracks. Bias masks to -X and toward gap.
        post = block(-7.5, 7.5, 15, 32.8, 0, 12, .8)
        post = post.cut(block(-5, 5.6, 16.4, 18.6, FLOOR, 13))
        post = post.cut(block(-2, 2, 14, 20.3, 6, 10))
        for x in (-5.35, 5.35):
            post = post.cut(pin(x, 26.5, 5.6, 1.7, 7.4))
        h = h.union(post if s > 0 else post.mirror("XZ"))
    # TSAL6100 rests on two 45 degree planes, never on its flange.
    apex = BEAM - 2.5*sqrt(2)
    v = [(-3.25,13), (-3.25,apex+3.25), (0,apex), (3.25,apex+3.25), (3.25,13)]
    h = h.cut(cq.Workplane("XZ", origin=(0,-20.2,0)).polyline(v).close().extrude(9))
    h = h.cut(block(-3.4, 3.4, -34, -29.2, 4.6, 13))
    # OPL561 face bears on y=21.4. Datum is the short end, leads leave on +X.
    h = h.cut(block(-1.22, 8, 21.4, 23.6, BEAM-2.22, 13))
    h = h.cut(block(-1.05, 1.05, 20.2, 21.5, 6.8, 13))
    # Lead exit below the moulding accommodates the lead frame tolerance.
    return h.cut(block(4.2, 8, 21.4, 23.6, 5.3, 13))


def lid():
    c = block(-7.5, 7.5, -6.3, 6.3, 0, 1.6, .8)
    for x in (-5.35, 5.35):
        c = c.cut(pin(x, 0, -1, 2.5, 4))
    return c


def mask(width=4, thickness=1.6):
    # Print broad face down. Second coordinate becomes height above seat.
    return block(-5, 5, 0, 12, 0, thickness).cut(block(-width/2, width/2, 2.8, 6.8, -1, 3))


def on_track(p, s, depth):
    return p.rotate((0,0,0),(1,0,0),90).translate((0, s*depth, FLOOR))


def masks():
    for width in WIDTHS:
        d = ezdxf.new("R2010", units=ezdxf.units.MM)
        m = d.modelspace()
        for a,b,c,e in [(0,0,10,12), (5-width/2,2.8,5+width/2,6.8)]:
            m.add_lwpolyline([(a,b),(c,b),(c,e),(a,e)],close=True)
        path = HERE / f"Slit-{width:.2f}mm.dxf"
        d.saveas(path)
        drawing = ezdxf.readfile(path)
        outline, slot = list(drawing.modelspace())
        assert drawing.units == ezdxf.units.MM and outline.closed and slot.closed
        points = list(slot.get_points("xy"))
        assert abs(points[1][0]-points[0][0]-width) < 1e-6
        assert all(abs(x-5) <= width/2 and abs(y-4.8) <= 2.001 for x,y in points)


def lens(y, r, length):
    return cq.Workplane("XZ", origin=(0,y,BEAM)).circle(r).extrude(length)


def ball(y, r):
    return cq.Workplane(origin=(0,y,BEAM)).sphere(r)


def optics():
    # Nominal simplified bodies and short lead stubs. No wires or preload pads.
    led = lens(-24, 2.5, 5.2).union(ball(-24, 2.5)).union(lens(-29.2, 2.9, 1))
    for x in (-1.27, 1.27):
        led = led.union(block(x-.25, x+.25, -36, -30, 7.75, 8.25))
    yield "TSAL6100", led, "led"
    rx = block(-1.22, 4.5, 21.4, 22.97, 5.78, 10.23).union(ball(21.4,.76))
    for z in (6.09, 8, 9.91):
        rx = rx.union(block(4.4, 11, 22.1, 22.61, z-.255, z+.255))
    yield "OPL561", rx, "rx"
    for s, side in [(-1,"TX"),(1,"RX")]:
        yield f"{side} lid", lid().translate((0,26.5*s,12)), "lid"
        for x in (-5.35, 5.35):
            # Pilot sized shanks stand in for thread-forming screws.
            screw = pin(x,26.5*s,7.6,1.65,6).union(pin(x,26.5*s,13.6,3.8,1.5))
            screw = screw.cut(block(x-2,x+2,26.5*s-.3,26.5*s+.3,14.5,16))
            yield f"{side} lid screw {x}", screw, "metal"
        yield f"{side} frame", on_track(mask(),s,18.2 if s>0 else 16.6), "frame"
        yield f"{side} foil", on_track(mask(.5,.2),s,16.6 if s>0 else 16.4), "foil"


def assembly(retro=False):
    # Each record contains name, solid, display material and whether it travels.
    yield "Base", old.base() if retro else base(), "base", False
    yield "Carriage", old.sled() if retro else sled(), "slide", True
    dx = 17 if retro else 0
    yield "Head", head(retro).translate((dx,0,SEAT)), "head", True
    for name, shape, kind in optics():
        yield name, shape.translate((dx,0,SEAT)), kind, True
    if retro:
        for name,p,moves in old.hardware():
            if not name.startswith("Sensor"):
                yield name, p, "metal", moves
    else:
        yield from preload_parts()
    for x in ([0] if retro else [-17,17]):
        for y in (-12.7,12.7):
            screw = pin(x,y,5.8,3,8.5).union(cone(x,y,14.3,1.5,3,1.5))
            screw = screw.cut(nut(x,y,14.8,2,2))
            yield f"Flat screw {x} {y}", screw, "metal", True
            yield f"Head nut {x} {y}", hex_nut(x,y,6), "metal", True


COLORS = dict(leaf=(.76,.20,.10), spring=(.88,.55,.13), base=(.09,.39,.42), slide=(.96,.55,.16), head=(.15,.2,.26),
              frame=(.06,.68,.69), foil=(.88,.66,.27), lid=(.31,.4,.49),
              metal=(.73,.75,.78), led=(.16,.38,.75), rx=(.44,.18,.16))


def springs():
    yield "D11070", drive.coil(X_SEAT+.5,15)
    for i,(x,y) in enumerate(HOLDDOWNS):
        yield f"D20800 {i+1}", z_coil(x,y)


def verify_installation(parts, mobile, frame):
    # Both Z coils stay compressed while the separate lock pair is loose.
    # Test with cylindrical clearance envelopes instead of interrupting helices.
    for x,y in HOLDDOWNS:
        collar = cq.Workplane(origin=(x,y,WING+.5)).circle(2.5).circle(1.6).extrude(Z_LENGTH)
        assert frame.intersect(collar.val()).Volume() < 1e-5
    # Drop in at +5 with the spring compressed a further 0.6 mm. All vertical
    # screws and the removable side spring are fitted after this operation.
    items = [mobile.translate((5,0,0))]
    for name,p,_,_ in parts:
        if name in ("Adjuster","X seat"):
            items.append(p.val().translate((.6 if name=="X seat" else 0,0,0)))
    items.append(drive.axial_ring(X_SEAT+1.1,19.4,6,3.4).val())
    insert = cq.Compound.makeCompound(items)
    base_solid = parts[0][1].val()
    for dz in range(11):
        assert insert.translate((0,0,dz)).intersect(base_solid).Volume() < 1e-5, dz
    # Retract the relaxed leaf against the fence before lowering it into place.
    loose = leaf().translate((0,-.5,DECK)).val()
    assert loose.intersect(base_solid).Volume() < 1e-5
    assert loose.intersect(mobile).Volume() < 1e-5
    for x,y in LEAF_BOLTS:
        assert loose.intersect(pin(x,y,0,3,15).val()).Volume() < 1e-5
    # A 6.5 mm mounting screw head must clear the loaded leaf.
    for x in (-21,21):
        for y in (-41,41):
            assert frame.intersect(pin(x,y,DECK,6.5,3.5).val()).Volume() < 1e-5
    print("Drop-in, spring seats, side spring insertion and fixing heads clear")


def check(parts, retro):
    fixed, moving = [], []
    a = cq.Assembly(name="Retrofit" if retro else "Wide 30")
    for name,p,kind,travels in parts:
        shape = p.val()
        assert shape.isValid() and len(shape.Solids()) == 1, name
        group = moving if travels else fixed
        for other, solid in group:
            vol = shape.intersect(solid).Volume()
            assert vol < 1e-5, (name, other, vol)
        group.append((name,shape))
        a.add(p, name=name, color=cq.Color(*COLORS[kind]))
    frame = cq.Compound.makeCompound([p for _,p in fixed])
    mobile = cq.Compound.makeCompound([p for _,p in moving])
    if not retro:
        verify_installation(parts, mobile, frame)
        for name,coil in springs():
            a.add(coil,name=name,color=cq.Color(*COLORS["spring"]))
    x0 = 17 if retro else 0
    ray = cq.Workplane("XZ", origin=(x0,20.5,SEAT+BEAM)).circle(.22).extrude(41.8)
    assert mobile.intersect(ray.val()).Volume() < 1e-5
    # Check that a complete mask can lift straight up with the caps installed.
    for side in SIDES:
        fixed_optics = [p.val() for n,p,k,_ in parts if k not in ("foil","frame")]
        track = block(x0-5,x0+5,16.4,18.2,SEAT+FLOOR,45)
        if side < 0:
            track = track.mirror("XZ")
        assert cq.Compound.makeCompound(fixed_optics).intersect(track.val()).Volume() < 1e-5
    sweep = block(x0-40,x0+40,-14.99,14.99,16.01,40)
    assert mobile.intersect(sweep.val()).Volume() < 1e-5
    for x in range(-5,6):
        shifted = mobile.translate((x,0,0))
        if shifted.intersect(frame).Volume() > 1e-5:
            for n,p in moving:
                for m,q in fixed:
                    assert p.translate((x,0,0)).intersect(q).Volume()<1e-5, (x,n,m)
            raise AssertionError(f"Assembly interference at {x} mm")
        assert frame.intersect(sweep.val().translate((x,0,0))).Volume()<1e-5
        if not retro:
            length = -29+x-X_SEAT-1
            assert drive.LENGTH_1 < length < drive.FREE
            ring = drive.axial_ring(X_SEAT+.5,length,6,3.4).val()
            for group in (frame,shifted):
                assert group.intersect(ring).Volume() < 1e-5, x
            for bx,by in HOLDDOWNS:
                assert shifted.intersect(pin(bx,by,WING+.5,5,Z_LENGTH).val()).Volume() < 1e-5
            # Both leaf tips bear on the straight part of the moving front face.
            assert -27 <= -18.5-x and 18.5-x <= 24
            # A thin strip just inside each nominal bearing face must meet the
            # carriage. This also checks that a relief has not cut into a pad.
            for cx in (-18.5,18.5):
                for px,py in [(cx,-34),(cx+x,33.95)]:
                    probe = block(px-.5,px+.5,py,py+.05,6,10)
                    assert shifted.intersect(probe.val()).Volume() > .19
        for bx,by in ([(0,-21.5),(0,21.5)] if retro else LOCKS+HOLDDOWNS+LEAF_BOLTS):
            assert shifted.intersect(pin(bx,by,15.5,4,25).val()).Volume()<1e-5
        print("Clear", "conversion" if retro else "centred", x)
    path = str(HERE/("Retrofit.step" if retro else "Assembly.step"))
    a.export(path)
    imported = cq.importers.importStep(path).solids().vals()
    assert len(imported) == len(parts)+(0 if retro else 3) and all(p.isValid() for p in imported)


def build():
    old.OUT = HERE
    for name,p in [("Base30",base()),("Carriage30",sled().translate((0,0,-DECK))),
                   ("SideSpring",leaf()),("Head",head()),("Retrofit-head",head(True)),("Lid",lid()),("Frame",mask()),
                   ("Test-slit-1.50",mask(1.5,1.8)), ("Test-slit-1.00",mask(1,1.8))]:
        old.export_part(p,name)
    masks()
    for retro in (False, True):
        check(list(assembly(retro)),retro)


if __name__ == "__main__":
    build()
