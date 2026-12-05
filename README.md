# magloop_vna
HB9ISP magloop_vna: pocketknife for your magnetic loop. Tracks the resonance frequency, measures the impedance at resonance, and determines the intrinsic bandwidth.

[Open magloop_vna](https://petermaerki.github.io/magloop_vna/)

After suspend or USB device loss, uncheck the VNA connection checkbox and check it
again to reconnect. A port-close error is reported but does not keep the lost
connection active in the UI.

## Test resonance search with recorded measurements

Place calibrated Touchstone files in `test_data_raw/` (format `# HZ S RI R 50`).
From the repository root, run:

```sh
.venv/bin/python -m resources.test_recordings
```

In VS Code, select **Resonanz: Messdateien testen** in Run and Debug and
start it with F5. It uses the project's `.venv` and writes the same diagrams.

The command replays each file through the same search and whole-Hz sweep
planning as the website, without hardware. It reports whether `GOOD_SCAN`
was reached and tracked for one additional sweep, the detected frequency and
the number of steps. SVG diagrams
for each step are saved in measurement subdirectories under `test_data_output/`.
Before a run that writes plots, previous test output is deleted. A run with
`--no-plots` leaves existing output untouched.
They use the website's Smith/SWR renderer, without calibration overlays and
with its default target frequency (14.1 MHz); these files end in `_smith.svg`.
Additional diagnostic plots show phase/SWR and end in `_phase.svg`. Their
names include the scan step, point count and segment count.
A nonzero exit code means that at least one
recording did not reach or maintain `GOOD_SCAN` for the extra sweep (or an error occurred).

To select recordings or skip diagrams:

```sh
.venv/bin/python -m resources.test_recordings test_data_raw/example.s1p
.venv/bin/python -m resources.test_recordings --no-plots
.venv/bin/python -m pytest -q tests/test_recordings.py
```

The file data is interpolated to simulate measurements; this does not test
real hardware, calibration, or the browser UI. A detected frequency is not
automatically verified against a known reference.
The search selects the strongest phase change, regardless of competing peaks.
Zoom and tracking use the same phase detector, with circle fitting to refine
and validate the result. Noise may therefore also trigger a search.
