// OpenSCAD companion for the OPB912W55Z stage. All dimensions in mm.
// Keep both STLs alongside this file. F5 shows the fit. F6 exports ONLY
// the optional spacer when spacer_mm > 0. Edit mount.py for the stage itself.
spacer_mm = 0;         // [0:0.2:16]
adjustment = 0;        // [-5:0.25:5]
flag_tip_z = 18;       // lowest point of flag above the clock shelf
flag_thickness = 1.0;  // across beam, including any tabs
flag_width = 6;        // in swing direction
flag_offset = 0;       // static offset from the middle of the fork
side_wander = 0.5;     // worst lateral movement each side
sweep = 35;            // half travel of flag centre at gate height
$fn = 64;

module rounded_plate(w,d,r,h) {
    hull() for (i=[-1,1], j=[-1,1])
        translate([i*(w/2-r),j*(d/2-r),0]) cylinder(r=r,h=h);
}

module spacer(h) {
    difference() {
        translate([-4,0,0]) rounded_plate(116,72,5,h);
        translate([-4,0,-1]) rounded_plate(90,52,6,h+2);
        for (x=[-23,15], y=[-32.5,32.5])
            translate([x,y,-1]) cylinder(d=4.2,h=h+2);
    }
}

module sensor() {
    color("#20252A") translate([adjustment,0,12.8]) {
        difference() {
            rounded_plate(6.35,30.99,3.15,2.54);
            translate([-4,-4.765,2.03]) cube([8,9.53,1]);
            for (y=[-12.7,12.7]) translate([0,y,-1]) cylinder(d=3.18,h=5);
        }
        for (y=[-7.05,7.05]) translate([0,y,5.4]) cube([6.35,4.57,10.8],center=true);
        translate([0,0,-4.83/2]) cube([4.83,16.38,4.83],center=true);
    }
    color("red") translate([adjustment,0,20.81])
        rotate([90,0,0]) cylinder(d=1.27,h=9.53,center=true);
}

assert(spacer_mm >= 0 && abs(adjustment) <= 5);
if (spacer_mm > 0) color("silver") spacer(spacer_mm);
if ($preview) {
    translate([0,0,spacer_mm]) {
        color("#236369") import("Base.stl");
        color("#ED922D") translate([adjustment,0,4.8]) import("Carriage.stl");
        sensor();
    }
    // Conservative rectangular sweep. Check the actual curved path in the case.
    color("skyblue",.35) translate([0,flag_offset,flag_tip_z+13])
        cube([2*sweep+flag_width,flag_thickness+2*side_wander,26],center=true);
    echo("Tip above nominal slot floor",flag_tip_z-spacer_mm-14.83);
    echo("Beam centre above tip",spacer_mm+20.81-flag_tip_z);
    echo("Worst side gap for 9.28 mm slot",4.64-abs(flag_offset)-side_wander-flag_thickness/2);
} else assert(spacer_mm > 0, "For spacer export, set spacer_mm above zero. Use F5 for fit.");
