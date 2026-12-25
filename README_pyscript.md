# Run magloop_vna in the browser with PyScript

The python code runs client side in the browser (Pyodide/WebAssembly).
Locally it is served with the standard library web server `python -m http.server`.
The approach is the same as in [magloop_field](https://github.com/petermaerki/magloop_field) (see its `readme_design.md`).

An internet connection is required: PyScript, Pyodide, numpy and matplotlib are loaded from a CDN.

## Files

| File | Purpose |
| --- | --- |
| `index.html` | Loads PyScript and runs `resources/index.py` (`<script type="py" src="./resources/index.py" config="./pyscript.toml">`). |
| `resources/index.py` | PyScript entry point: loads the html fragments, runs `magloop_vna` and closes the loading dialog. |
| `resources/lazyload.py` | Helper which loads a html fragment into an element of `index.html`. |
| `resources/page_vna.html` | Html fragment loaded into `div#page_vna`. |
| `resources/styles.css` | Stylesheet used by `index.html`. |
| `pyscript.toml` | PyScript config: packages (numpy, matplotlib, the wheel in `dist/`) and files copied into the browser file system. Every file read by python in the browser (e.g. `resources/*.html`, `resources/lazyload.py`) must be listed under `[files]`. |
| `dist/magloop_vna-0.1.0-py3-none-any.whl` | The wheel which is installed in the browser. Created by `uv build --wheel`. |

## Installation

```bash
uv venv
. .venv/bin/activate
uv pip install -e .[dev]
```

## Run locally

```bash
# Build the wheel. Repeat after every change in src/
uv build --wheel

# Serve the repository root on this repo's dedicated port
.venv/bin/python -m http.server 8001
```

Open <http://localhost:8001/> (or <http://localhost:8001/index.html>) in a browser.
The first start takes a while as numpy and matplotlib have to be downloaded.
Stop the server with `Ctrl-C`.
In VS Code, choose **PyScript: lokal debuggen** in Run and Debug to build the wheel and start the server using `.venv`, without opening a browser. Open the URL manually when needed; stopping the debug session stops the server.

For hardware endurance testing, choose **VNA: Round-Robin-Dauertest bis Abbruch**
in Run and Debug. It builds the wheel and repeatedly tests the authorized,
connected VNAs one at a time, loading each device's matching calibration and
checking one minute of `good_scan` tracking. Progress and errors appear in the
integrated terminal and `test_data_output/vna_round_robin_<timestamp>.log`.
The test retries failures and runs until interrupted; press `Ctrl-C` in its
terminal to stop and release the browser and devices.

## GitHub Pages

[.github/workflows/pages.yml](.github/workflows/pages.yml) builds the wheel (`uv build --wheel`) and deploys the repository to GitHub Pages on every push to `main`.
In the repository settings, set Pages > Source to "GitHub Actions".

Before publishing, [resources/version_pages.py](resources/version_pages.py) uses the
full Git commit ID as the deployment build version. In the staged `_site/` copy,
it replaces the `v` query parameter on local HTML asset links and every PyScript
file source. PyScript's local destination filenames remain unchanged. The wheel
is copied to `dist/<commit-id>/`, giving it a new download URL even when the
Python package version has not changed. External CDN URLs are left unchanged,
including the pinned PyScript release and the JSPI workaround before it.

The **Info** section and **Download info** JSON (`application.build`) show the
commit ID. Local development shows `local (development)` instead; publishing
does not modify the source files or require manually increasing their `?v=`
numbers. Package version changes still require updating the wheel filename in
`pyscript.toml`.

The **Download info** and calibration JSON files include `metadata.source` and
`metadata.commit`; fine and zoom S1P files contain them as `! Source:` and
`! Commit:` comments.
For Pages, the commit is captured with `git describe --always --dirty` when
building. Locally it defaults to `unavailable (local development)`.

An open tab is not automatically reloaded, so an ongoing measurement continues
with its loaded code. Reload after a successful deployment to use the new
build. This is automatic cache busting, not a live-update mechanism or an
archive of immutable releases. A cached entry page, or loading while a deployment
is changing, can still require a hard reload (`Ctrl-Shift-R`), particularly when
switching from an older deployment without automatic build versions.

Versioning changes only software download URLs. The site's origin, IndexedDB
database (`magloop_vna`), schema and keys stay unchanged; publishing does not
clear IndexedDB, local storage, saved calibrations or settings. Each publication
refreshes all own program assets together, including unchanged modules. External
libraries retain their existing cache behavior. Existing Web Serial permissions
remain associated with the same origin (scheme, host and port); build-version
query parameters do not request new device permissions.

## Notes

* `pyscript.toml` lists the wheel by version. If `version` in `pyproject.toml` changes, update the filename in `pyscript.toml`.
* If the browser still shows old code, do a hard reload (`Ctrl-Shift-R`) as the wheel and python files are cached.
* Errors are shown in the browser developer console (`F12`).
* If the first text-shell sweep returns an invalid response, the app retries up to three times, reopening the same port after short pauses. These pauses total 0.9 seconds; actual connection and sweep times are additional. It resumes using the existing calibration only if the device identity is unchanged; a failed retry is reported and stops the sweep.
* The page keeps the five most recent PyScript error messages and clears them after a successful `good_scan`; errors remain available in the developer console.
* During calibration and `.s1p` download, the progress display shows the start frequency of the segment currently being measured. The filename description can be edited while the scan runs; saving becomes available after it completes. The area above the `.s1p` charts fills green with the number of completed sweeps. On successful completion, the dialog and surrounding browser window turn green until the dialog closes; the chart area stays white. Fine scans update the SOL-corrected charts after the first segment and then every 10 segments; zoom scans update after every sweep.
* Cancelling a calibration waits for the current segment to finish and preserves the previously saved calibration standard.
* Calibration and VNA-info JSON downloads include export environment information in `metadata` at the beginning. The VNA-info report keeps existing device, user-agent and application fields rather than duplicating them in `metadata`. Calibration JSON files without metadata remain importable. These files can reveal browser and system details when shared.
* **Download info** includes the last 3 started resonance scans in `scan_history`, oldest first, to limit browser memory use and report size. Each entry identifies its `source` (`vna` or `demo`), `device_id` and `connection_number`. The scan's connection number identifies the connection that produced it; the report's `connection.number` identifies the latest connection attempt, which may have failed or still be in progress. An unavailable device ID or a demo scan has a null ID. The entry also contains the scan number and state, planned frequency bounds in Hz, total points and segment count, plus the received `frequencies_hz` and `s11_raw` values. Complex S11 values are `[real, imaginary]` pairs. `s11_processed` contains the calibrated result used by the search (in `good_scan`, the displayed values may be averaged); it is null if processing did not finish. An interrupted scan can contain fewer points than planned. The history lasts until the page is reloaded.
* The **Info** panel below the diagram shows the latest started resonance scan, including its state, planned point and segment counts, frequency bounds in MHz, and the initial and current delay estimates in ns. The delays from the last completed scan remain visible during the next scan, and are cleared if the new scan has no estimate or the source or connection changes. Its counter resets to `000` on each `initial_scan`; the separate scan numbers in the downloaded history keep increasing.
* In a good scan, the Smith resonance circle and its measurement points are rotated for display so that the fitted center lies on the negative real axis. The fit, measured data, and coupling factor Kc = radius / distance of the center from the origin are not changed by this display rotation; SWR is unchanged. Smith tooltip impedances correspond to the rotated display, not the original physical impedances. The Kc bar ranges from 0 to 2 with 1 marking critical coupling; the number is not limited to this range.
* **Options** sets `STEP_RATIO_INITIAL` (1.0001–1.1), `GOOD_PTS` (4–101 whole points), and `PAUSE_BETWEEN_GOOD_SCANS` (whole milliseconds, default 100; 0 disables the pause). The pause applies between consecutive good scans, including in demo mode. Initial, zoom, and calibration scans have no configured pause; consecutive parked scans have a separate 1-second pause. Changes are saved in the browser. **Reset to default** restores these options. Lower initial step ratios increase scan time.
* **Download → fine.s1p** appears when a VNA is connected or demo mode is active. It measures 200 linear segments of 101 points from 1.3–60 MHz. Segment endpoints follow an inverse-frequency grid, rounded to the integer-Hz steps supported by the VNA; points within each segment are linear in frequency.
* **Download → zoom.s1p** is enabled only while the resonance sweep is running and a valid resonance is available in `good_scan`. It measures two linear grids of up to 101 points within ±2 and ±12 `Bint` of the resonance, then a coarse grid over 1.3–60 MHz. The inner grid is measured at least 5 and at most 100 times; a random 0–20 ms pause separates repeats. After each sweep from the fifth, it stops when the 95th percentile of per-frequency standard errors for the complex S11 mean is at most 0.002 for two consecutive checks. The outer grid is measured 3 times. Per frequency, arithmetic means of SOL-corrected complex S11 values are used. Overlapping outer-grid points and points too close to the inner grid are omitted; coarse points are omitted inside or within one outer-grid step of the zoom interval. The output is sorted by frequency.
* Both buttons immediately open a dialog and start measuring; a real VNA requires SOL calibration covering 1.3–60 MHz. After a successful scan the corrected curve stays visible, and **Save** downloads the Touchstone RI file. Comments include the project URL, download type, VNA info (including serial number when available), browser-reported OS platform and user agent, software/build and runtime versions, and scan details. Zoom files record the measured zoom and coarse sweep ranges, averaging method, and repetition counts. Browser OS and version information may be reduced or unavailable. The filename has a fixed local date/time and `fine` or `zoom` prefix, followed by the resonance frequency when available, an editable description, and a fixed `.s1p` extension. The description is saved in IndexedDB and reused for both downloads. Zoom uses its current resonance; fine uses the last valid VNA `good_scan` frequency from this page session, rounded to one decimal place with `p` as the decimal separator. In demo mode fine uses the current demo resonance instead, without changing the saved VNA frequency. Without a known frequency it is omitted. **Cancel** closes the dialog without downloading; during measurement it waits for the current segment. A running resonance sweep remains paused until Save or Cancel closes the dialog, then resumes. After a measurement failure it does not resume automatically. Duration depends on the VNA.
* In demo mode, both S1P downloads interpolate the already SOL-corrected recording over the same 1.3–60 MHz grids without applying calibration again. Their names and comments identify them as demo data and name the recording. The repeated zoom evaluations use the same recording and are not independent measurements. The recording starts at 1.3 MHz, so it does not cover the 100–110 kHz park scan.
* If all calibrated points of a resonance scan have SWR below 1.5, the search enters `park_scan`: 11 points from 100 to 110 kHz, with a 1 s pause between successful park scans. It returns to `initial_scan` if any park point has SWR 1.5 or greater. The calibration or data source must cover the park range; other well-matched loads may also trigger parking. Parking does not protect the VNA from transmitter power.
* Zoom scans tolerate reverse movement up to 5% of the forward angular movement and up to 10% RMS radial error relative to the fitted circle's radius. Bandwidth estimates do not expand the zoom window. If a circle is unreliable, the search retains its frequency window and retries at finer resolution; after four consecutive invalid fits, it restarts the search and displays a status message.
* Each zoom and good scan fits the circle and delay together, starting from the previous delay and limiting the fitted delay to ±20% of the initial scan's delay. When the fit is valid, the delay moves 10% of the way from its previous value toward the fitted value. The status shows when the fit reaches the limit. An initial delay of zero cannot be adjusted by a relative percentage. Four or fewer points, a failed or rank-deficient fit, or an unreliable fitted circle leave the previous delay unchanged. Delay adjustments can cause the fitted resonance frequency to drift even for an unchanged recording.
* The recorded S1P replay reports success only after three consecutive `good_scan` tracking sweeps. This checks the scan state, not frequency drift.
* For Binary-V2 devices other than the identified Plus4 class, the first six FIFO records of each segment are discarded. Plus4 keeps the first records. Records are collected by frequency index without averaging or reconfiguring; if indexes are missing after three reads, the sweep fails.
* The **beep** checkbox is off by default. After each successful `good_scan`, it plays a 200 ms sine tone gliding from 1000 Hz to 500–1500 Hz without delaying the measurement. The final pitch maps Δf (resonance minus target) linearly from −Bint to +Bint and is limited to that range. The audio requires a browser supporting Web Audio and must be enabled by the user. If audio is interrupted or cannot start, an error is shown; enable beep again to retry.
