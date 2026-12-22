# Browser runtime

- Keep the JSPI workaround in `index.html` before PyScript initializes. It
  disables `WebAssembly.Suspending` and `WebAssembly.promising` for this page.
- With PyScript 2025.8.1 / Pyodide 0.28.1 and Chrome, long-running VNA sweeps
  crashed after roughly 8,000-8,650 scans. A fragmented JavaScript serial
  simulation also reproduced fatal Pyodide errors without hardware.
- With JSPI disabled, the same simulation passed 20,000 sweeps and a real VNA
  test passed 12,591 sweeps in 30 minutes. A subsequent real VNA test with the
  page workaround and no test-only JSPI flag passed 16,824 sweeps in 40 minutes.
  This supports the workaround but does not establish the underlying root cause.
- Do not remove the workaround solely because a short test passes or a
  dependency is updated. First compare JSPI enabled and disabled, including a
  real VNA endurance test well beyond the previous failure threshold, and
  check asynchronous application functionality and data integrity.
