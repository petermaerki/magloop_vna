# S-A-A-2: FIFO-Beobachtung vom 06.12.2026

## Beobachtung

Nach einem Wechsel des Scanbereichs wurden beim S-A-A-2 im ersten Scan
teilweise alte S11-Werte mit den neuen Frequenzindizes geliefert. Im
Resonanzsuchlauf erschien z. B. ein Wert bei 1,5 MHz, der einem vorherigen
Messwert bei etwa 10,04 MHz sehr ähnlich war. Dadurch wählte die Phasensuche
zeitweise eine falsche Resonanz bei etwa 1,5 MHz statt bei etwa 10,15 MHz.
Der auffällige Wert war bereits in den unkalibrierten S11-Daten vorhanden.

Das Verhalten trat nicht nur beim Verbinden auf, sondern auch bei späteren
Wechseln des Scanbereichs. Teilweise waren mehrere Anfangswerte betroffen.
Die Berichte enthalten keine ausreichenden Informationen, um zu entscheiden,
ob die Ursache im VNA oder im Auslesen liegt.

## Tests

Bei zehn Wechseln von etwa 10 MHz auf einen Scan ab 1,5 MHz lieferten
nach dem Verwerfen der ersten drei FIFO-Datensätze nachgelesene Werte nahe
an einer anschliessenden Kontrollmessung. Bei einem späteren Test mit
11 Punkten reichten drei verworfene Datensätze jedoch nicht immer aus:
Auch danach traten noch alte Werte auf.

Mit drei verworfenen Datensätzen plus einer weiteren Segmentlänge gab es
bei 40 getesteten Wechseln mit 2, 5, 11 und 37 Punkten keine grossen
Ausreisser; die maximale Abweichung zur jeweiligen Kontrollmessung betrug
0,000546 im Betrag der komplexen S11-Differenz. Dies ist keine Garantie
für alle Geräte und Betriebsbedingungen.

## Zwischenzeitlich getestete Mittelung

Für jedes Binary-V2-Segment wurden drei vollständige Datensätze aus dem
FIFO gesammelt, ohne das Segment dazwischen neu zu konfigurieren. Der erste
Datensatz wurde verworfen; der zweite und dritte wurden pro Frequenz komplex
gemittelt.
Die Datensätze werden anhand der Frequenzindizes gesammelt; das Protokoll
liefert dabei keine separate Kennung für einen vollständigen Durchlauf.

Mit diesem Verfahren wurden 40 weitere Wechsel mit 2, 5, 11 und 37 Punkten
getestet. Die maximale Abweichung zur jeweiligen Kontrollmessung betrug
0,000376 im Betrag der komplexen S11-Differenz. Der Test erfolgte bei
unveränderter Antenne; das Verhalten beim Tuning wurde nicht getestet.

## Aktuelles Verfahren

Beim SAA2 und anderen Binary-V2-Geräten ausser der erkannten Plus4-Klasse
werden nach der Konfiguration und dem Leeren des FIFO die ersten sechs
FIFO-Datensätze verworfen. Anschliessend wird ohne erneute Konfiguration
je ein Wert pro Frequenzindex gesammelt, ohne Mittelung. Fehlende Indizes
führen nach drei weiteren Lesevorgängen zu einer Fehlermeldung.

Dieses Verfahren wurde bei 28 Wechseln mit 2, 5, 11 und 37 Punkten und
unveränderter Antenne getestet. Die maximale Differenz zum bisherigen
Mittelungsverfahren betrug 0,000493 im Betrag der komplexen S11-Differenz.
Bei 37 Punkten dauerte eine Segmentmessung im Median 590 ms statt 1693 ms;
bei 11 Punkten waren es 319 ms statt 609 ms. Der Test erfolgte über Python
und ist keine Garantie für andere Geräte, Browser oder das Tuning.
Die anschliessende Prüfung der implementierten Leselogik umfasste 20 weitere
Wechsel mit denselben Segmentgrössen; die maximale Abweichung zwischen zwei
aufeinanderfolgenden Messungen betrug 0,000494.

### Plus4-Ausnahme vom 22.12.2026

Beim als `v2-plus4` erkannten Gerät werden keine Anfangsdatensätze mehr
verworfen. Bei 2.000 und weiteren 1.000 Bereichswechseln waren alle 63.000
ausgewerteten FIFO-Datensätze innerhalb von 5σ. Ein weiterer Lauf mit
500 Wechseln und der Schwelle `5σ + 0,01` war ebenfalls unauffällig.
Die Versuche wechselten zwischen einem acht Punkte umfassenden Raster nahe
1,94 MHz und demselben Raster 100 kHz höher. Das ist keine Garantie für
andere Frequenzbereiche, Firmwareversionen oder Geräte. Unbekannte
Binary-V2-Geräte behalten deshalb die sechs verworfenen Datensätze.
