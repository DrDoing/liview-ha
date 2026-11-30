# Changelog

## 0.15.3 – latest-any.jpg: neuestes Bild auch nachts

- Neue Datei `/media/liview/latest-any.jpg`: immer das zuletzt aufgenommene Bild, auch nachts in Infrarot/Grau, volles Panorama, atomar ersetzt wie `latest.jpg`. `latest.jpg` bleibt das letzte Farbbild.
- `index.json` hat dazu `latest_any_frame` (`pfad`, `zeitpunkt`, `serie`, `width`, `height`) und wird nach jeder Aufnahme neu geschrieben.
- Wunsch von tvsender-ha für das Kamerabild im Live-Kanal.
- Videoformat unverändert (v1)

## 0.15.2 – Zielbitrate der Grafikeinheit einstellbar

- Neue Option `vaapi_bitrate` (Mbit/s, Standard 12, höchstens 25): Zielbitrate, wenn die Grafikeinheit kodiert. Bisher fest 20 Mbit/s; die Encoder-Probe auf HAOS zeigte dabei gleiche Bildqualität wie libx264 bei knapp dreifacher Dateigröße (19,7 statt 6,8 Mbit/s für dieselbe Kamerafahrt).
- Statuskarte und Protokoll nennen die Zielbitrate.
- Videoformat unverändert (v1)

## 0.15.1 – Kodierer je Video

- `index.json` und `videos/<name>.json` nennen je Video den Kodierer: `encoder` ist `cpu` (libx264) oder `vaapi` (Grafikeinheit), bei älteren Videos `null`. Damit kann tvsender-ha beim Wechsel des Kodierers eine neue Runde beginnen.
- Videoformat unverändert (v1)

## 0.15.0 – Videos auf der Grafikeinheit

- Neue Option `encoder`: `cpu` (Standard, libx264 wie bisher) oder `vaapi`. Mit `vaapi` kodiert liview Zeitraffer, Tagesbild, Schwenk und Sternspuren auf der Grafikeinheit (`h264_vaapi`). Format unverändert: H.264 High 5.1, 4K, GOP 2 s, TV-Bereich, BT.709, höchstens 25 Mbit/s; die Grafikeinheit nutzt 20 Mbit/s als Ziel.
- Beim Start prüft liview die Grafikeinheit mit einem kurzen Testbild. Kodiert sie nicht, rechnet liview mit der CPU weiter und nennt den Grund im Protokoll und in der Statuskarte.
- Knopf „Encoder-Probe“ in der Statuskarte: dieselbe 10-s-Kamerafahrt mit CPU und Grafikeinheit, mit Rechenzeit, CPU-Zeit, Größe, Bitrate, Standbild und Video zum Vergleich.
- Die App bekommt Zugriff auf die Grafikeinheit (`video: true`), das Image enthält die VAAPI-Treiber (`mesa-va-drivers`, `vainfo`).
- Videoformat unverändert (v1)

## 0.14.1 – ohne Hintergrund-Upload

- Der Hintergrund-Upload in der Galerie entfällt. tvsender-ha (ab 0.8.0) übernimmt `/media/liview/hintergrund.jpg` nur beim ersten Start in sein Thema „Standard“ und verwaltet Hintergründe danach selbst auf seiner Themen-Seite. Die vorhandene Datei bleibt liegen.
- Videoformat unverändert (v1)

## 0.14.0 – Aufräumen: die schönsten Bilder behalten

