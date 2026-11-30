# liview-ha

Home-Assistant-App: holt Bilder von einer Reolink-Kamera (gedacht für die Duo 3V PoE) und macht daraus Zeitraffer, Kamerafahrten und Tagesbilder.

Stand **0.15.3**: Bilder in festen Abständen holen und in einer Galerie anzeigen, Videos und Bilder mit Herz und Sternen bewerten, Rohbilder aufräumen und dabei die schönsten behalten, Videos wahlweise auf der Grafikeinheit kodieren. Dazu kommen automatische 4K-Zeitraffer von Sonnenaufgang und Sonnenuntergang, um Vollmond auch von Mondaufgang und Monduntergang, Sternspuren aus klaren Nächten, frei konfigurierbare Motive (Zeitraffer eines Ausschnitts, Tagesbild, Kamerafahrt über das schönste Bild) und eine Datei-Schnittstelle für andere Apps, z. B. [tvsender-ha](https://github.com/DrDoing/tvsender-ha) für Fernsehkanäle. Änderungen stehen in [liview-ha/CHANGELOG.md](liview-ha/CHANGELOG.md).

Neuere HA-Versionen nennen Add-ons „Apps“. Die Wege unten verwenden diese Bezeichnungen.

## Vorbereitung

1. **Kamera:** feste IP-Adresse, eigener Benutzer mit Leserechten. Die HTTP- oder HTTPS-API muss eingeschaltet sein (Reolink-App → Einstellungen → Netzwerk → Erweitert → Server-Einstellungen).
2. **HAOS-Daten auf SSD (empfohlen):** Einstellungen → System → Speicher → ⋮ → „Datenträger verschieben“. **Die Ziel-SSD wird gelöscht.**

## Installation

1. In HA: Einstellungen → Apps → „App installieren“ (unten rechts) → ⋮ → Repositories → `https://github.com/DrDoing/liview-ha` hinzufügen.
2. „liview-ha“ installieren. Das Image wird auf dem HAOS-Rechner gebaut, das dauert einige Minuten.
3. Unter „Konfiguration“ Kamera-IP, Benutzer und Passwort eintragen, dann starten. „In Seitenleiste anzeigen“ und „Watchdog“ einschalten.
4. Im Protokoll stehen die Zeitzone und die Belegung aller Datenträger unter `/media`. Erscheint dort eine zusätzliche SSD, `storage_path` auf diese setzen, zum Beispiel `/media/<Label>/liview`.
5. Die Galerie öffnest du über „liview-ha“ in der Seitenleiste.

**Update:** Im Store ⋮ → „Nach Updates suchen“, dann bei liview-ha „Aktualisieren“. Das Image wird neu gebaut.

## Optionen

| Option | Bedeutung |
|---|---|
| `camera_host` | IP-Adresse der Kamera |
| `camera_protocol` | `http` oder `https` (selbstsigniert, wird nicht geprüft) |
| `camera_username`, `camera_password` | Zugangsdaten der Kamera |
| `camera_channel` | 0 = Panorama der Duo |
| `storage_path` | Ablageort, muss unter `/media` liegen |
| `capture_interval_seconds` | Abstand der Intervallaufnahmen, 0 = aus |
| `capture_from`, `capture_until` | Zeitfenster, auch über Mitternacht |
| `interval_daylight_only` | Intervallaufnahme nur, wenn die Sonne höher als −6° steht |
| `sun_interval_seconds` | Abstand der Bilder in den Sonnenfenstern |
| `sun_minutes_before`, `sun_minutes_after` | Fenster um den Sonnenaufgang; beim Untergang gespiegelt |
| `sunrise_enabled`, `sunset_enabled` | Fenster ein/aus |
| `sunrise_position`, `sunset_position` | `sonne` (Sonnenrichtung beim Ereignis), `auto` (hellste Himmelsstelle) oder 0–100 = Lage des 16:9-Ausschnitts im Panorama von links |
| `camera_azimuth` | Himmelsrichtung der Bildmitte in Grad (0 = Nord, 90 = Ost) |
| `camera_fov` | horizontaler Blickwinkel des Panoramas in Grad |
| `video_fps` | Bilder pro Sekunde im Video |
| `motive` | Liste frei konfigurierbarer Motive, siehe unten |
| `moon_enabled` | Mondserien an/aus, siehe unten |
| `moon_min_illumination` | nur wenn der Mond mindestens so viel Prozent beleuchtet ist (90 = Vollmond ± 2 Tage) |
| `moon_interval_seconds` | Abstand der Bilder in den Mondfenstern |
| `moon_minutes_before`, `moon_minutes_after` | Fenster um den Mondaufgang; beim Untergang gespiegelt |
| `moon_grayscale` | Mondvideos in Schwarzweiß |
| `night_enabled` | Sternwache und Sternspuren an/aus, siehe unten |
| `night_interval_seconds` | Abstand der Nachtbilder bei bewölktem Himmel |
| `night_clear_interval_seconds` | Abstand der Nachtbilder bei klarem Himmel |
| `night_min_stars` | ab so vielen Sternen gilt der Himmel als klar |
| `aufraeumen` | `probe` (Standard): nur auflisten, was gelöscht würde; `an`: Rohbilder wirklich löschen; `aus` |
| `aufraeumen_tage` | Rohbilder bleiben mindestens so viele Tage (Standard 14, mindestens 7) |
| `encoder` | `cpu` (Standard, libx264) oder `vaapi` (Grafikeinheit), siehe „Videos auf der Grafikeinheit“ |
| `vaapi_bitrate` | Zielbitrate der Grafikeinheit in Mbit/s (Standard 12, 2–25) |

## Mond

Um Vollmond nimmt liview Mondaufgang (`mondaufgang`) und Monduntergang (`monduntergang`) auf. Das Fenster läuft standardmäßig von 10 min vor bis 90 min nach dem Aufgang, beim Untergang gespiegelt. Daraus entsteht ein Zeitraffer, auch wenn das Fenster über Mitternacht geht. Der 16:9-Ausschnitt in voller Höhe liegt in der Mondrichtung, gerechnet für die Mitte der Zeit über dem Horizont. Steht der Mond weit neben dem Bild, plant liview nichts. Überschneidet sich das Fenster mit einem Sonnenfenster, nutzt es dessen Bilder mit, auch die grauen Nachtbilder. Nachts schaltet die Kamera selbst auf Schwarzweiß.

Die Lage im Bild hängt an `camera_azimuth`. Die Mondscheibe ist im Panorama nur etwa 21 px groß und wird nachts meist überbelichtet. Wirken soll vor allem die mondbeschienene Landschaft.

## Sternwache und Sternspuren

Nachts zwischen Abend- und Morgendämmerung (Sonne unter −6°) nimmt liview alle 5 min ein Bild (Serie `nacht`) und zählt darin die Sterne. Ab `night_min_stars` (15) gilt der Himmel als klar, dann nimmt liview alle 30 s ein Bild. Dazu muss der Himmel auch dunkel und gleichmäßig sein (Helligkeit höchstens 25, Struktur höchstens 8): Wolken im Mondlicht und die Dämmerung ergeben sonst Hunderte scheinbare Sterne. Die Zahl steht als Sensor `sensor.liview_sterne` in HA, mit den Attributen `klar`, `himmel_helligkeit` und `himmel_struktur`. Damit lassen sich auch Automationen bauen.

Nach der Morgendämmerung entstehen aus einer klaren Nacht (mindestens 20 klare Bilder) die Sternspuren:

- `sternspuren/<Datum>.jpg`: das ganze Panorama, Landschaft als rauscharmer Mittelwert der Nacht
- Video `<Datum>_sternspuren.mp4`: Ausschnitt nach Norden, die Spuren wachsen über die Nacht

Ein Stern zählt nur, wenn er im Bild davor in der Nähe schon da war. So bleibt das Rauschen draußen. Das Datum ist der Abend, an dem die Nacht begann. Die Rechnung dauert etwa 1 s je Bild, bei einer ganz klaren Nacht also rund 25 min.

## Videos auf der Grafikeinheit

Mit `encoder: vaapi` kodiert liview die Videos auf der Grafikeinheit (VAAPI, `h264_vaapi` über `/dev/dri/renderD128`) statt mit libx264 auf der CPU. Das Format bleibt gleich: H.264 High 5.1, 3840×2160, feste GOP von 2 s, TV-Bereich, BT.709, höchstens 25 Mbit/s. Die Grafikeinheit arbeitet mit einer Zielbitrate (`vaapi_bitrate`, Standard 12 Mbit/s) statt mit gleichbleibender Qualität wie libx264 (CRF 20). Gemessen am 29.11.2026 mit derselben 10-s-Kamerafahrt: libx264 72 s CPU-Zeit und 6,8 Mbit/s, Grafikeinheit 21 s CPU-Zeit bei 20 Mbit/s Ziel und kaum unterscheidbarem Bild (PSNR 43,6 dB zwischen beiden). Die Rechenzeit war gleich, weil das Erzeugen der Bilder den Takt vorgibt. Beim Start prüft liview mit einer Sekunde Testbild, ob die Grafikeinheit kodiert; klappt das nicht, rechnet es mit der CPU und schreibt den Grund ins Protokoll.

**Encoder-Probe** (Statuskarte unter „Übersicht“): rechnet dieselbe 10-s-Kamerafahrt über das letzte Farbbild mit CPU und Grafikeinheit und zeigt Rechenzeit, CPU-Zeit von ffmpeg, Größe und Bitrate, dazu je ein Standbild und das Video zum Vergleich. Am PC (Vorschau) gibt es keine Grafikeinheit, dort rechnet nur die CPU.

## Aufräumen

Rohbilder belegen 4–5 GB am Tag. liview behält je Tag nur die schönsten dauerhaft und löscht den Rest nach `aufraeumen_tage` Tagen. Videos und Sternspuren-Bilder sind keine Rohbilder und bleiben immer.

**Auswahl:** Für jeden Tag am Mittag des Folgetags, dann sind Nacht und Monduntergang vorbei. Fehlende Tage holt liview beim Start nach. Behalten werden:

| Grund | Regel |
|---|---|
| Morgenrot, Abendrot | rötestes Bild der Sonnenserie, wenn mindestens 0,3 % des Himmels kräftig rot, orange oder rosa sind (Sättigung ab 0,30) oder 4 % zart (ab 0,15); Himmel bis zum Grat, gelernt aus klaren Mittagsbildern |
| Mond | erstes Bild nach dem Mondaufgang bzw. letztes vor dem Untergang, auf dem der Mond als heller runder Fleck zu sehen ist, der sich bewegt (Lampen bleiben stehen); meist nur abends im Dunkeln |
| Sternenhimmel | Bild mit den meisten Sternen der Nacht, ab 30 Sternen bei dunklem, gleichmäßigem Himmel |
| Bestes des Tages | die 3 Farbbilder mit der höchsten Regelbewertung, mindestens 2 h auseinander |
| Tagesbild | das Tagesbild jedes Tagesbild-Motivs, sonst bricht dessen Video |
| bewertet | jedes Bild mit Herz oder Sternen, auch nachträglich |

Geeicht sind die Schwellen im November 2026 an der Duo 3V: über 16 Tage blieben je Tag etwa 4–8 Bilder. Der Reiter **„Ausgewählt“** zeigt je Tag die behaltenen Bilder mit Grund und den gemessenen Werten; „Auswahl neu berechnen“ rechnet den oben gewählten Tag neu.

**Löschen:** täglich um 03:30 alle Rohbilder, die älter als `aufraeumen_tage` sind, eine fertige Auswahl haben und weder ausgewählt noch bewertet sind. Mit `aufraeumen: probe` (Standard) schreibt liview nur auf, was gelöscht würde: im Protokoll, im Reiter „Ausgewählt“ und als `aufraeumen/probelauf-<Datum>.json`. Erst `aufraeumen: an` löscht wirklich, Datei, Vorschaubild und Eintrag in `liview.db`; danach steht der Bericht in `aufraeumen/loeschlauf-<Datum>.json`. Die Vorschau am PC löscht nie.

## Motive

Ein Motiv ist ein 16:9-Ausschnitt des Panoramas mit eigenem Zeitplan. `x`, `y` und `breite` sind Pixel des Originals (7680×2160), die Höhe ergibt sich aus 16:9. Ist ein Ausschnitt kleiner als 3840 breit, wird er auf 4K hochskaliert; bei 1920 (zweifach) bleibt das ordentlich, darunter wird es weich. Jedes Motiv erzeugt `videos/<Tag>_<name>.mp4` im selben Format wie die Sonnenvideos. In der Galerie hat jedes Motiv und jede Sonnenserie eine eigene Karte. Sie zeigt eine Vorschau des Ausschnitts aus dem letzten Bild und hinter dem Info-Symbol die Einstellungen. Unten auf der Karte stehen „Rendern“ (für den Tag, der unter „Bilder“ gewählt ist) und „Letztes Video“.

| Feld | Bedeutung |
|---|---|
| `name` | Kleinbuchstaben, Ziffern, `-`; zugleich Serien- und Videoname |
| `typ` | `zeitraffer`, `tagesbild` oder `schwenk` |
| `x`, `y`, `breite` | Ausschnitt; beim Schwenk der Startausschnitt |
| `von`, `bis` | `HH:MM` oder relativ zur Sonne: `sonnenaufgang+30`, `sonnenuntergang-15`, `mittag` (Sonnenhöchststand); Abstand in Minuten |
| `intervall` | Zeitraffer: Abstand der Bilder in Sekunden (Standard 10) |
| `tage` | Tagesbild: so viele zurückliegende Tage kommen ins Video (Standard 30) |
| `dauer` | Tagesbild und Schwenk: Ziellänge in Sekunden (Standard 15) |
| `ziel_x`, `ziel_y`, `ziel_breite` | Schwenk: Zielausschnitt; eine andere Breite ergibt einen Zoom |
| `zeitlupe` | Zeitraffer: Mindestlänge in Sekunden; ist das Video kürzer, laufen die Bilder langsamer und blenden ineinander (0 = aus) |
| `aktiv` | `false` schaltet das Motiv ab |

- **zeitraffer**: Bilder zwischen `von` und `bis`, Video danach. Überlappt das Fenster mit einem anderen, teilen sich beide die Aufnahmen; die Kamera wird nicht doppelt gefragt.
- **tagesbild**: Ein Bild pro Tag zum Zeitpunkt `von`. Das Video zeigt die letzten `tage` Tage, jedes Bild steht 0,25–2 s und blendet weich ins nächste über. Fehlt die eigene Aufnahme, nimmt es das nächstgelegene Farbbild (höchstens 45 min daneben), auch rückwirkend aus den Intervallbildern.
- **schwenk**: Aus allen Farbbildern zwischen `von` und `bis` wählt eine Regelbewertung das eindrucksvollste aus (Farbigkeit, Kontrast, Abendrot, keine ausgefressenen Lichter). Darüber fährt die Kamera vom Start- zum Zielausschnitt, mit sanftem Anfahren und Abbremsen und je 1 s Stillstand am Anfang und am Ende.

**Zeitraum rendern** (Galerie, unter „Bilder“): Einen Zeitraffer aus einem beliebigen Zeitraum eines Tages machst du ohne Konfiguration. Tag oben wählen, dann von, bis, Ausschnitt und Mindestlänge einstellen und auf „Zeitraffer rendern“ drücken. Das Video heißt `<Tag>_zeitraum-<von>-<bis>.mp4` oder so, wie du es im Feld Name angibst.

**Bewerten** (Galerie, Reiter „Videos“ und „Bilder“): Jedes Video und jedes Bild bekommt auf Wunsch ein Herz (Favorit) und 1–5 Sterne, beides unabhängig voneinander. Ein zweiter Klick auf denselben Stern nimmt die Sterne wieder weg. Ein Klick auf ein Bild öffnet die Einzelansicht; dort blättern ← und →, 1–5 setzen Sterne, 0 nimmt sie weg, F schaltet das Herz. Mit „nur Favoriten“ und „ab ★“ zeigen beide Reiter nur bewertete Einträge. Die Bewertungen liegen in `bewertung.db` neben `liview.db`; bewertete Bilder werden beim späteren Aufräumen nie gelöscht.

Mitgeliefert sind drei Beispiele: `tal-west` (Ausschnitt links, Sonnenaufgang bis drei Stunden danach), `gipfel` (Ausschnitt Mitte zum Sonnenhöchststand) und `schwenk` (West nach Ost über das schönste Bild des Tages).

## Schnittstelle für andere Add-ons

Andere Apps (z. B. `tvsender-ha`) lesen nur aus `/media/liview` und brauchen dafür `map: - type: media, read_only: true`. Alle Dateien werden atomar ersetzt.

| Datei | Inhalt |
|---|---|
| `index.json` | `schema`, `erzeugt`, `format` (aktuelle Formatkennung), `videos[]` (neueste zuerst: `name`, `pfad`, `serie`, `tag`, `dauer_s`, `groesse`, `zeitpunkt`, `width`, `height`, `fps`, `codec`, `format`, `encoder` (`cpu`, `vaapi` oder `null` bei älteren Videos), `favorit` (true/false), `sterne` (0–5)), `latest_frame` (`pfad`, `zeitpunkt`, `serie`, `width`, `height`), `latest_any_frame` (dieselben Felder für das neueste Bild überhaupt) |
| `latest.jpg` | letztes Farbbild, volles Panorama 7680×2160 |
| `latest-any.jpg` | neuestes Bild überhaupt, nachts also das Infrarot-/Graubild, volles Panorama |
| `videos/*.mp4` | 3840×2160, H.264 High L5.1, TV-Bereich, BT.709, GOP 2 s, höchstens 25 Mbit/s, kein Ton |

Pfade in `index.json` sind relativ zu `/media/liview`. Nur Videos mit gleicher `format`-Kennung lassen sich ohne Umwandlung aneinanderhängen. `*.part*`-Dateien sind unfertig. `liview.db` und `bewertung.db` gehören nicht zur Schnittstelle, ebenso wenig `optionen.json` (Optionen ohne Kamera-Passwort, für die Vorschau am PC) und `logs/liview.log`: Das ist eine Kopie des Protokolls, 5 Dateien zu je 2 MB, rotierend. Rohbilder unter `frames/` räumt liview auf, siehe unten.

## Lokal entwickeln (Windows)

```bash
python -m venv .venv
.venv/Scripts/pip install -r liview-ha/requirements.txt
cp dev-options.example.json dev-options.json   # Zugangsdaten eintragen
LIVIEW_OPTIONS=../dev-options.json .venv/Scripts/python -m app.camera --test   # im Ordner liview-ha/
```

Ohne Supervisor ist die Galerie unter http://localhost:8099 ohne Zugangsbeschränkung erreichbar.

### Vorschau mit den Daten von HAOS

Ist die Samba-Freigabe von HAOS erreichbar, läuft liview-ha auf dem PC mit den echten Bildern. So lässt sich eine neue Version prüfen, bevor sie installiert wird:

```bash
powershell -File dev/vorschau.ps1 -Quelle \\<HA-IP>\media\liview
```

Danach ist die Galerie unter http://localhost:8097 erreichbar, nur auf diesem PC. Beim ersten Start legt das Skript `.venv` an.

- **Nur lesend:** Bilder, Videos und die Datenbank kommen aus der Freigabe (`-Quelle`). Die Datenbank wird jede Minute als Kopie neu übernommen.
- **Keine Kamera:** Die Vorschau nimmt nichts auf und plant nichts.
- **Eigene Ablage:** Gerenderte Videos, Vorschaubilder und das Protokoll landen in `vorschau-media/`.
- **Optionen:** Motive, Standort und Zeitzone liest die Vorschau aus `optionen.json`, die liview auf HAOS beim Start ohne Kamera-Passwort exportiert. Fehlt die Datei, nimmt sie `dev-options.json` (mit `"_standort": [breite, länge]`) oder die Vorlage.

## Umzug von „liview“

liview-ha ist der Nachfolger der App „liview“ und arbeitet mit derselben Ablage weiter. Bilder, Videos, Datenbank und Bewertungen bleiben erhalten, wenn `storage_path` gleich bleibt (Standard `/media/liview`).

1. Konfiguration der alten App sichern: Konfiguration → ⋮ → „Als YAML bearbeiten“, alles kopieren.
2. Alte App stoppen, „Beim Booten starten“ und „Watchdog“ ausschalten. Beide gleichzeitig würden dieselbe Kamera abfragen und in dieselbe Datenbank schreiben.
3. liview-ha installieren, die gesicherte Konfiguration einfügen (Einträge `live_*` weglassen), dann starten.
4. Läuft alles, die alte App deinstallieren.
