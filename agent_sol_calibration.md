# S11 SOL Calibration

## 1. Calibration measurement

For each frequency point, measure the complex raw reflection coefficients using three calibration standards:

- `s11_short`: Short circuit, ideal Γ = -1
- `s11_open`: Open circuit, ideal Γ = +1
- `s11_load`: 50 Ω load, ideal Γ = 0

All measurements are uncalibrated (`s11_raw`).

## 2. Calculate calibration coefficients

Calculate three complex error coefficients for each frequency point.

Directivity:

\[
e_d = s11\_load
\]

Source Match:

\[
e_s =
\frac{s11\_open+s11\_short-2s11\_load}
{s11\_open-s11\_short}
\]

Reflection Tracking:

\[
e_r = (s11\_open-e_d)(1-e_s)
\]

Check for division by zero or numerically unstable values.

## 3. Save calibration

Store the following data for each frequency point:

- Frequency (Hz)
- `ed` (complex)
- `es` (complex)
- `er` (complex)

Store complex numbers as `[real, imag]`, for example in a JSON file.

The original calibration measurements are no longer required.

## 4. Apply calibration

For each subsequent measurement, convert `s11_raw` into calibrated `s11`:

\[
\boxed{
s11 =
\frac{s11\_raw-e_d}
{e_r+e_s(s11\_raw-e_d)}
}
\]

Use the calibration coefficients corresponding to the same frequency point.

If the sweep frequency grid differs from the calibration grid, interpolate the complex calibration coefficients as a function of frequency.

## 5. Important

- Calibration and measurement must use the same reference plane.
- Calibration standards are assumed ideal (Open, Short, 50 Ω Load).
- Calibration coefficients are frequency-dependent.
- This is a one-port SOL calibration for S11 only.
- S21 is not calibrated by this procedure.