- Je Tag wählt liview am Mittag des Folgetags die Bilder aus, die dauerhaft bleiben: Morgenrot und Abendrot (rötestes Bild, wenn der Himmel deutlich rot ist), Mond am Horizont, Sternenhimmel der Nacht, die 3 besten Farbbilder und das Tagesbild jedes Tagesbild-Motivs. Bewertete Bilder bleiben ohnehin. Fehlende Tage holt liview beim Start nach.
- Neuer Reiter „Ausgewählt“: je Tag die behaltenen Bilder mit Grund und Messwerten, Einzelansicht und Bewertung wie unter „Bilder“, Knöpfe „Auswahl neu berechnen“ und „Probelauf jetzt“.
- Löschlauf täglich um 03:30 für Rohbilder, die älter als `aufraeumen_tage` (Standard 14) sind. Neue Option `aufraeumen`: `probe` (Standard) listet nur auf, was gelöscht würde; erst `an` löscht. Bericht unter `aufraeumen/`.
- Sternwache: Der Himmel gilt nur noch als klar, wenn er auch dunkel und gleichmäßig ist. Wolken im Mondlicht und die Dämmerung schalteten bisher fälschlich auf 30-s-Aufnahmen. Der Sensor `sensor.liview_sterne` hat dazu die Attribute `himmel_helligkeit` und `himmel_struktur`.
- Videoformat unverändert (v1)

## 0.13.0 – liview-ha: neues öffentliches Repository, ohne Live-Strom

- Neuer Name **liview-ha**, neues öffentliches Repository `DrDoing/liview-ha`. Es lässt sich in HA ohne Zugriffstoken hinzufügen. Die Ablage `/media/liview` bleibt gleich, Bilder, Videos und Bewertungen der bisherigen App „liview“ werden weiter genutzt. Wie der Umzug geht, steht in der README.
- Der Live-Strom für den Fernseher entfällt: tvsender-ha zeichnet den Kanal „Live“ selbst. Weggefallen sind die Optionen `live_aktiv`, `live_ziel`, `live_hintergrund`, `live_oben`, `live_unten` und `live_auf_abruf`, die Live-Probe in der Galerie und die Warteschleife `live/warten.ts`.
- Das Hintergrundbild für den Live-Kanal lässt sich weiter in der Galerie hochladen. Es liegt fest unter `<storage_path>/hintergrund.jpg`.
- Vorschau am PC: Die Quelle wird als Parameter angegeben (`-Quelle \\<HA-IP>\media\liview`), auch als Netzwerkpfad.
- Videoformat unverändert (v1)

## 0.12.0 – Favoriten und Sterne

- Videos und Bilder lassen sich in der Galerie mit einem Herz (Favorit) und 1–5 Sternen bewerten, beides unabhängig voneinander. Ein zweiter Klick auf denselben Stern nimmt die Sterne weg.
- Reiter „Videos“: Herz und Sterne unter jeder Kachel; ein Klick darauf spielt das Video nicht ab.
- Reiter „Bilder“: Herz und Sterne oben rechts auf jedem Bild (beim Darüberfahren oder wenn bewertet). Ein Klick auf das Bild öffnet die neue Einzelansicht: groß, ← → blättern, Tasten 1–5 / 0 für Sterne, F für das Herz, „Original öffnen“ für die volle Auflösung.
- Filter „nur Favoriten“ und „ab ★“ in beiden Reitern
- `index.json`: jeder Video-Eintrag hat jetzt `favorit` und `sterne`, für einen Favoriten-Kanal in tv_sender. `schema` bleibt 1, es kommen nur Felder dazu.
- Die Bewertungen liegen in einer eigenen Datei `bewertung.db`. Bewertete Bilder sind vor dem kommenden Aufräumen der Rohbilder geschützt.
- Videoformat unverändert (v1)

## 0.11.0 – Live-Strom auf Abruf

