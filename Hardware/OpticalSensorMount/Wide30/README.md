# Wide30 pendulum photogate with spring preload

[Workshop guide](Workshop.pdf) · [Exploded drawing](Exploded.pdf) · [Exploded STEP](Exploded.step) · [Centred assembly](Assembly.step) · [Original stage conversion](Retrofit.step) · [Circuit and bench tests](Circuit.md)

For both the OPB912W55Z and the Wide30 head on **one carriage**, use the [eight-piece shared stage](Shared/README.md). Its single print plate and assembly instructions are self-contained.

**Centred stage, revision 2.** The drive spring biases the screw and nut along X. A red two-arm spring pushes the carriage against one straight reference rail in Y. Two small vertical springs keep the carriage seated in Z while the separate locks are released. The retrofit remains a head for the earlier adjustable stage.

The two optics and both slit guides share one print. Adjusting the screw moves them together. The **30 mm** dimension is the clear space between the inner walls. The nominal slit planes are 32.8 mm apart and the two lens tips are about 42.1 mm apart. The red line illustrates invisible IR. Colours distinguish parts, and the short leads show exit directions.

![Centred stage, four ballast trays, screw drive at left, diagonal locks and two removable masks](Assembly.png)

## Choose the build

**Two separate material runs for a new centred stage.** Print [Rigid-PLA.3mf](Rigid-PLA.3mf) in plain black PLA verified opaque at 940 nm and [Springs-PETG.3mf](Springs-PETG.3mf) in unfilled PETG. These two plates together give the same parts as Centred.3mf, including a spare side spring. Use one route only. Set the filament profile in the slicer.

**Upgrading a centred Wide30?** Use [Upgrade.3mf](Upgrade.3mf). Replace the base and carriage together and fit one of the two side springs. Keep the spare flat and unloaded. Reuse the existing optical head, masks, lids and flush screws. The new base has six underside nut pockets and the new carriage has four long slots. Replace the 30 mm drive screw. The original two lock screws remain in service.

For a complete build, load [Centred.3mf](Centred.3mf) or [Conversion.3mf](Conversion.3mf) as separate objects. Both complete plates include two lids, a pair of each printed test width and two empty frames. These are geometry-only files. Select the printer, filament and slicing settings locally. The separate STLs below are useful for a first fit test or spare parts.

**Centred stage, recommended.** Print one each of [Base30](Base30.stl), [Carriage30](Carriage30.stl), [SideSpring](SideSpring.stl) and [Head](Head.stl). Four flush screws pull the head onto a flat carriage that supports both towers. Two diagonal locks straddle the beam. The base measures **137 × 90 mm**. Allow extra room for the key, slack wires and access above. No original printed parts needed.

**Conversion only.** The [spring-loaded OPB912 base](../Adjustable/Spring.md) retains its own X preload if already fitted. The Y and Z springs below require the full centred stage. Keep the [original adjustable base and carriage](../Adjustable/README.md). Print just the [retrofit head](Retrofit-head.stl) in place of the OPB912. Use the original two nuts on 25.4 mm centres and change both sensor screws to countersunk M3 × 10. The beam is **17 mm towards the cable end** from the old beam, so move the base 17 mm towards the adjuster to recover the same centre. Seat the base fixings and ballast first. The towers overhang the original carriage. Check that screw heads at the shelf, wires and weights stay clear at both travel limits. Prefer the centred version if there is room.

![Two-screw conversion with the original slide and the fork offset to leave both locks accessible](Retrofit.png)

**Both builds.** Print two [lids](Lid.stl) and two [1.50 mm test inserts](Test-slit-1.50.stl). Print the [1.00 mm inserts](Test-slit-1.00.stl) if required. For precision masks print two [frames](Frame.stl) per width. All prints are bed-oriented. Use the individual STLs in millimetres at 100%. STEP assemblies contain hardware and component envelopes that must stay separate.

