# Wide30 shared carriage

Print [Shared-8.3mf](Shared-8.3mf) once. This is one stage for both sensors. Leave the base, carriage and side spring together. The OPB912W55Z bolts directly to the carriage. The TSAL6100 and OPL561 travel together in the removable Wide30 head.

![A1 plate with eight parts](Layout.png)

## Print and check

Load the eight objects at 100% in millimetres. Centre the group on the A1 as illustrated. Use one black PLA verified opaque to the actual 940 nm emitter, a 0.4 mm nozzle, 0.20 mm layers, four walls, five top and bottom layers, 25% infill and no supports. The file contains geometry only. Allow roughly 2½–4 hours for the plate pending slicing. Check for continuous paths along both 1 mm spring arms. Check the PLA spring for cracking or permanent set after use.

Leave both 10 × 12 × 1.8 mm inserts flat. Keep brim and supports out of the openings. Inspect the first layer and the other eight layers in the slicer. Each 1.50 × 4.00 mm opening has parallel vertical edges and a 2.8 mm lower border. Put this shorter border down in the head.

Keep the nominal width. Backlight both prints, align their bottom and side edges and check the openings coincide. Clear strings and any first-layer lip only. A smooth 1.50 mm gauge pin should pass without force if the print reaches nominal width. A pass gives a lower bound, so also check the edges and centre under magnification. For a repeatable width error, correct the width symmetrically on the inserts and recheck. Taking 0.10 mm off one edge alone shifts the centre by 0.05 mm. Check the actual detector for clean, repeatable transitions in both swing directions.

## Hardware

- Fit 13 standard M3 nuts (5.5 mm across flats, 2.4 mm thick). Six fit under the base, six under the carriage and one edge-on in the drive. Use ten 3.2 × 7 × 0.5 mm flat washers in the drive, spring and lock stacks.
- Use one fully threaded M3 × 35 socket cap and a D11070 drive spring, two M3 × 12 socket locks, two M3 × 20 socket caps with D20800 vertical springs and two M3 × 10 socket caps for the printed side spring.
- Use two M3 × 10 socket caps for the OPB and four M3 × 10 90° countersunk screws for Wide30. Neither head uses washers. Keep each set with its head. Use four 2 × 6 mm thread-forming pan heads for the lids, head diameter at most 3.8 mm.

## Fit the stage once

1. Put the adjuster on the left and the rail at the back. Check the carriage runs flat with both rear pads on the rail. Capture the six carriage nuts with a small dab of removable adhesive at the pocket sides, clear of the threads and bearing faces. Let it set. Check the unused nuts stay put when inverted. Check both sensor screw sets for recessed tips before assembling the stage.
2. Tape the six base nuts in place temporarily. Fit the drive nut corner down. Slide a washer, D11070 and washer onto the drive screw. Engage the nut and leave 26 mm from under the head to the moving crossbar. Control the spring, slide the head-end washer towards the carriage to clear 5.6 mm of shaft and lower the head into its pocket at +5. Both washers and spring sit on the carriage side of the fixed wall.
3. Fit the short locks with one washer each at front left and rear right. Loosen just enough to slide. Move to zero. Seat the carriage against the rear rail. Set the side spring tips towards the carriage, with one washer under each foot screw. Advance the foot evenly by 0.30 mm beyond first contact, about 0.50 mm total gap at the front fence. Snug the foot screws.
4. At front right and rear left fit a washer, D20800, washer and tall screw. Set 8.0 mm clear between washer faces. Keep the two tall screws at that setting. Check for binding and rocking over ±5 mm, then snug only the short locks. Secure any ballast in the four trays. The four Ø3.8 mm mounting holes are on 42 × 82 mm centres.

## Change heads

Stop the pendulum, power down and leave both locks engaged. Disconnect the fitted head and remove only its mounting screws. Keep the appropriate emitter resistor with each head and connect one output at a time.

![OPB on the shared carriage, wire bundle omitted, red line indicates the nominal infrared beam](OPB-mounted.png)

**OPB912W55Z** uses the two centre holes on 25.4 mm centres. Route the five leads through the open slot to the right before seating the flange. Spread the wires into one loose layer. Leave a slack loop and anchor it on the stationary side. The nominal depth below the moulding is 3.77 mm over the recessed bed. Check the actual bend, strain relief and full travel before tightening. Stop if the wires lift the flange, rub or bias the carriage. See the [W-series drawing, page 2](https://www.ttelectronics.com/TTElectronics/media/ProductFiles/Datasheet/OPB900-913.pdf#page=2).

**Wide30** uses the four outer holes. Seat the emitter dome inward in the V and the OPL561 lens towards the gap with leads to the right. Use soft pads under the lids to hold both optics against their seats. Tighten the four head screws diagonally and check they sit flush. Seat both slits fully, against the left and gap-side faces, and secure the tabs against movement. See the [circuit](../Circuit.svg).

**After every exchange**, check the entire sweep by hand. The OPB gap is 9.53 mm and the Wide30 gap is 30 mm. Nominal beam heights above the shelf are 20.81 and 20.80 mm respectively. The floors are at 14.83 and 16.00 mm. Check the flag clears each floor and both walls. Recheck the trigger point and adjust with the short locks released if needed. Nominal centres do not guarantee interchangeable timing.

The STEP files show the same stage with each sensor fitted. The CAD check samples rigid interference at 1 mm intervals over ±5 mm and checks a 10 × 2.5 mm routing corridor. It does not simulate individual wire bends, spring forces or print tolerances. This prototype has not been physically tested.
