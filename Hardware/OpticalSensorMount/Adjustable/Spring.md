# Spring-loaded OPB912W55Z mount

[Workshop sheet](Spring-guide.pdf) · [Onshape assembly](SpringAssembly.step) · [Two-part print plate](SpringPlate.3mf)

![Installing the spring on the adjuster and seating the screw in the fixed support](Spring-drive.png)

## What changes

The spring pushes the carriage away from the key. This keeps the head against
the slotted wall, the nut against one side of its pocket and the threads loaded
on one flank. That bias takes up play as long as the spring can overcome slide
friction and cable drag. The carriage locks still secure the final setting.

Use **SpringBase** with a **fully threaded M3 × 35** socket cap screw. The
support has moved 5 mm towards the key. Keep the original carriage. The screw
tip, 116 × 72 mm footprint, 20.81 mm nominal beam height, 23.6 mm overall
height and ±5 mm travel are unchanged. The original base would leave just
5 mm between the washers at the tight end, below the 6.4 mm catalogue load
point for this spring. Do not fit this spring to the original 30 mm drive.

## Print and buy

Use [SpringPlate.3mf](SpringPlate.3mf) or the separate [base](SpringBase.stl)
and [carriage](Carriage.stl). If you already printed the carriage, print only
the base. The 3MF is geometry only. Select the A1 and PLA profile in Bambu
Studio. Start with a 0.4 mm nozzle, 0.20 mm layers, four walls, five top and
bottom layers, 25% infill and supports off. Inspect the pocket roofs in the
slicer. Clean the bed edges, guide faces and nut pockets before fitting.

- One [Springmasters D11070](https://www.springmasters.com/shop/d11070/)
  compression spring, 24 mm free length, 5.4 mm outside diameter, 0.4 mm
  wire and nominal rate 0.25 N/mm. [Febrotec 0D11070](https://www.febrotec.com/en-GB/compression-springs/compression-springs/0d11070)
  lists 4.6 mm inside diameter, 4.57 mm block length and 4.36 N at 6.4 mm.
- One fully threaded M3 × 0.5 × 35 socket cap screw, cylindrical head
  about 5.5 mm diameter × 3 mm long. Use a 2.5 mm hex key.
- Four flat M3 washers, 3.2 mm bore × 7 mm OD × 0.5 mm thick. Two seat
  the spring and two go under the lock screws.
- Two M3 × 10 sensor screws without washers and two M3 × 12 lock screws.
- Five ordinary M3 nuts, 5.5 mm across flats and approximately 2.4 mm thick.

## Assembly

1. Check the carriage slides freely between the guides before fitting the
   spring. Put two nuts under the carriage. Fit the sensor with the 10 mm
   screws and feed the wires to the right. Check the screw tips are recessed.
2. Drop the drive nut edge-on into the crossbar, corner down. Slide a washer,
   the spring and a second washer over the long screw. Thread it into the nut
   from the left. Leave **26 mm under the head to the crossbar** for fitting
   at the rightmost mark. The centre setting is 21 mm.
3. Push the washer nearest the head towards the carriage until there is
   about 5.6 mm of clear shaft under the head. Lower the head into its pocket
   and the shaft into the open slot together, carriage at +5 mm. Release
   the washer against the **carriage side** of the fixed wall. Both washers
   belong to the right of that wall. Check the spring ends sit flat.
4. Fit the remaining nuts under the base. Insert the two lock screws with
   their washers through the slots. Leave them just loose enough for sliding.
   Turning clockwise from the key end pulls the carriage towards the key.
   Stay between the end marks. Hold the spring under control when lifting
   the assembly out for service.
5. Set the whole base to centre the flag across the fork. Secure the base
   with restrained ballast or the four fixing holes on a suitable board.
   Leave slack in the wires. With the clock stopped, check that the flag
   interrupts the beam and clears the slot floor at 14.83 mm, both fork
   towers and all hardware over the full sweep.

## Accuracy check

The spring spans 20 mm at +5, 15 mm at centre and 10 mm at −5. Nominal
force is 1.00, 2.25 and 3.50 N respectively, calculated from the free length
and catalogue rate. The weakest return force is at +5. If the slide sticks
there, ease the locks, check cable drag and remove high spots on the guides.

One full turn advances 0.5 mm. A 60° turn advances about 0.083 mm. These
are nominal increments. To check repeatability, fix a dial indicator to the
same board and touch the carriage near the beam line, parallel to the screw.
Approach the same marked screw angle near centre from both directions five
times, staying within one turn of the target. Note the spread before and
after snugging both locks alternately. If the two directions disagree,
finish clockwise against the spring. If tightening shifts the reading,
check for rocking, skew and uneven washer seating.

## CAD checks

[SpringBase.step](SpringBase.step) and [Carriage.step](Carriage.step) are
the two printable solids. The 18-part STEP assembly also includes simplified
hardware, sensor and coil at centre. Gold distinguishes the drive nut.
The helix illustrates the spring. Its end coils and the smooth screw shanks
are simplified. Do not print the hardware.

Run **python preload.py** alongside **mount.py** with Python 3.12, CadQuery
2.8, trimesh 5.2.6 and SciPy. This regenerates the revised base STL and STEP
and the assembled STEP. The original carriage files are reused. Checks cover
solid interference at 1 mm intervals over the travel, a Ø6 mm clearance
envelope around the winding and the drop-in path at +5 with the locks removed.
No physical print, spring force, backlash or repeatability has been measured.
