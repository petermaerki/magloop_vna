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

Für das NanoVNA V2 Plus4 kann bei passender Messanordnung stattdessen
`test_data_raw/20261222_082156_nanovna_v2_plus4.json` als SOL-Datei verwendet
werden; für den S-A-A-2 `test_data_raw/20261222_083414_saa2_bert.json`.
Gerät und Referenzebene müssen zur Kalibrierung passen.

Für etwa sechs Stunden Messzeit mit einem Verbindungswechsel alle 30 Minuten:

```bash
.venv/bin/python -m resources.test_browser_vna test_data_raw/20261220_205508_H4_kurzes_sma_kabel_zum_coax_switch.json --cycles 12 --tracking-seconds 1800
```

Zusätzlich kommt die Zeit für Verbindungsaufbau und Kalibrierung hinzu. Der
Scanfortschritt wird laufend geprüft; bei Verbindungs- oder Kalibrierfehlern
bricht der Test vorzeitig ab. Der Rechner darf nicht in den Ruhezustand gehen.

### Drei VNAs im Dauerwechsel testen

Im Terminal starten:

```bash
uv build --wheel
.venv/bin/python -u -m resources.test_browser_vna_round_robin
```

Port 8001 muss frei sein. Die drei VNAs müssen im dauerhaften Chrome-Testprofil
bereits freigegeben sein; Freigaben werden nicht umgangen. Der Test identifiziert
jedes Gerät vor dem Laden seiner zugehörigen SOL-Datei und prüft nach Erreichen
von `good_scan` eine volle Minute lang den Scanfortschritt. Die Messanordnungen
müssen zu den hinterlegten Kalibrierungen passen. Fehler und Gerätewechsel
erscheinen im Terminal und in einer zeitgestempelten Logdatei unter
`test_data_output/`. Nach Fehlern wird weitergetestet; mit Ctrl+C im Terminal
wird der Test beendet und die Verbindung getrennt. Der Rechner darf nicht in
den Ruhezustand gehen.

### FIFO- und H4-Scanwert-Histogramm

Dieser separate Browser-Test untersucht Binary-V2-VNAs und den H4 mit
Text-Shell. Die Geräte benötigen eine passende Kalibrierung und müssen im
dauerhaften Chrome-Testprofil freigegeben sein. Die verwendeten VNA-Ports und
Port 8001 müssen frei sein:

```bash
uv build --wheel
.venv/bin/python -u -m resources.test_browser_fifo_histogram
```

Alternativ im VS-Code-Debugger **VNA: FIFO-/H4-Messungen mit Rapport** starten.
Der Eintrag baut das Wheel, testet alle drei Geräte mit je 2.000 Bereichswechseln
und erstellt danach automatisch `rapport.md` mit Histogrammen, Zahlen,
Verwerfungsgrenzen und Endkontrollen im Ausgabeordner. Der Pfad erscheint im
Terminal. Fehlende Geräte oder unvollständige Messungen werden ausdrücklich
markiert; auch nach Ctrl+C entsteht ein Teilrapport. Ein harter Debugger-Stop
kann die Rapporterstellung und das Cleanup verhindern. Während der Messung
keine Breakpoints setzen, da diese das Timing verändern.

Nach `good_scan` wechselt der Test 40-mal zwischen diesem Frequenzraster und
dem um 100 kHz erhöhten Raster. Mit `--device saa2-v2`, `--device v2-plus4`
oder `--device nanovna-h4` wird nur das jeweilige Modell getestet;
`--cycles 100` ändert die Anzahl der Bereichswechsel. Ctrl+C beendet den Test;
bereits gespeicherte Daten bleiben erhalten. Die normale App wird nicht geändert.

Pro VNA entstehen unter `test_data_output/fifo_histogram_…/` ein Histogramm
als SVG, die Zahlen als CSV und die Messdaten als JSONL. Bei Binary-V2 ist
Position 0 der erste Datensatz nach dem FIFO-Neustart. Bei SAA2 und anderen
Binary-V2-Geräten ausser der erkannten Plus4-Klasse verwirft die App weiterhin
die ersten sechs Datensätze. Diese werden im Test ebenfalls ausgewertet und
im Histogramm markiert. Beim erkannten Plus4 wird nichts verworfen; auch der
Test beginnt dort direkt mit einer vollständigen Punktzahl pro FIFO-Lesevorgang.
Für Positionen 0–20 wird die Abweichungsquote berechnet.

Beim H4 entsprechen die Positionen den Scanpunkten, nicht FIFO-Datensätzen;
die App verwirft keine Punkte. Der Test verwendet wie die App zwei
aufeinanderfolgende `scan-mask`-Befehle für Frequenzen und S11/S21. Falls
bereits der Frequenzbefehl einen Sweep auslöst, werden dessen physikalisch
erste Messwerte nicht separat untersucht. Der Test setzt eine Firmware mit
`scan-mask` voraus.

Die CSV enthält zusätzlich die beiden Wechselrichtungen getrennt. Ungültige
Werte, nicht unterscheidbare Bereiche und Referenzen ohne messbare Streuung
werden separat gezählt und nicht als fehlerfrei ausgegeben.

Vor den Wechseln werden für jedes Raster mindestens 30 Werte pro Frequenzindex
gemessen und mit der zugehörigen SOL-Kalibrierung korrigiert. Bei Binary-V2
geschieht dies ohne erneute Rasterkonfiguration, beim H4 mit 30 vollständigen
Scans desselben Rasters. Aus dem komplexen
Mittelwert und der Stichproben-Standardabweichung
`σ = sqrt(sum(abs(S11 - Mittelwert)²) / (n - 1))` ergibt sich die Schwelle:
Ein Wert gilt als auffällig, wenn sein Abstand zum Mittelwert grösser als
`5σ + 0,01` ist. Die feste Toleranz von 0,01 ist eine absolute Distanz in der
komplexen S11-Ebene, kein relativer Prozentwert. Dieselbe Schwelle gilt für
die Endkontrolle; beide Raster müssen auch mit dieser Toleranz ausreichend
unterscheidbar sein. Rohwerte und korrigierte Werte werden beide gespeichert. Eine
Kontrollmessung am Ende zeigt mögliche Verschiebungen der Referenzen. Die
Messung setzt eine stabile Antenne voraus; auffällige Werte sind kein Beweis
für einen Firmwarefehler.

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
