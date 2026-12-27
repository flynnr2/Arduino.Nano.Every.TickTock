# Adjustable OPB912W55Z pendulum mount

For a preloaded adjuster, use the [spring-loaded version](Spring.md). It
uses the same carriage, a revised base and an M3 × 35 screw. The instructions
below cover the original M3 × 30 version without a spring.

A two-piece, single-axis stage for a flat clock shelf. The fork points up.
The sensor slides **±5 mm along the swing**. Position the whole base to centre
the flag across the fork. A metal M3 screw moves the carriage, and two separate
screws lock it. The base has four weight trays and four optional fixing holes.

![Assembly with the screw drive on the left, sensor on the orange carriage and leads exiting right](Assembly.png)

## Check the clock first

The footprint is **116 × 72 mm**. Allow room on the left for a straight 2.5 mm
hex key, on the right for a slack lead loop and above for the lock screws.
Rotate the whole mount 180° if the opposite end is easier to reach.

From the bare shelf, the flange seats at 12.80 mm, the slot floor is at
**14.83 mm**, the beam centre is at **20.81 mm** and the sensor top is at
**23.60 mm**. A flag reaching down to about **18 mm** at centre would have
3.17 mm below it and cover the beam centre by 2.81 mm. This is a starting
example. Measure the actual tip, its motion and the clearance under the bob.
The flag must enter the fork without any other part of the pendulum hitting it.

The slot is 9.53 ± 0.25 mm wide. Allow for side motion, alignment error and
twist as well as flag thickness. A useful first check for clear space per side
is 4.64 mm minus half the flag thickness, maximum side wander and absolute
offset from centre. Leave a real margin. Gently check the full sweep by hand.

Open [ClockFit.scad](ClockFit.scad) beside both STLs. Set the flag dimensions
and press F5 to see the swept volume and read clearances in the console.
The sweep is a rectangular approximation. If the flag is too high, set
`spacer_mm` to raise the whole mount and F6 to export just the optional spacer.
For example, a 21 mm tip with a 3 mm spacer gives the same relative height as
the 18 mm example. A spacer cannot help if the flag is already too low.

## Files for the printer

- [Fitting guide](Fitting-guide.pdf) is the one-page workshop sheet.
- [Exploded assembly](Exploded.pdf) shows the fasteners, the drop-in screw
  pocket and a section through the screw axis. [Exploded.step](Exploded.step)
  separates the same 15 parts for inspection in Onshape. Gold highlights the
  standard M3 drive nut. Run `python exploded.py` after `python mount.py` to
  regenerate the separated STEP.
- [Carriage.stl](Carriage.stl) and [Base.stl](Base.stl) are the two prints.
  Both are oriented for the bed. Print one each, at 100% scale in mm.
- [Stage.step](Stage.step) contains just the two named solids in position for
  Onshape. [Base.step](Base.step) and [Carriage.step](Carriage.step) are
  separate parts with their own undersides at Z = 0.
- [Fit-reference.step](Fit-reference.step) adds a simplified sensor and
  hardware for checking space in an assembly. The leads are omitted.
  The STEP files contain solids without a native Onshape feature history.
- [mount.py](mount.py) is the editable CadQuery source. The OpenSCAD file
  reads its exported meshes. It can change the spacer independently.

## Hardware and printing

Use standard **M3 × 0.5 socket head cap screws**, measured under the head.

- One fully threaded M3 × 30 adjuster. Its cylindrical head should be about
  5.5 mm diameter and 3 mm long. A countersunk head will not seat correctly.
- Two M3 × 10 sensor screws, without washers.
- Two M3 × 12 locks with two 7 mm OD × 0.5 mm flat washers.
- Five ordinary M3 nuts, 5.5 mm across flats and about 2.4 mm thick.

Start with inexpensive PLA on a Bambu A1 in a room-temperature case. Try
plain PETG if the case runs warm. Use a 0.4 mm nozzle, 0.20 mm layers,
four walls, five top and bottom layers and 25% infill. Print flat without
supports. Check the small bridges over the nut pockets in the slicer.
Use the carriage as the first fit test. Clear strings and first-layer flare
from sliding edges, pockets and holes. Check both sensor screws together
before printing the base. If they bind, check the nut float and printed
clearances before tightening anything.