### Check the clock before printing

With the LED closest to you and adjuster to the left, X follows the swing to the right, Y runs from emitter to receiver, Z rises from the shelf. Dimensions apply to both builds without spacers.

- The slot floor is **16.0 mm** above the shelf. The beam centre is **20.8 mm**, within 0.01 mm of the original nominal height. The floor is 1.17 mm higher. An 18 mm tip has 2 mm below it and extends 2.8 mm below the beam centre.
- Allow **28 mm** for the nominal top of the inserts and at least another 9 mm vertically to withdraw them, plus finger or tweezer room. Check actual screw heads, wires and bob clearance. Tip clearance alone is insufficient.
- The clear gap per side is nominally 15 mm less half the maximum projected flag thickness, side wander and absolute centring error. Include twist. Measure the printed gap. Check the whole sweep gently with the clock stopped.

## Hardware and printing

For a complete centred stage use the following parts, plus the [electrical BOM](Circuit.md).

All M3 screws have 0.5 mm pitch. Socket lengths exclude the head. Countersunk lengths include it.

- **X drive** — one fully threaded M3 × 35 socket cap, Ø5.5 × 3 head, and one [Springmasters D11070](https://www.springmasters.com/shop/d11070/) compression spring, 24 mm free, Ø5.4 outside, 0.4 wire, nominal 0.25 N/mm.
- **Z hold-downs** — two M3 × 20 socket caps and two [Springmasters D20800](https://www.springmasters.com/shop/d20800/) stainless compression springs, 8.7 mm free, Ø4.32 outside, 0.32 wire, nominal 0.42 N/mm. These are the tall pair.
- **Final locks** — two M3 × 12 socket caps. **Y spring foot** — two M3 × 10 socket caps.
- **Head** — four M3 × 10 **90° countersunk** screws with approximately Ø6 heads.
- **Total nuts and washers** — eleven ordinary M3 nuts (5.5 across flats × 2.4 thick) and ten flat washers (3.2 bore × 7 OD × 0.5 thick). Use two washers per metal spring, one per lock and one per side spring screw. Four head nuts and one drive nut travel, six nuts stay under the base.
- Four 2 × 6 mm pan head thread-forming screws for plastic, head Ø3.8 or smaller. The Ø1.7 pilot is 6.4 deep under a 1.6 lid. Test on scrap and match the pilot to the screw maker. Do not force it. Use small soft foam pads and polyester shim stock to hold the parts against their locating faces.
- Optional mounting screws to suit a sacrificial board, head Ø6.5 or smaller. The four Ø3.8 holes are on a **42 × 82** pattern through a 4.8 deck. The four **28 × 28 × 8** trays take secured stacks of washers or coins up to Ø27 below the rim.

### Filament and sliding fit

For a room-temperature clock, start with plain PLA on both the base and carriage. The priority is keeping the bearing strips flat and the reference rail straight. As a comparison, the published XY bending moduli are 2,750 MPa for [Bambu PLA Basic](https://store.bblcdn.com/s7/default/3df0c03989c349d082e758e5d62c813b/Bambu_PLA_Basic_Technical_Data_Sheet_bf3411ce-be39-4db7-9669-1b4671d2196b.pdf) and 2,050 MPa for [Bambu PETG HF](https://store.bblcdn.com/s6/default/20423d7f839c4a66b9712508549c68b4/Bambu_PETG_HF_TDS.pdf). These are stiffness measurements on solid test specimens. They do not predict friction or the stiffness of this 25% infill print. For the slender spring arms, try [plain PETG](https://help.prusa3d.com/article/petg_2059) for its flexibility.

Start with the head, lids and test inserts. Use black filament verified opaque at 940 nm for the head, covers and inserts. A black appearance is no guarantee. Check a sample between the powered parts. Use a 0.4 mm nozzle, 0.2 mm layers, four walls, five solid top and bottom layers, 25% infill and no supports. Inspect the 4 mm window bridges, nut pockets and blind drive bore in the slicer. Clear strings and first-layer flare. Check flatness on a reference surface. A warped head couples changes in screw tension into the alignment.

Use a smooth build surface for the carriage underside if available. Keep the two bearing strips and rear rail clean and dry for the first trial. With the drive and springs removed, check for rocking or a tight spot by hand across the full stroke. Remove only local high spots. Rounding a guide pad or sanding one strip lower can introduce skew. Repeat after each spring is added to isolate the source of any drag.

Print the side spring flat, as supplied. Try unfilled PETG for this replaceable part. If printing the full plate in PLA, inspect the spring for cracking or permanent set and reprint separately if necessary. Check the slicer lays continuous paths along both 1 mm arms, particularly where they meet the centre. Keep the seam away from the two rounded tips. Print the carriage with its broad underside on the bed. Remove any flare at the bottom edge of the two rear contact pads. Check the base on a flat surface after adding ballast or screws.

## Seat the optics

![Exploded head showing LED, sideways receiver, mask pairs and removable lids](Exploded.png)

1. Wire the parts first with flexible leads. Keep joints and the receiver bypass capacitor outside the pockets. See [Circuit.svg](Circuit.svg) for polarity. The existing OPB912 red-lead resistor stays with the old sensor.
2. Lay the [TSAL6100](https://www.vishay.com/docs/81009/tsal6100.pdf#page=4) dome inward in the 90° V. Bring the flange forward to the shoulder. Keep its flat away from the V contact lines. The nominal Ø5 barrel sets the axis, while the Ø5.8 flange sits in relief. Put soft foam over the barrel, clear of the lens. The nominal lid gap is 1.5 mm over the barrel.
3. Lower the [OPL561](https://www.ttelectronics.com/TTElectronics/media/ProductFiles/Datasheet/OPL530-550-560.pdf#page=2) into the opposite pocket with the raised lens towards the LED and leads pointing right. Seen from the LED, the pins are 3, 2, 1 from top to bottom. The lens is **1.22 mm from the left end** and 2.22 mm above the bottom. Push the body down, left against the short stop and forward against the lens relief. Slip a trimmed shim behind it to take up the nominal 0.63 mm depth allowance. Leave the convex lens untouched. The nominal gap above the body is 1.77 mm.
4. Fit small pads cut from approximately 2 mm soft foam under both lids. Trim to give gentle downward pressure without bowing the lids or stressing the leads. Snug each pair of screws evenly. Check the parts stay seated when the leads flex. A small removable dab of neutral-cure adhesive at the rear can restrain the wires after testing. Keep the slots, windows and datum faces clean.

## Change the aperture without moving an optic

![Frame and foil separated above the receiver track. The foil faces the gap.](Slits.png)

The **10 × 12 mm** inserts lower vertically into 10.6 × 2.2 mm tracks. A full-depth seat leaves 3.2 mm showing above the track walls. The opening centre is **5 mm from the left and 4.8 mm from the bottom**. Mark the top edge. An upside-down insert misses the beam. Leave the covers on during exchanges.

1. Establish a working signal with bare tracks, then try the one-piece 1.50 mm inserts. Their printed width and IR opacity need checking. A narrower slit reduces available light. Test the receiver side alone before adding a second narrow slit.
2. For a metal mask, cut matte opaque 0.1–0.2 mm shim to the finished outlines. Each DXF is **one** 10 × 12 plate with a 4 mm high window, in mm. Make two matched copies. Compensate kerf in CAM. Check the actual width and remove burrs. Choose [1.50](Slit-1.50mm.dxf), [1.00](Slit-1.00mm.dxf), [0.50](Slit-0.50mm.dxf) or [0.25 mm](Slit-0.25mm.dxf).
3. Bond the plate to the 1.6 mm frame with a thin film at the perimeter. Match all outer edges, with the short 2.8 mm border below the opening. Alternatively lay two straight metal strips across the frame with a feeler gauge between them. For a 0.50 mm gap the inside edges lie at 4.75 and 5.25 from the same side. Centre the gap, bond, remove the gauge and trim the perimeter flush. Check parallelism against a backlight. Keep the complete stack about 1.8–1.9 mm thick.
4. Put both metal faces **towards the gap**. From the LED end press each insert down, towards the adjuster (−X), and against the gap-side wall. Take up free play with narrow removable shim strips on the right edge and behind the outer margin, clear of the window. With a nominal 10 × 1.8 insert there is 0.6 mm sideways and 0.4 mm in depth to take up. Fit to the print. Secure the exposed tab with removable tape. Never rely on a loose fit for timing. Check for movement when gently tapped.

## Assemble the centred stage

[Two-page exploded drawing](Exploded.pdf) · [Drive section and nut positions](Drive-and-settings.png) · [51 separate solids for Onshape](Exploded.step)

![Exploded Wide30 assembly and enlarged hold-down, lock, side spring and optical head fasteners](Exploded-assembly.png)

The drawing shows one example of each vertical stack. Six nuts fit under the base, four under the carriage and the gold drive nut fits edge-on in the crossbar. The exploded STEP preserves the installed spring shapes and separates the parts for inspection. Print the relaxed SideSpring.stl.

![Axial spring and the two washers between the fixed support and the moving crossbar](Drive.png)

1. With the LED towards you and adjuster left, the **back rail** is the only side reference. Check that the carriage slides on the two strips beside the recessed centre and both small rear pads touch the rail. Remove high spots if the carriage rocks. Tape six nuts into the bottom of the base temporarily. Fit four more under the carriage. Secure the head with the four countersunk screws, tightening diagonally. Check screw tops are flush and tips recessed.
2. Insert the drive nut edge-on, corner down. From the left, thread a washer, D11070, then another washer onto the M3 × 35. Engage the nut. Leave **26 mm from under the head to the crossbar** for installation at +5. At zero this becomes 21 mm. Control the compressed spring as you work.
3. Push the washer nearest the head towards the carriage until 5.6 mm of shaft is clear below the head. Lower the carriage against the rear rail, pointer at +5. Drop the head into its pocket with the shaft in the open slot. Both washers and the coil must be on the **carriage side** of the fixed slotted wall. Release the washer. Fit the two short M3 × 12 locks with one washer each, front left and rear right. Back them off just enough for sliding. Move to zero.

### Set the lateral preload

![Red removable spring, two contact tips, central mounting slots and front gauge fence](Side.png)

4. Place the red spring flat on the deck with its slotted foot against the little front fence and rounded tips facing the carriage. Fit the two M3 × 10 socket caps with washers loosely. At zero the tips should initially clear by about 0.2 mm. Hold the carriage against the rear rail. Slide the foot towards the carriage until both tips just touch. Measure the gap behind the foot with a feeler gauge.
5. Increase that gap by **0.30 mm** to bend both arms gently. Nominal total gap is **0.50 mm**. Set both ends of the foot equally with a gauge, snug both screws, withdraw the gauge and check both pads stay against the rear rail throughout travel. If it sticks, reduce the added deflection in 0.05 mm steps. If either tip floats, square the foot and check the print. Do not force the arms beyond their slots. A change in spring force with time or temperature is possible. Inspect and replace if the spring takes a set.

### Set the vertical preload

![One vertical spring trapped between flat washers. The shorter diagonal pair locks the stage independently.](Vertical.png)

6. Fit the two tall M3 × 20 assemblies at **front right and rear left**. From the deck upwards the stack is carriage, washer, D20800, washer, screw head. Keep each small coil centred on both washers. Turn the screw until the clear distance **between the washer faces is 8.0 mm**. Equivalently, the underside of the screw head is 9.0 mm above the carriage wing with the specified washers. Check the tips are recessed and both nuts engaged. Mark the screw positions. Leave these settings alone during routine adjustment.
7. Fit the cables with slack loops. Keep the receiver wires above the short rear-right lock and clear all four vertical screw positions. Check for drag, lift and spring return with the clock stopped. Tighten **only the short locks** alternately to hold the setting. Never tighten the tall screws as clamps. Remove the side spring and vertical hardware before lifting the carriage, controlling the drive spring.

## Check preload and alignment

- **Return.** The X spring spans 10, 15 and 20 mm at −5, 0 and +5. Calculated forces are 3.50, 2.25 and **1.00 N**. Each vertical spring contributes about **0.29 N** at 8.0 mm. Side force depends on filament, print and deflection. The return is weakest near +5. Test reversals there with slack cables. If the pointer stalls or motion jumps, check the locks, cable pull, bed, spring seats and side force before adding any pressure. Check that the drive head stays seated when reversing.
- **Yaw and lift.** Inspect both rear contacts at −5, 0 and +5. Press each carriage corner gently and check for rocking. Measure at the two ends of the head with a dial indicator parallel to X. Repeat the same setting from both directions five times, before and after locking. A changing difference between ends suggests yaw. Vertical movement under the indicator suggests lift or rocking. Correct the cause before using the mount for precision timing.
- **Position.** Centre the flag across the gap by moving the base. Anchor or ballast it. Use a 2.5 mm hex key from the left. Clockwise pulls the carriage towards the key. One turn feeds 0.5 mm. Stay within ±5 mm on the rear scale and finish clockwise if reversal readings differ. The scale and screw pitch give nominal movement only.
- **Optics.** Perform the [current and signal checks](Circuit.md#set-the-led-current-with-the-masks-installed). For a repeatability test put a stationary straight opaque edge across the gap on a bench. Advance from the same side to the switching point and read actual carriage position with a dial indicator. Repeat near the LED, at the centre and near the receiver, keeping the edge square. A systematic change across the gap suggests yaw, a shifted slit or optical asymmetry. Repeat after locking and after five mask swaps. Compare the spread with your timing budget using position error divided by measured crossing speed. Recheck with the real flag before logging.

## CAD and validation

Run `python wide30.py` here with Python 3.12, CadQuery 2.8.0, trimesh 5.2.6, SciPy and ezdxf 1.4.5. The [source](wide30.py) imports the neighbouring [adjustable stage model](../Adjustable/mount.py) and [spring helpers](../Adjustable/preload.py) for hardware, the original stage and export checks. It regenerates the STL, STEP and DXF files. The illustrations and workshop guide are separate.

Run `python plates.py` after regenerating STLs to repack the five 3MF files. The [plate generator](plates.py) checks separation, reloads the packaged geometry and compares volumes.

Run `python wide30_exploded.py` after regenerating Assembly.step to rebuild Exploded.step. The [exploded model generator](wide30_exploded.py) checks for interference and compares the volumes of all 51 solids with the assembled STEP.

The build reloads individual STEP and STL parts and checks for single solids, closed volumes, flat placement and volume agreement. It checks the assembled solids for interference, a 29.98 mm wide flag envelope above the floor, Ø4 vertical lock access, straight mask removal and a Ø0.44 central path with nominal 0.50 mm masks. Both stages are checked at 1 mm increments from −5 through +5. The centred checks include the drop-in path, washer stack, spring envelopes, tool paths and guide contacts. The assembly STEP shows the side spring flexed using an approximate cantilever curve. Its STL and individual STEP are relaxed. The metal coils are illustrative, with simplified ends. No optical power or timing performance is inferred from that ray. Fasteners are simplified. Leads, pads, adhesive, shims, printer error, elastic motion and the actual pendulum still require physical checks. **Prototype only. No physical print, spring force, friction, backlash, repeatability or optical test has been performed.**
