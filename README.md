# magloop_vna
A simplyfied VnaSaver for magloop users

## Connect to a VNA

Like `NanoVNASaver --auto-connect`: connects if exactly one VNA is detected on USB.
Needs the optional dependency NanoVNASaver (`uv pip install -e .[vna]`), which is not available in the browser.

```bash
python -m magloop_vna.main --auto-connect
```
