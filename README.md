# TASCAM RackMixer

TASCAM RackMixer ist ein virtuelles Mischpult für Ubuntu Studio und andere Linux-Systeme mit JACK. Es startet mit sechs Stereo-Eingängen und einem festen Stereo-Master. Eingänge haben Fader, Pan oder Stereobalance, Mute, Solo und eine Pegelanzeige. In der integrierten Patchbay lassen sich JACK-Audioports direkt verbinden und trennen.

Die installierte App öffnet ein eigenes Fenster. Der JACK-Client verarbeitet Audio lokal in Echtzeit.

## Desktop-App installieren

Das Paket `tascam-rackmixer_0.11.0_amd64.deb` ist für Ubuntu Studio ab 24.04 LTS auf 64-Bit-PCs (amd64) vorgesehen. Öffne die Datei im Dateimanager und installiere sie über die Paketverwaltung. Alternativ kannst du sie im Downloadordner per Terminal installieren oder aktualisieren. Das Paket bringt Patchichi mit. Die Paketverwaltung installiert Carla als VST-Host und die Qt-Bibliotheken für Patchichi.

[Installationspaket herunterladen](https://github.com/GSECeeKay92/RackMixer/releases/download/v0.11.0/tascam-rackmixer_0.11.0_amd64.deb)

```bash
sudo apt install ./tascam-rackmixer_0.11.0_amd64.deb
```

Das Paket aktualisiert eine vorhandene Installation von Klangpult über die Paketkennung `klangpult`.

Starte **TASCAM RackMixer** aus dem Anwendungsmenü. Die App verbindet sich mit der laufenden PipeWire-JACK-Sitzung oder einem laufenden nativen JACK-Server.

## Mischpult und Patchbay auskoppeln

Klicke unten rechts am **Mischpult** oder an der **Patchbay** auf **Auskoppeln**. Beide Ansichten öffnen sich als gleich breite Rackmodule. Ziehe ein Fenster an seiner Titelleiste auf den gewünschten Monitor und ändere seine Größe am Fensterrand.

Mit **Zum Fenster** holst du die ausgekoppelte Ansicht nach vorn. **Andocken** oder das Schließen des Zusatzfensters bringt die Ansicht zurück ins Hauptfenster. Solange mindestens ein Fenster geöffnet ist, verwenden alle Ansichten dieselbe laufende Audiositzung. In der Browser-Vorschau öffnet **Auskoppeln** ein Pop-up.

## Aus dem Quellcode starten

Klone das Repository und installiere unter Ubuntu Studio die Build-Abhängigkeiten.

```bash
git clone https://github.com/GSECeeKay92/RackMixer.git
cd RackMixer
sudo apt update
sudo apt install build-essential pkg-config libjack-jackd2-dev carla-dev carla python3
```

Starte TASCAM RackMixer in deiner laufenden PipeWire-Sitzung. `pw-jack` ist Teil des Pakets `pipewire-jack`. Die Abtastratensteuerung benötigt außerdem `pw-dump` und `pw-metadata` aus `pipewire-bin`. Ist PipeWire-JACK systemweit aktiv, funktioniert auch der direkte Start.

```bash
pw-jack sh start.sh
```

Verwendest du einen nativen JACK-Server, starte zuerst JACK und führe anschließend `sh start.sh` aus. Das Skript baut die native Bibliothek und öffnet die Oberfläche unter `http://127.0.0.1:8765/`. Beende TASCAM RackMixer mit **Strg+C** im Terminal.

## Installationspaket bauen

Installiere auf einem Ubuntu-24.04-Buildsystem (amd64) zusätzlich die Werkzeuge für die Qt-Oberfläche und die Übersetzungen von Patchichi.

```bash
sudo apt install pyqt6-dev-tools qt6-l10n-tools
./packaging/build-deb.sh
```

Das Skript baut die native Audio-Engine, den VST-Worker und Patchichi und legt das vollständige Paket unter `dist/` ab. Der Quellstand für Patchichi einschließlich HoustonPatchbay liegt in `vendor/patchichi-0.5.0.tar.gz`. GitHub Actions prüft den Paketbau auf Ubuntu 24.04.

## Abtastrate einstellen

Öffne oben rechts **JACK verbunden** oder **Demo-Modus** und wähle **Abtastrate**. Der Dialog zeigt die Werte **Aktiv im Audiographen** und **Erzwungene Abtastrate**. Unter PipeWire-JACK kannst du 44,1, 48, 88,2, 96, 176,4 oder 192 kHz wählen und mit **Übernehmen** bestätigen.

Die Änderung gilt für die gesamte laufende PipeWire-Sitzung und wirkt sich auch auf andere Audioanwendungen aus. Mit **Automatisch** hebst du die feste Vorgabe auf und überlässt die Auswahl wieder PipeWire. [PipeWire-Laufzeiteinstellungen](https://docs.pipewire.org/page_man_pipewire_1.html)

Welche Rate ein Audiointerface tatsächlich verwendet, hängt von den unterstützten Raten, der Gerätekonfiguration und seinem Takt ab. PipeWire kann zwischen Geräte- und Graph-Abtastrate umrechnen. Wenn ALSA für ein USB-Audiointerface eine aktive Hardware-Abtastrate meldet, zeigt TASCAM RackMixer sie separat an. [PipeWire-Dokumentation zu Audioformaten und Resampling](https://docs.pipewire.org/page_man_pipewire-props_7.html)

Bei einem nativen JACK-Server zeigt TASCAM RackMixer die vom Server vorgegebene Rate an. Die Einstellung erfolgt in der Konfiguration des JACK-Servers. Im Demo-Modus ist der Wechsel simuliert.

## Kanäle hinzufügen

Wähle unter den Kanalzügen **+ Eingang** oder **+ Ausgang** und dann **Mono** oder **Stereo**. Gib bei Bedarf einen Namen ein und klicke auf **Hinzufügen**. TASCAM RackMixer unterstützt insgesamt bis zu 24 Eingänge und acht zusätzliche Ausgänge. Die zugehörigen JACK-Ports erscheinen direkt in der Patchbay.

Jeder zusätzliche Ausgang ist ein eigener Mixbus mit Fader, Mute und Pegelanzeige. Klicke am neuen Ausgang auf **Q**, markiere die gewünschten Eingänge und klicke auf **Übernehmen**. Neue Zuweisungen über **Q** greifen hinter Fader, Panorama, Mute und Solo ab. Über **PRE OUT** am Eingang kannst du den Abgriff für jeden Ausgang umstellen.

Pan positioniert Mono-Eingänge im Stereobild. Für einen Mono-Ausgang bildet TASCAM RackMixer den Mittelwert aus linkem und rechtem Signal.

## Kanalzüge gestalten

Ziehe den gepunkteten Griff oben am Kanalzug nach links oder rechts. Die farbige Linie zeigt die neue Position an. Beim Ziehen am Rand scrollt das Rack mit. Mit den Pfeiltasten am fokussierten Griff kannst du den Kanalzug auch schrittweise verschieben. Die Sitzung speichert die Reihenfolge. Die Reglereinstellungen und Patchbay-Verbindungen folgen dem jeweiligen Kanalzug.

Ziehe am Griff am rechten Rand eines Kanalzugs, um seine Breite von 64 bis 260 Pixel einzustellen. Mit den Pfeiltasten änderst du die Breite schrittweise. Ein Doppelklick auf den Griff oder die Taste **Entf** stellt die automatische Breite wieder her. In schmalen Zügen rücken die Regler zusammen und wechseln bei Bedarf in zusätzliche Zeilen.

Öffne über den Farbpunkt am Kanalnamen die Palette. Wähle zum Beispiel **Lavender** oder nutze **Eigene Farbe**. Die Farbe hebt den Kanalnamen hervor und läuft als weicher Verlauf über den Kanalzug aus. Breite und Farbe werden mit der Sitzung gespeichert.

## Fader bedienen

Greife den Fader in seiner Bahn und ziehe ihn nach oben oder unten. Halte **Umschalt** beim Ziehen für feinere Änderungen. Mit den Pfeiltasten verstellst du den Pegel in Schritten von 0,5 dB und mit **Umschalt** in Schritten von 0,1 dB. Ein Doppelklick stellt 0 dB ein.

## Eingänge einpegeln

Schalte **PRE** unter der Pegelanzeige des Eingangskanals ein. Der Balken misst dann hinter Inserts, Hochpass und EQ und vor Fader, Panorama und Stummschaltung. Bei Stereo zeigen die Balken links und rechts getrennt an. Die Zahl neben **PRE** zeigt den höheren Spitzenwert in dBFS.

Du kannst das Signal auch bei stummem Kanal oder heruntergezogenem Fader ablesen. Ein zweiter Klick zeigt wieder den Pegel hinter dem Fader. Die Stellung von **PRE** wird pro Eingang mit der Sitzung gespeichert.

## Pre-Fader-Routing für externe Geräte

1. Öffne **PRE OUT** am Eingang und wähle für den gewünschten Ausgangskanal **Pre-Fader**. Über **+ Ausgang** kannst du dort einen Mono- oder Stereo-Ausgang anlegen. Speichere die Zuweisung mit **Übernehmen**.
2. Verbinde den Ausgangskanal in der Patchbay mit dem Hardware-Ausgang zum Kompressor. Verbinde den Hardware-Eingang vom Kompressor mit einem separaten Return-Eingang im RackMixer.
3. Schalte am Mikrofonkanal **M** ein und mische den Return zum Master. Den Pegel zum Kompressor regelst du am Fader des Ausgangskanals.

Der Pre-Fader-Abgriff liegt hinter Inserts, Hochpass und EQ sowie vor Eingangs-Fader, Panorama, Mute und Solo. Jeder Send kann pro Ausgang auf **Aus**, **Pre-Fader** oder **Post-Fader** stehen. Die Sitzung speichert diese Zuweisungen. Der **PRE**-Schalter darunter bedient die Pegelanzeige.

## Eingangs-EQ und High-Pass

Jeder Mono- und Stereo-Eingang hat vier Klangbänder. **HF** und **LF** sind Höhen- und Tiefen-Shelfs mit einstellbarer Frequenz und Gain. **HMF** und **LMF** sind parametrische Mittenbänder. Mit **Q** regelst du deren Breite. Ein höherer Q-Wert bearbeitet einen schmaleren Frequenzbereich.

Mit **HPF** schaltest du den High-Pass-Filter separat ein. Die Grenzfrequenz ist von 20 bis 400 Hz einstellbar. Der Filter dämpft mit 12 dB pro Oktave. Das Signal läuft von den Inserts über High-Pass und EQ zum Fader und von dort weiter zu Master, zugewiesenen Ausgängen und Aux-Sends.

Ziehe die Drehregler oder verwende die Pfeiltasten. Ein Doppelklick setzt den jeweiligen Regler zurück. **EQ** umgeht die vier Klangbänder. **↺** setzt den ganzen EQ einschließlich High-Pass zurück. **EQ-Regler** in der unteren Leiste blendet die Bedienung ein oder aus. Die EQ-Einstellungen bleiben in der Sitzung gespeichert.

## Aux-Wege verwenden

Neben dem Master stehen **Aux 1**, **Aux 2** und **Aux 3** mit jeweils zwei Ausgängen, zwei Returns, Fader, Mute und Pegelanzeige. An jedem Eingang, Ausgang und am Master stellst du die Send-Pegel direkt mit **A1**, **A2** und **A3** ein. Ziehe einen Drehregler nach oben oder rechts oder verwende die Pfeiltasten. Ein Doppelklick setzt den Send auf **Aus**. Die Sends greifen das Kanalsignal hinter dem Fader ab.

Wähle in der Patchbay **Aux**, um die sechs Aux-Ausgänge zu sehen. Verbinde die gewünschten Seiten mit realen Wiedergabeports des Audiointerfaces. Mehrere Aux-Wege können auf denselben Wiedergabeport führen. Für eine Verbindung zwischen zwei Aux-Wegen patchst du beispielsweise **Aux 1 L/R** auf **Aux 2 Return L/R**. TASCAM RackMixer speichert diese internen Verbindungen mit den Reglerwerten und verhindert Schleifen zwischen Aux-Wegen.

## VST-Inserts und Send-Effekte

Öffne **FX** am gewünschten Eingang, Ausgang, Master oder Aux-Bus. Wähle ein installiertes Plugin und klicke auf **Hinzufügen**. TASCAM RackMixer verarbeitet die Inserts in der gezeigten Reihenfolge vor dem Kanalfader. Die Pfeile ändern die Reihenfolge. **Editor** öffnet die Plugin-Oberfläche, sofern das Plugin eine anbietet. **Kette umgehen** schaltet vorübergehend auf das direkte Signal.

Für einen gemeinsamen Send-Effekt füge beispielsweise ein Delay unter **Aux 1 → FX** hinzu und drehe an den gewünschten Kanälen **A1** auf. Stelle am Aux-Fader den Effektpegel ein und patche **Aux 1 L/R** auf die gewünschten Anschlüsse. Verwende bei einem Hall oder Delay für einen reinen Effekt-Return die Wet-Einstellung des Plugins.

TASCAM RackMixer lädt über Carla native 64-Bit-Linux-VST2- und VST3-Audioeffekte mit Mono- oder Stereo-Ein- und Ausgängen. Die Suche berücksichtigt `~/.vst`, `~/.vst3`, die entsprechenden Verzeichnisse unter `/usr/lib` und `/usr/local/lib` sowie `VST_PATH` und `VST3_PATH`. Verwende nach einer Plugin-Installation **Neu scannen**. Ketten und Bypass werden in der Sitzung gespeichert. Die Plugin-Einstellungen liegen im Ordner `session.json.fx` neben der Sitzung.

Aktive Effektketten fügen einen Audiopuffer an Latenz hinzu, zuzüglich einer möglichen Latenz des Plugins. Falls ein Plugin-Prozess ausfällt, schaltet TASCAM RackMixer auf das trockene Signal und zeigt **Erneut laden** in der FX-Ansicht.

## Kanäle entfernen

Klicke unten am Eingang oder am zusätzlichen Ausgang auf **×** und bestätige mit **Entfernen**. TASCAM RackMixer entfernt die Patchbay-Verbindungen und Buszuweisungen des gewählten Kanals. Die übrigen Kanäle lassen sich über dieselben Ports weiter nutzen.

## Signale verbinden

1. Öffne die **Patchbay** und wähle **Alle Ports**, um auch freie Anschlüsse zu sehen.
2. Klicke den Kreuzungspunkt zwischen einem Ausgang deiner Audioquelle und einem TASCAM RackMixer-Eingang. Ein Mono-Eingang hat einen Port. Verbinde bei Stereo jeweils L und R.
3. Verbinde **Master L** und **Master R** mit dem linken und rechten Wiedergabeport deines Audiointerfaces. Zusätzliche Ausgänge kannst du genauso mit den gewünschten Zielen verbinden.
4. Wechsle zum **Mischpult** und stelle die Pegel ein. Ein erneuter Klick auf einen aktiven Kreuzungspunkt trennt die Verbindung.

Audioquellen erscheinen, sobald sie Audioports in derselben JACK- oder PipeWire-Sitzung bereitstellen. Beim Start sind die TASCAM RackMixer-Ports frei, bis du sie verbindest. TASCAM RackMixer speichert die vorhandenen Kanäle, Reglerwerte und Buszuweisungen in `~/.config/klangpult/session.json` beziehungsweise unter `$XDG_CONFIG_HOME/klangpult/`. TASCAM RackMixer übernimmt auch gespeicherte Sitzungen aus früheren Versionen. JACK-Verbindungen gelten für die laufende Audio-Sitzung.

## Alternative Patchbay öffnen

Klicke oben rechts über der Matrix auf **Alternative Patchbay**. Patchichi öffnet sich in einem eigenen Fenster mit einer bearbeitbaren Offline-Szene der aktuellen Ports und Verbindungen. Die Szene liegt als `.patchichi.json` unter `~/.local/share/klangpult/patchichi/` beziehungsweise unter `$XDG_DATA_HOME/klangpult/patchichi/`. Live-Verbindungen bearbeitest du in der Matrix des RackMixers.

Im Browser lädt derselbe Knopf die Szene als Datei herunter, die du in Patchichi öffnen kannst.

## Demo

Öffne die Demo der installierten App mit `klangpult --demo`. Aus dem Quellcode startest du sie im Browser.

```bash
sh start.sh --demo
```

Die Demo zeigt simulierte Pegel, Ports und Effekt-Slots. Aus dem Quellcode braucht sie nur Python 3 ab Version 3.9 sowie einen aktuellen Browser. Mit `--session demo.json` bleiben die Einstellungen der Demo über einen Neustart erhalten.

## Projektstruktur

- `app.py` verwaltet die Mischersitzung und stellt die lokale HTTP-Schnittstelle bereit.
- `desktop.py` startet die Linux-Desktopoberfläche mit GTK und WebKitGTK.
- `native/` enthält die JACK-Audio-Engine, Signalverarbeitung und VST-Anbindung.
- `web/` enthält Mischpult, Patchbay und Fenstersteuerung.
- `packaging/` enthält den Paketbau, den Desktop-Starter und das Programmsymbol.
- `vendor/` enthält den Quellstand und die Herkunftsnachweise von Patchichi.

## Lizenz

Der RackMixer-eigene Quellcode steht unter der GNU General Public License, Version 3 oder jeder späteren Version (GPL-3.0-or-later). [Lizenztext](LICENSE)

Für eingebundene Komponenten gelten ihre jeweiligen Lizenzen. [Hinweise zu Drittkomponenten](THIRD_PARTY_NOTICES.md)
