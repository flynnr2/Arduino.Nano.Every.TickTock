"""One spring-loaded stage, a common carriage and two optical interfaces."""
from pathlib import Path
import sys
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
import wide30 as w
import plates
import cadquery as cq
from shutil import copyfile


def carriage():
    c=w.sled()
    for y in [-12.7,12.7]:
        c=c.cut(w.fastening(0,y,w.DECK,w.SEAT,3.6))
    # Open slot permits top removal with the cables attached. The base
    # relief extends to x=32, beyond the moving exit at x=31.
    path=[(-4.5,-8.9),(6,-8.9),(14,-5.5),(28,-5.5),(28,5.5),(14,5.5),(6,8.9),(-4.5,8.9)]
    return c.cut(cq.Workplane(origin=(0,0,3)).polyline(path).close().extrude(12))


def check(base, slide, common,mode):
    ref=cq.Assembly(name='Shared stage '+mode)
    fixed=[]
    moving=[]
    def add(n,p,k,travels):
        solid=p.val()
        assert solid.isValid() and len(solid.Solids())==1,n
        for key,q in moving+fixed:
            assert solid.intersect(q).Volume()<1e-5,(n,key)
        (moving if travels else fixed).append((n,solid))
        ref.add(p,name=n,color=cq.Color(*w.COLORS[k]))
    add('Base',base,'base',False)
    add('Shared carriage',slide,'slide',True)
    for n,p,k,m in common:
        if n in ['Base','Carriage']:continue
        if mode=='OPB912' and (k in ('head','frame','lid','foil','led','rx') or n.startswith(('Flat screw','RX','TX'))):continue
        add(n,p,k,m)
    for s in w.SIDES:
        add('OPB nut '+str(s),w.hex_nut(0,s*12.7,6),'metal',True)
    if mode=='OPB912':
        add('OPB912W55Z envelope',w.old.sensor(),'head',True)
        for n,p,m in w.old.hardware():
            if n.startswith('Sensor screw'):add(n,p,'metal',m)
    for n,spring in w.springs():
        ref.add(spring,name=n,color=cq.Color(*w.COLORS['spring']))
    stage=cq.Compound.makeCompound([p for _,p in fixed])
    mobile=cq.Compound.makeCompound([p for _,p in moving])
    if mode=='OPB912':
        # A clear band for loose individual wires, not a bend simulation.
        wire=w.block(-2.5,32,-5,5,5.1,7.6).val()
        assert wire.intersect(mobile).Volume()<1e-5
    for dx in range(-5,6):
        moved=mobile.translate((dx,0,0))
        assert moved.intersect(stage).Volume()<1e-5,dx
        if mode=='OPB912':assert wire.translate((dx,0,0)).intersect(stage).Volume()<1e-5
        ring=w.drive.axial_ring(w.X_SEAT+.5,15+dx,6,3.4).val()
        assert moved.intersect(ring).Volume()<1e-5
        for x,y in w.LOCKS+w.HOLDDOWNS+w.LEAF_BOLTS:
            assert moved.intersect(w.pin(x,y,15.5,4,25).val()).Volume()<1e-5
    path=str(HERE/(mode+'.step'))
    ref.export(path)
    solids=cq.importers.importStep(path).solids().vals()
    assert len(solids)==len(moving)+len(fixed)+3 and all(p.isValid() for p in solids)
    print(mode,len(solids),'solids, travel sampled every 1 mm')


def build():
    slide=carriage()
    w.old.OUT=HERE
    w.old.export_part(slide.translate((0,0,-w.DECK)),'SharedCarriage')
    plates.OUT=HERE
    for name in ['Base30','Head','SideSpring','Lid','Test-slit-1.50']:
        if w.HERE!=HERE:copyfile(w.HERE/(name+'.stl'),HERE/(name+'.stl'))
    rigid=[('Base30',8,8),('SharedCarriage',8,104),('Head',69,104),('Lid',117,104),('Lid',137,104),
           ('Test-slit-1.50',117,122),('Test-slit-1.50',137,122)]
    spring=[('SideSpring',151,8)]
    plates.write('Shared-8',rigid+spring)
    common=list(w.assembly())
    for mode in ['OPB912','Wide30']:
        check(common[0][1],slide,common,mode)


if __name__=='__main__':
    build()