- Der Live-Strom läuft nur noch, solange jemand den Kanal „Live“ abruft (`live_auf_abruf`, Standard an). liview fragt dazu alle 2 s bei tv_sender (ab 0.6.0) nach dem Bedarf. Ohne Zuschauer kostet der Strom keine Rechenleistung mehr.
- Warteschleife `/media/liview/live/warten.ts`: das Hintergrundbild als 2-s-Stück im selben Format wie der Strom. tv_sender zeigt es, bis der Strom läuft.
- Status in der Galerie: „auf Abruf bereit“ oder „läuft“
- Kennt tv_sender den Abruf noch nicht, sendet liview wie bisher durchgehend.
- Galerie mit Reitern „Übersicht“, „Videos“ und „Bilder“. Geladen wird nur der sichtbare Reiter, so ist die Seite wieder schnell:
  - Videos erscheinen als Kacheln mit einem Standbild aus der Mitte des Videos, das liview einmal erzeugt und zwischenspeichert. Das Video selbst lädt erst beim Abspielen.
  - Bilder kommen seitenweise, 48 je Seite.
  - Die Tagesauswahl steht oben und gilt für alle Reiter. Die Videos zeigen den gewählten Tag, mit „alle Tage“ alle. Auf den Karten spielt „Video <Tag>“ das Video dieses Tags.
  - Das Hintergrundbild in der Statuskarte wird verkleinert geladen (80 KB statt mehrerer MB).
- Videoformat unverändert (v1)

## 0.10.0 – Sternwache und Sternspuren

- Neue Nachtaufnahme `nacht`: alle 5 min. In jedem Nachtbild werden die Sterne gezählt. Ist der Himmel klar (ab 15 Sternen), nimmt liview alle 30 s ein Bild.
- Neuer Sensor `sensor.liview_sterne` in HA: Anzahl der Sterne und Attribut `klar`
- Sternspuren: Nach jeder klaren Nacht entstehen ein Panoramabild (`sternspuren/<Datum>.jpg`) und ein Video `<Datum>_sternspuren.mp4`, in dem die Spuren wachsen. Rauschen fällt heraus, weil ein Stern nur zählt, wenn er im Bild davor schon da war.
- Galerie: Karte „Sternwache“ mit dem Himmel von eben und dem letzten Sternspuren-Bild
- Neue Optionen `night_enabled`, `night_interval_seconds`, `night_clear_interval_seconds`, `night_min_stars`
- Behoben: Nach einem Neustart in der Nacht nahm die Intervallaufnahme ein Bild, obwohl sie nur bei Tageslicht laufen soll.
- Bilder aus der allerersten Version (Zeit ohne Zeitzone) brechen das Rendern über Nacht nicht mehr ab.
- Videoformat unverändert (v1)

## 0.9.0 – Mondaufgang und Monduntergang

- Neue Mondserien `mondaufgang` und `monduntergang`, nur um Vollmond (`moon_min_illumination`, Standard 90 %):
  - Aufnahme alle 10 s, von 10 min vor bis 90 min nach dem Aufgang, beim Untergang gespiegelt
  - Ausschnitt in Mondrichtung
  - Video standardmäßig in Schwarzweiß (`moon_grayscale`)
- Die Mondserien nehmen auch die grauen Nachtbilder, und sie nutzen Bilder überlappender Sonnenfenster mit. Fenster über Mitternacht gehen.
- Galerie: je eine Karte für Mondauf- und -untergang. Ohne Vollmond zeigt sie den nächsten Termin.
- Neue Optionen `moon_enabled`, `moon_min_illumination`, `moon_interval_seconds`, `moon_minutes_before`, `moon_minutes_after`, `moon_grayscale`
- Videoformat unverändert (v1), Schwarzweiß ändert nur den Inhalt.

## 0.8.1 – Live-Probe

- Knopf „Live-Probe rechnen“ (Statuskarte): Ein voller 60-s-Zyklus des Live-Stroms entsteht als Video und spielt in der Galerie. Damit lässt sich das Aussehen prüfen, ohne Fernseher. Das geht auch in der Vorschau am PC.
- Vorschau am PC: Werte aus Home Assistant über ein eigenes Zugriffstoken (`dev-ha-token.txt`); das Hintergrundbild liest sie von der Freigabe.
- Videoformat unverändert

## 0.8.0 – Live-Strom für den Fernseher

