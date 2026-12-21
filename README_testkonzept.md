# Testkonzept

## Test-Seite

Dropdown: VNA Modell

Button: Connect / Disconnect

Text Status

Text Frequenz: Von, Bis

Button: Scan

Text Resultat: xxx

## Testanweisung

Für jedes VNA

### Schönwetter

20mal:

 * Connect
 * Scan a-b
 * Disconnect

Expected:
 * Scan Resultat <5%

### Schlechtwetter

#### Disconnect

20mal:

 * Connect
 * Scan a-b
 * Während Scan: Disconnect

#### Browser schliessen und wieder öffnen

#### Mehrere Browserfenster öffen

#### VNA während Test ausstecken

## Test im Browser mit echtem VNA

1. App gemäss [README_pyscript.md](README_pyscript.md) starten, VNA anschliessen
   und im Browser bei **connect** auswählen und freigeben. Kein anderes
   Programm darf den Port belegen.
2. Mit F12 die Konsole öffnen und **Preserve log** aktivieren. Sweep und
   Verbindung beobachten; Dauer, Browser, VNA und Fehlermeldungen notieren.
3. Bei Fehlern vor erneutem Verbinden oder Neuladen **Download info** und
   den relevanten Konsolenlog sichern. Das JSON enthält nicht den seriellen Log;
   beide Dateien können Gerätekennungen und Messdaten enthalten.
4. Die Fälle oben wiederholen; bei Problemen Kabel, Port und Hub einzeln prüfen.

Probelauf: Verbindung, unkalibrierte Live-Messung und Wiederverbinden waren
erfolgreich. In 30 Sekunden vor und 15 Sekunden nach dem Wiederverbinden wurden
keine Kommunikationsfehler beobachtet. Ein Langzeittest steht noch aus.

### Automatisierter Verbindungstest

Chrome und eine zur Messanordnung passende SOL-Datei sind erforderlich:

```bash
uv sync --extra dev
uv build --wheel
.venv/bin/python -m resources.test_browser_vna test_data_raw/20261220_205508_H4_kurzes_sma_kabel_zum_coax_switch.json
```

Der Test verwendet `http://127.0.0.1:8001/` und ein eigenes, dauerhaftes
Chrome-Profil in `.vna_browser_test_profile/`. Port 8001 muss frei sein.
Beim ersten Verbinden den VNA im Chrome-Dialog auswählen; bei späteren Läufen
kann die Freigabe wiederverwendet werden. Der Test lädt die
Kalibrierung, wartet bis zu fünf Minuten auf `good_scan` und prüft 30 Sekunden
lang den Zustand und den Scanfortschritt. Danach stoppt er den Sweep und trennt
die Verbindung. Dies wird dreimal wiederholt; Fehler führen zu einem Exitcode
ungleich null. Mit `--cycles 20` werden 20 Durchläufe ausgeführt. Bei Fehlern
werden Diagnose-JSON und Konsolenlog unter `test_data_output/` gespeichert.
Wenn Verbindung oder Kalibrierung fehlschlägt, endet der Test vorzeitig.

Für etwa sechs Stunden Messzeit mit einem Verbindungswechsel alle 30 Minuten:

```bash
.venv/bin/python -m resources.test_browser_vna test_data_raw/20261220_205508_H4_kurzes_sma_kabel_zum_coax_switch.json --cycles 12 --tracking-seconds 1800
```

Zusätzlich kommt die Zeit für Verbindungsaufbau und Kalibrierung hinzu. Der
Scanfortschritt wird laufend geprüft; bei Verbindungs- oder Kalibrierfehlern
bricht der Test vorzeitig ab. Der Rechner darf nicht in den Ruhezustand gehen.

### Speichervergleich

`resources.test_browser_memory` misst Browser-Heap, DOM-Zähler und die Grösse
der beobachteten WebAssembly-Speicher alle 30 Sekunden in `memory.jsonl`. Alle
fünf Minuten wird der Konsolenlog gesichert; beim VNA zusätzlich das Info-JSON.
Das Feld `wasm_memory_bytes` zeigt die reservierte WebAssembly-Speichergrösse,
nicht die tatsächlich von Python belegten Bytes. `summary.json` enthält das
Ergebnis. Die Tests verwenden Port 8001 (VNA) beziehungsweise 8002 (Demo).

Für einen Vergleich je ein eigenes, vorhandenes Ausgabe-Verzeichnis verwenden:

```bash
.venv/bin/python -m resources.test_browser_memory --mode demo --output-dir PFAD
.venv/bin/python -m resources.test_browser_memory --mode vna --output-dir PFAD --calibration test_data_raw/20261220_205508_H4_kurzes_sma_kabel_zum_coax_switch.json
```

Jeder Lauf misst standardmässig zwei Stunden nach Erreichen von `good_scan`.
Die Einstellung `--duration-seconds` ändert die Messdauer. Der VNA-Lauf nutzt
das dauerhafte Testprofil; der Demo-Lauf ein temporäres Profil. Ein Rechner
darf für den Test nicht in den Ruhezustand gehen.

Für einen manuellen Dauerlauf im VS-Code-Debugger **VNA: Speichertest bis
Abbruch** starten. Beim ersten Lauf den VNA im Browser-Dialog freigeben. Der
Test legt automatisch ein eigenes Verzeichnis unter `test_data_output/` an und
misst bis zum Abbruch. Ctrl+C sowie SIGINT/SIGTERM stoppen den Sweep, trennen
den VNA und schreiben `summary.json` mit Status `stopped`. Ctrl+C im
integrierten Terminal ist der empfohlene saubere Abbruch; der rote Debugger-
Stop kann den Prozess hart beenden und damit Cleanup verhindern. Breakpoints
pausieren auch die Messschleife und verfälschen deshalb die Stabilitätsmessung.
