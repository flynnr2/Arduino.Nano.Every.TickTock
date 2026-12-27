"""Separate all 51 solids of the centred Wide30 R2 on their fitting axes."""
import cadquery as cq
from wide30 import HERE, COLORS, assembly, springs

# Offsets from installed positions, mm. Retain the original working spring
# lengths and side-arm deflection for direct comparison with Assembly.step.
LIFT = 65
OFFSETS = {
    "Base": (0,0,0), "Carriage": (0,0,LIFT), "Head": (0,0,132),
    "Adjuster": (-66,0,LIFT), "Drive nut": (0,0,LIFT+23),
    "X seat": (-25,0,LIFT), "D11070": (-13,0,LIFT), "X moving": (-5,0,LIFT),
    "Side spring": (0,0,25), "OPL561": (0,0,175), "TSAL6100": (0,0,172),
}
HEIGHTS = {"Z": {"nut": -41, "washer": 79, "upper": 89, "screw": 114},
           "Lock": {"nut": -41, "washer": 83, "screw": 101},
           "Leaf": {"nut": -25, "washer": 34, "screw": 49}}


def offset(name):
    if name in OFFSETS:
        return OFFSETS[name]
    group, tail = name.split(" ",1)
    if group in HEIGHTS:
        return (0,0,HEIGHTS[group][tail.split()[-1]])
    if group in ("TX","RX"):
        if tail == "foil":
            return (0, 5 if group=="TX" else -5, 167)
        return (0,0,192 if tail.startswith("lid screw") else {"lid":179,"frame":167}[tail])
    if group == "Flat":
        return (0,0,160 if tail.startswith("17 ") else 152)
    return (0,0,{"Head":39,"D20800":84}[group])


def components():
    for n,p,k,_ in assembly():
        yield n,p,"spring" if n=="Drive nut" else k
    for n,p in springs():
        yield n,p,"spring"


def build():
    a = cq.Assembly(name="Wide30 R2 exploded")
    parts = []
    for n,p,k in components():
        item = p.translate(offset(n))
        solid = item.val()
        assert solid.isValid() and len(solid.Solids()) == 1, n
        for other,body in parts:
            assert solid.intersect(body).Volume() < 1e-5, (n,other)
        parts.append((n,solid))
        a.add(item,name=n,color=cq.Color(*COLORS[k]))
    path = str(HERE/"Exploded.step")
    a.export(path)
    out = cq.importers.importStep(path).solids().vals()
    original = cq.importers.importStep(str(HERE/"Assembly.step")).solids().vals()
    assert len(out)==len(original)==len(parts)==51 and all(s.isValid() for s in out)
    for v,w in zip(sorted(s.Volume() for s in out),sorted(s.Volume() for s in original)):
        assert abs(v-w) < .001, (v,w)
    print("51 valid, non-intersecting parts. Volumes match Assembly.step.")


if __name__ == "__main__":
    build()