- Neuer Live-Strom (`live_aktiv`), Zyklus von 60 s:
  - Er beginnt mit dem Hintergrundbild. Dann dunkelt der Hintergrund ab, und das neueste Kamerabild erscheint mittig in 3840×1080.
  - Oben stehen Uhrzeit, Datum und Werte aus Home Assistant (z. B. ECOWITT), unten weitere Werte.
  - Am Ende blendet es zurück ins Hintergrundbild.
- Übertragung als ein durchgehender MPEG-TS-Strom per HTTP-POST an tv_sender (`live_ziel`), H.264 4K25, GOP 2 s, ohne SSD-Schreiblast; nach einem Abbruch neuer Versuch nach 30 s
- Hintergrundbild in der Galerie hochladen (Statuskarte), Stand des Live-Stroms im Status
- Schrift DejaVu im Image für die Balken
- Videoformat der Zeitraffer unverändert

## 0.7.1 – Vorschau am PC

- liview schreibt beim Start `optionen.json` (Optionen ohne Kamera-Passwort, mit Standort und Zeitzone) in die Ablage.
- Neuer Vorschau-Modus für den PC (`dev/vorschau.ps1`): liview läuft lokal mit den Bildern von HAOS über die Samba-Freigabe, nur lesend und ohne Kamera. Damit lassen sich neue Versionen vor der Installation prüfen.
- Videoformat unverändert

## 0.7.0 – Galerie mit Karten

- Titel „LiView“ mit Versionsnummer; die Version steht auch in der ersten Protokollzeile.
- Oben je Sonnenserie und Motiv eine Karte:
  - Vorschau des Ausschnitts aus dem letzten Farbbild
  - Info-Symbol mit den Einstellungen, Zeiten relativ zur Sonne mit der heutigen Uhrzeit
  - „Rendern“ für den gewählten Tag und „Letztes Video“, das in einem eigenen Fenster abspielt
- Letztes Bild, Sonnenfenster, Render-Stand und Speicher stehen jetzt in einer eigenen Karte „Status“ vor den Videos.
- Videoformat unverändert

## 0.6.0 – Zeitraum rendern, Zeitlupe

- Galerie: neues Formular „Zeitraum rendern“. Es macht einen Zeitraffer aus beliebiger Uhrzeit von–bis des gewählten Tags. Der Ausschnitt ist frei oder aus Vorschlägen wählbar (Mitte, West, Ost, wie ein Motiv). Die Konfiguration bleibt dabei unberührt.
- Zeitlupe: Ist ein Zeitraffer kürzer als die gewünschte Mindestlänge, laufen die Bilder langsamer und blenden fließend ineinander (höchstens 1 s je Bild). Für Motive gibt es dazu das neue Feld `zeitlupe`.
- Aus gemischten Serien (5-s-, 30-s- und 60-s-Bilder) wählt der Zeitraum einen gleichmäßigen Abstand, damit das Tempo nicht springt.
- Alle Videos tragen jetzt einheitlich das Seitenverhältnis 1:1 je Pixel (SAR); vorher fehlte es bei der Zeitlupe.
- Videoformat unverändert

## 0.5.2

- Protokoll zusätzlich als Datei unter `<storage_path>/logs/liview.log` (5 Dateien zu je 2 MB, rotierend), damit es über eine Samba-Freigabe lesbar ist. Das Protokoll in HA bleibt unverändert.

## 0.5.1

- Die Galerie-Seite wird nicht mehr zwischengespeichert. Bisher zeigte HA nach einem Update weiter die alte Seite, zum Beispiel ohne die Motive.

## 0.5.0 – Motive

