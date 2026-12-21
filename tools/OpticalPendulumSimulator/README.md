# Optical pendulum simulator

Use a second board to feed repeatable synthetic photogate pulses into a Nano
Every carrier for bench testing.

Open [OpticalPendulumSimulator.ino](OpticalPendulumSimulator.ino) in the
Arduino IDE, select **Arduino UNO R4 WiFi**, and upload the sketch. With
both boards powered off, leave J3 empty and JP5 open on the Reviewed A.11
carrier. Disconnect and insulate the photogate's blue signal wire, then
connect **D6 to J1 pin 4** and **Uno GND to J1 pin 5**. The photogate's other
four wires can stay connected if it needs to stay powered. Power each board
through its own USB port. For other revisions, check the
[carrier guides](../../Hardware/NanoEveryCarrier/README.md).

To compile from the repository root with Arduino UNO R4 Boards 1.6.0 installed, run

```sh
arduino-cli compile --fqbn arduino:renesas_uno:unor4wifi tools/OpticalPendulumSimulator
```

At power-up the Uno emits one 1,250 µs HIGH pulse per second. Commands use
USB Serial at 115200 baud with a newline.

| Command                                                                    | Effect                                                                                                  |
| -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| `run <interval_us> <width_us> <drift_ppm_per_hour> <jitter_us> <seed>`     | Set the current profile's base timings, drift and seeded passage jitter, then start a fresh run.        |
| `run`                                                                      | Restart the current settings, including wobble phase and jitter sequence.                               |
| `synchronome on`                                                           | Select the rounded 30-swing Synchronome shape, with a 25.1 ms base blocked width.                       |
| `synchronome off`                                                          | Select the uniform profile. Each profile remembers its own last base timings until reset.               |
| `beat <interval_offset_us> <width_offset_us>`                              | Add and subtract alternate offsets in the swing intervals and pulse widths. `beat 0 0` clears them.     |
| `wobble <slot> <hz\|swing> <frequency> <interval_peak_us> <width_peak_us>` | Add a sinusoid in slot 1–3. Use Hz for elapsed time or cycles per swing for a crossing-locked repeat.   |
| `wobble <slot> off` or `wobble clear`                                      | Disable one oscillator or all oscillators.                                                              |
| `panel on` or `panel off`                                                  | Show or blank the status panel while output continues.                                                  |
| `status`, `help`, `stop`                                                   | Show settings, show command help, or hold D6 LOW.                                                       |

Changing settings restarts the pulse train. Drift, jitter, beat offsets
and wobble slots apply to either profile. Drift changes the nominal
interval, while seeded jitter displaces a whole pulse. Each wobble slot
can modulate the interval between pulse midpoints, the blocked width,
or both. Amplitudes are **peak microseconds** and may be fractional or
signed. Use a negative amplitude to reverse that channel's phase.
Reset the Uno before starting each recipe below.

## Onboard status panel

**U** shows the uniform base profile and **S** shows the Synchronome
profile. Two pause bars indicate stopped output and **!** indicates a
pulse-timer error. The upper-right wave marks an enabled wobble slot.
The lower-right dot flashes at each crossing and appears steady when
crossings are less than 80 ms apart.

Send `panel off` to blank the LEDs or `panel on` to restore them while
the pulse train continues. The matrix uses its own lower-priority scan
timer, which stays active when the display is blank.

## Test recipes

**Synchronome impulse and wobble.** The 30-phase profile includes roughly
1.8 ms directional beat separation, two longer swings around the impulse
and a wider then narrower blocked passage. The widths and intervals vary
after the impulse and settle into their late-cycle pattern. The interval
offsets sum to zero, preserving the chosen base cadence. For a
profile-only control, send `synchronome on` on its own.

```text
synchronome on
wobble 1 swing 0.35 3 0.9
wobble 2 hz 0.4 0 4
```

The first tone varies the swing interval and blocked width. At one crossing
per second, a 0.35-cycle/swing tone folds to about 0.15 Hz when you sample
one direction or form non-overlapping full periods.
The second tone is a width-only test. Its entry and exit edges move in
opposite directions around a fixed midpoint. Increase a tone's amplitude
for an initial visibility check, then repeat at the recipe amplitude.

**Near-minute line.** A 120-crossing repeat at a half-second cadence puts
the injected line near 0.0167 Hz.

```text
run 500000 20000 0 0 1
wobble 1 swing 0.008333333 6 14
```

**Harmonic repeat.** Try a 240-crossing repeat near 0.0172 Hz.
The seventh and eighth harmonics make the folded waveform non-sinusoidal.

```text
run 242000 1900 0 0 1
wobble 1 swing 0.004166667 300 30
wobble 2 swing 0.029166667 110 0
wobble 3 swing 0.033333333 120 0
```

**Long and short ripples.** Combine a roughly 0.8 µs
interval oscillation every four minutes with a 4.1 µs interval oscillation
every 30 seconds. A 240-second average strongly suppresses the
four-minute component, so check the unaveraged intervals first.

```text
run 1000000 2100 0 0 1
wobble 1 hz 0.004166667 0.8 0
wobble 2 hz 0.033333333 4.1 0
```

The Uno drives D6 from timer interrupts. Use the captured
midpoints and widths to check the physical signal at microsecond
amplitudes, where Uno clock error and interrupt latency can affect the
result.