## Assembly

![Exploded parts, screw installation and horizontal section](Exploded.png)

The two fixed faces around the 3 mm head limit its movement along the screw
axis. The 3.4 mm gap leaves 0.4 mm nominal axial play at the head. The top is
open. The lock screws and washers keep the carriage down, which helps keep
the engaged adjuster seated. Lift the screw and carriage out together for
disassembly after removing the locks.

1. Fit two nuts in the underside of the carriage. Lead both bundles down
   and to the right along the open centre. Fit the sensor with the 10 mm
   screws. Snug gently and check both screw tips are recessed so they cannot
   scrape the base.
2. Drop a nut edge-on into the rectangular pocket on top of the crossbar,
   with a corner down and two flats against the sides. Run the long screw
   in from the left. Leave 16 mm of exposed shank from the underside of
   the screw head to the left face of the carriage.
3. Lower the carriage between the guides while dropping the head into the
   3.4 mm gap in the fixed support. The socket faces the access hole on the
   left. Align both triangular pointers with the longest marks. Lead the
   wires down the shallow trough, clear of the screw tip and sliding faces.
   Nominal space under the moulding is 5.57 mm to the trough floor. Check
   the real wire bend and leave slack for the full travel.
4. Put the last two nuts underneath the base. A sliver of removable tape
   can hold them during assembly. Fit the 12 mm locks through the washers
   and slots from above. Check that the tips stay above the shelf. Leave
   the locks just loose enough to slide, with the carriage held down.
5. Try equal stacks of coins or washers up to 25 mm diameter in the four
   26 × 26 × 8 mm trays. Keep stacks below the rim and stop them rattling
   with a dab of removable putty. Anchor the cable beyond the slack loop.
   On a suitable sacrificial board the four Ø3.8 through holes take small
   pan heads up to about Ø6.5 on a 38 × 65 mm pattern. Use a length suited
   to the board and 4.8 mm deck. Avoid drilling a clock case or putting
   Blu Tack directly on a valuable finish.
6. With the clock stopped, centre the flag across the slot by moving the
   base. Set the side screw with a hex key. Each engraved interval is 1 mm.
   Clockwise viewed from the socket moves the sensor towards the key.
   One turn gives 0.5 mm and a quarter-turn 0.125 mm **after play is taken
   up**. Approach the final position from the same direction each time.
   Watch both pointers for skew. Stay within the end marks. Snug both locks
   alternately, then recheck position, wire slack and the complete swing.

The timing display can help compare settings. Equal open times do not prove
geometric centring. Make a small known adjustment to establish direction,
then allow the displayed average to settle before comparing results.

## Model and verification

The [TT Electronics W-series drawing, Rev C, page 2](https://www.ttelectronics.com/TTElectronics/media/ProductFiles/Datasheet/OPB900-913.pdf#page=2)
shows Ø3.18 ± 0.13 holes at 25.40 ± 0.25 centres. The 2.54 ± 0.25 mm
mounting ears and 2.03 ± 0.13 mm slot floor are different heights. The
optical axis is nominally 2.79 mm below the 10.80 mm top, relative to the
flange seat. The 17.8 mm opening clears the 16.38 ± 0.13 mm lower moulding.
The reference body conservatively fills the arch beneath the sensor.

Run `python mount.py` in this folder with Python 3.12, CadQuery 2.8.0,
trimesh 5.2.6 and SciPy installed. This rewrites the STEP and STL files.
X follows the swing, Y follows the beam, Z is up. The mid-travel beam
projects onto the origin, 4 mm right of the base centre.

The generator reimports the STEP solids, checks the meshes for a single
closed volume and checks for solid interference at 1 mm intervals from
−5 to +5 mm. Hardware uses smooth shanks and nominal dimensions. These
checks exclude wires, printing error, play, elastic deflection and the actual
clock. No physical print, fit or repeatability test has been done.
