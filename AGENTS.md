# Roundtrip-Latenz prüfen

Der digitale Test mit `jack_iodelay` über einen RackMixer-Eingang und den Master ergab bei 48 kHz und 128 Frames einen gemessenen Roundtrip von 128 Frames (2,667 ms). Die Statusleiste zeigt die Zyklusdauer aus Puffergröße und Samplerate. In Testberichten die berechnete Zyklusdauer, gemeldete JACK-Port-Latenzen und gemessene Roundtrip-Werte eindeutig benennen.

- [ ] **Physischer Test am Tascam US‑16x08 ausstehend.** Dafür ist Zugriff auf den Rechner mit angeschlossenem Interface und physischer Verkabelung nötig.

1. **LINE OUT 3** mit **LINE IN 11** über ein symmetrisches 6,3‑mm‑TRS-Kabel verbinden. Eingang 11 auf **+4 dBu** stellen. Prüfen, dass **COMPUTER 3** auf **LINE OUT 3** liegt. Lautsprecher stummschalten und direktes Monitoring von Eingang 11 auf Ausgang 3 deaktivieren. [Tascam-Handbuch](https://tascam.com/wp-content/uploads/downloads/products/old/859/e_us-16x08_rm_vb.pdf)
2. Unter PipeWire `pw-jack jack_iodelay`, unter nativem JACK `jack_iodelay` starten. In der Patchbay **Alle Ports** wählen. `jack_delay:out` mit dem Wiedergabeport für Ausgang 3 und den Aufnahmeport für Eingang 11 mit `jack_delay:in` verbinden. [Manpage zu jack_iodelay](https://manpages.debian.org/trixie/jack-example-tools/jack_iodelay.1.en.html)
3. Den stabilen Wert aus `total roundtrip latency` in Frames und Millisekunden zusammen mit Audioserver, Samplerate und Puffergröße festhalten.
4. Für den zweiten Lauf den zu prüfenden RackMixer-Signalweg zwischen `jack_delay:out` und dem Tascam-Wiedergabeport einschleifen. Signalweg und Messwert dokumentieren. Beide Läufe bei gleicher Samplerate und Puffergröße vergleichen, um die zusätzlich gemessene Verzögerung des Mixer-Signalwegs zu ermitteln.

Den Implementierungs-PR über den Status der physischen Prüfung informieren und nach der Messung das Ergebnis dort sowie hier ergänzen.
