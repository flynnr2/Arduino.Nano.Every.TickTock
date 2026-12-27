"""Pack bed-oriented Wide30 STLs as separate objects in plain 3MF builds."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from xml.etree import ElementTree as ET

import trimesh

OUT = Path(__file__).resolve().parent
NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
CONTENT = """<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
</Types>"""
RELS = """<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>"""


def write(name, objects):
    model = ET.Element("model", xmlns=NS, unit="millimeter")
    resources = ET.SubElement(model, "resources")
    build = ET.SubElement(model, "build")
    boxes = []
    volumes = []
    for i, (part, x, y) in enumerate(objects, 1):
        mesh = trimesh.load_mesh(OUT / (part+".stl"))
        if part == "SideSpring":
            mesh.apply_transform(trimesh.transformations.rotation_matrix(1.5707963267948966,[0,0,1]))
        mesh.apply_translation([x,y,0] - mesh.bounds[0])
        assert mesh.is_volume and mesh.body_count == 1
        volumes.append(mesh.volume)
        a, b = mesh.bounds
        assert min(a[:2]) >= 0 and a[2] == 0 and max(b[:2]) < 180
        for lo, hi in boxes:
            assert any(a[:2] >= hi[:2]+4) or any(lo[:2] >= b[:2]+4)
        boxes.append((a,b))
        obj = ET.SubElement(resources,"object",id=str(i),type="model",name=f"{part} {i}")
        data = ET.SubElement(obj,"mesh")
        vs = ET.SubElement(data,"vertices")
        fs = ET.SubElement(data,"triangles")
        for point in mesh.vertices:
            ET.SubElement(vs,"vertex",dict(zip("xyz",map(str,point))))
        for face in mesh.faces:
            ET.SubElement(fs,"triangle",dict(zip(("v1","v2","v3"),map(str,face))))
        ET.SubElement(build,"item",objectid=str(i))
    path = OUT / (name+".3mf")
    with ZipFile(path,"w",compression=ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml",CONTENT)
        archive.writestr("_rels/.rels",RELS)
        archive.writestr("3D/3dmodel.model",ET.tostring(model,encoding="utf-8",xml_declaration=True))
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        root = ET.fromstring(archive.read("3D/3dmodel.model"))
        parts = root.findall("m:resources/m:object",{"m":NS})
        assert len(parts) == len(volumes) == len(root[1])
        for obj,item,vol in zip(parts,root[1],volumes):
            assert obj.get("id") == item.get("objectid")
            vertices, triangles = obj[0]
            m = trimesh.Trimesh([[float(v.get(k)) for k in "xyz"] for v in vertices],
                                [[int(t.get(k)) for k in ("v1","v2","v3")] for t in triangles],
                                process=False)
            assert m.is_volume and abs(m.volume-vol) < .001 and m.bounds[0,2] == 0
        print(name,len(parts),"separate closed parts, minimum 4 mm spacing")


def small(x, y):
    for i,part in enumerate(["Lid","Test-slit-1.50","Test-slit-1.00","Frame"]):
        for j in range(2):
            yield part,x+20*j,y+18*i


if __name__ == "__main__":
    rigid = [("Base30",8,8), ("Carriage30",8,104)]
    optics = [("Head",69,104), *small(117,104)]
    leaves = [("SideSpring",151,8), ("SideSpring",151,55)]
    write("Rigid-PLA", rigid + optics)
    write("Springs-PETG", [("SideSpring",8,8), ("SideSpring",26,8)])
    write("Centred", rigid + leaves + optics)
    write("Upgrade", rigid + leaves)
    write("Conversion",[("Retrofit-head",8,8),*small(43,8)])