- Neue Option `motive`: beliebig viele Ausschnitte mit eigenem Zeitplan, Zeiten auch relativ zur Sonne (`sonnenaufgang+30`, `mittag`). Drei Arten:
  - `zeitraffer`: Zeitraffer eines Ausschnitts, auf 4K hochskaliert; überlappende Fenster teilen sich die Aufnahmen
  - `tagesbild`: ein Bild pro Tag, Video der letzten Tage mit weicher Überblendung; nimmt rückwirkend auch Intervallbilder
  - `schwenk`: Kamerafahrt mit Subpixel-Genauigkeit über das schönste Bild eines Zeitraums
- Beispiele `tal-west`, `gipfel` und `schwenk` sind voreingestellt.
- Jedes Bild bekommt eine Regelbewertung (Farbigkeit, Kontrast, Abendrot); ältere Bilder werden bei Bedarf nachbewertet.
- Galerie: Motive mit Zeitfenster und Knopf „rendern“ für den gewählten Tag
- Geplante Videos warten, wenn gerade ein anderes rendert, statt auszufallen.
- Videoformat unverändert

## 0.4.0 – Ausschnitt nach Sonnenrichtung

- Neue Position `sonne` (jetzt Standard für Auf- und Untergang): Der Ausschnitt liegt dort, wo die Sonne beim Auf- oder Untergang steht. Liegt die Sonne neben dem Bild, kommt er an den nächsten Rand. Das ist unabhängig vom Wetter; die Helligkeitssuche `auto` lag bei Bewölkung daneben.
- Neue Optionen `camera_azimuth` (Richtung der Bildmitte, 0 = Nord) und `camera_fov` (Blickwinkel, 180)
- Protokoll nennt Sonnenazimut und Lage im Panorama
- Videoformat unverändert

## 0.3.0 – Schnittstelle für andere Add-ons

- `/media/liview/index.json`: Videoliste mit Formatkennung und letztes Farbbild, atomar geschrieben
- `/media/liview/latest.jpg`: letztes Farbbild als volles Panorama
- Videos mit fester GOP von 2 s und höchstens 25 Mbit/s, damit sie sich ohne Umwandlung zu HLS zusammensetzen lassen und im WLAN laufen
- Protokoll nennt die Bitrate jedes Videos

## 0.2.0 – Etappe 2: Sonnenaufgang und Sonnenuntergang

- Sonnenzeiten aus dem Standort in Home Assistant. Um Auf- und Untergang laufen Bildserien alle 5 s (40 min vorher bis 30 min nachher, beim Untergang gespiegelt).
- Nach jedem Fenster entsteht automatisch ein Zeitraffer in 3840×2160: ein 16:9-Ausschnitt aus dem Panorama in voller Auflösung, ohne Skalierung, entflackert, H.264.
- Der Ausschnitt sitzt automatisch auf der hellsten Himmelsstelle oder fest per `sunrise_position` / `sunset_position` (0–100 %).
- Infrarot-Bilder (schwarz-weiß) bleiben aus dem Zeitraffer draußen.
- Videos unter `/media/liview/videos`, in der Galerie abspielbar. Neuer Knopf „Aus dieser Serie rendern“.
- Intervallaufnahme standardmäßig nur bei Tageslicht (`interval_daylight_only`)
- Protokoll ohne Anmelde-Token und ohne eine Zeile pro Planerlauf
- Bei der Zeitumstellung werden keine Bilder mehr überschrieben.

## 0.1.2

- Start über `with-contenv`: Zeitzone und Supervisor-Token kommen jetzt im Programm an. Damit gilt die Ortszeit, und die Weboberfläche ist nur noch über Home Assistant erreichbar.
- Protokoll zeigt, ob Home Assistant erkannt wurde

## 0.1.1

- Ortszeit statt UTC: Zeitzonendaten im Image, Rückfall auf die Zeitzone aus Home Assistant
- Galerie aktualisiert die Tagesliste alle 30 Sekunden selbst
- Speicheranzeige ohne doppelte Zeilen, mit Gerät des Datenträgers

## 0.1.0

- Erste Version: Intervallaufnahme von der Reolink-Kamera, Ablage mit Index, Ingress-Galerie
