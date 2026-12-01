# magloop_vna
A simplyfied VnaSaver for magloop users

Compact framed VNA and Calibration groups control the device.
Clicking `connect` opens the browser's serial-port chooser directly, without
an intermediate confirmation dialog. Connection errors appear in the status line.
Unchecking `connect` stops the current sweep and disconnects the VNA; saved
calibration data remain in the browser.
Select **demo** to try the resonance search without a VNA. Demo and a VNA
connection are mutually exclusive. Demo uses the already calibrated recording in
`demo/20261102_1503_tubby_indoor_saa2_14p1MHz.s1p`, restricted to its recorded
frequency range; in `good_scan` a small frequency shift makes successive
measurements move. Demo calibration checkboxes and **show** use `demo/demo.json`;
**Calibrate** does not measure or change anything. Upload and editing the
calibration description are unavailable during demo. Turning demo off removes
its measurements and restores the previous calibration and description.
Checking SHORT, OPEN or LOAD opens an in-page confirmation dialog.
Each dialog shows the selected standard's reference image and compares calibration
planes at the antenna feed point and closer to the VNA.
Calibrate captures a complete new calibration sweep.
The hourglass and "Please wait" remain until the measurement finishes; failures
stay visible in the dialog and can be retried. Cancel preserves existing data.
Clicking a saved standard again opens the dialog to remeasure it, without
deleting the previous measurement on cancellation or failure.
Calibration controls are disabled until demo is selected or a supported VNA is connected.
Their `show` checkboxes toggle the measured curves; VNA's `info` checkbox
shows the real USB, firmware and serial-number information.
The **VNA and cable** description in Calibration is editable with a supported VNA.
It is automatically stored for the connected VNA when the device ID is available.
Editing it does not interrupt
measurement or change the correction.
The text field sits to the right of LOAD, with **File download / upload** below it.
**download** downloads `YYYYMMDD_HHMMSS_<calibration text>.json`, using local date/time
and replacing whitespace and filename-reserved characters in the text with
underscores (or `calibration` if the text is empty). The file contains all three raw
measurements (frequencies and complex S11 values) and the text in one versioned
JSON file. All three standards must be available and form a valid SOL calibration.
**upload** validates the whole file before replacing the current calibration and
text, then stores them for the connected device when its ID is available.
Invalid or unreadable files leave the existing calibration intact and report
the error below the file controls. File operations do not change unrelated settings.

After connecting a supported NanoVNA V2, the browser automatically displays
repeated S11 sweeps on the Smith chart. The frequency grid is set
in `resources/constants.py` (100 kHz to 100 MHz, with a maximum ratio of
1.03 between adjacent frequencies). Each sweep uses 10 linear segments of
33 points to approximate a logarithmic grid; actual integer-Hz frequencies
and both endpoints are checked before scanning. During a calibration sweep,
both plots update after each completed segment while the SWR frequency axis
retains the full scan range. If FIFO records repeat or skip frequency indices,
up to three reads are combined for the same segment; missing or invalid indices
are reported as errors. Use
**Stop sweep** to stop the measurement. Confirming a calibration checkbox starts
a new sweep after the current segment and captures the complete new sweep. Raw complex S11
values and their frequencies are retained in memory for SHORT, OPEN and LOAD.
Each captured standard and the saved text are stored separately in the
browser's IndexedDB under the VNA's device ID. Connecting the same VNA
restores all available entries automatically. Remeasuring a standard replaces
only that standard; the others and the text remain. Old combined calibration
records are not imported. Coefficients are recalculated and are not stored.
Storage errors and unavailable device IDs are reported on the page.
Use **Show** to overlay saved raw calibration traces in grey on both the
Smith and SWR plots; the current live sweep remains red. The SWR frequency
axis also covers all displayed traces, using each trace's own frequencies. SWR
values from 1 to 6 are visible. Once all three standards are available,
frequency-dependent SOL coefficients correct the live S11 trace.
Remeasuring a standard recalculates the coefficients. Grey
calibration traces always show the original raw data as solid grey lines.
Each selected trace marks its first measurement (100 kHz by default) with
a red circle.

After successful calibration, resonance search starts
automatically. It uses corrected S11 measurements for the initial scan,
progressively narrows the scan around a resonance and tracks it continuously.
The checked **sweep** checkbox can pause measurement; selecting it
again starts a new initial search. The checkbox is disabled until a valid
calibration and saved text are available; its checked state is retained.
**Diagram width px** sets the chart width (default 1000 pixels,
limited by the window). **Resonance target MHz** defaults to 14.1 and sets the
reference for the tuning bar; it does not change the search. Defaults are defined
in `resources/default.py`. Valid edits are saved in IndexedDB for this browser
and website, independently of the connected device, and restored on connection.
Storage errors are reported on the page.
The search status is shown at the end of the page. **measured** displays
the detected frequency in MHz with six decimal places; **Bint kHz** displays the
estimated internal bandwidth in kHz when available. Both fields show values only
in `good_scan`; otherwise they show `-`.
During search and overview sweeps, the measured trace remains a red line with
points. In `good_scan`, the delay-corrected, averaged points are shown with the
fitted green Smith circle, blue resonance arrow, green SWR model and blue
resonance marker. Its number of points is set by `GOOD_PTS` in
`resources/constants.py`. Selected calibration traces remain the original grey data.
Below the diagram, two equal-width bars show resistance relative to 50 Ohm and
resonance frequency relative to the target, as in the reference display.
Each bar has a help link that opens the corresponding section of
[description.html](./description.html) in a separate, reusable tab. Resistance help describes adjustable coupling
with illustrations; frequency help explains tuning capacitance.
Editing the text, deleting a standard or changing devices stops the search;
it starts again after a valid calibration is restored. Search frequencies are
restricted to the calibrated range. Stopping the sweep stops the search.
When a sweep fails after complete FIFO reads or during processing, the error
remains visible and a new sweep is attempted until stopped. Incomplete
calibration sweeps are discarded. Communication failures stop the sweep
because the serial stream may be out of sync; reconnect before retrying.

The standards are assumed ideal and must use the same frequency grid and
reference plane. Coefficients are linearly interpolated for other frequencies
within that grid; extrapolation is not supported. An invalid calibration or
correction is reported on the page rather than displaying invalid results.
IndexedDB is specific to the browser profile and website; clearing browser
data may remove the saved calibration. The calibration does not correct S21.
