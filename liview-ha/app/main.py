"""Einstieg: Planer fuer Aufnahmen und Videos, Weboberflaeche fuer Ingress."""

import dataclasses
import json
import logging
import logging.handlers
import os
import subprocess
import threading
import time as clock
from datetime import date, datetime, time, timedelta
from pathlib import Path

import uvicorn
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image
from pydantic import BaseModel, Field

from . import aufraeumen, config, ha, motive, render, stars, sun
from .camera import ReolinkCamera
from .publish import Publisher
from .store import NO_RATING, Frame, Store, storage_report

log = logging.getLogger("liview")

WEB_DIR = Path(__file__).parent / "web"
VERSION = config.version()
# Ingress-Proxy des Supervisors; nur er darf unter HAOS auf den Port.
INGRESS_PROXY = "172.30.32.2"
PORT = int(os.environ.get("LIVIEW_PORT", "8099"))
# Bilder im Infrarot-Modus sind grau (Saettigung 0); sie gehoeren nicht in einen Zeitraffer.
MIN_SATURATION = 2.0
# Nach Fensterende kurz warten, falls die letzte Aufnahme noch laeuft.
RENDER_DELAY = timedelta(seconds=30)
# Geplante Videos warten so lange, wenn gerade ein anderes rendert.
RENDER_WAIT_SECONDS = 3600
# Tagesbild: so weit darf das naechste Farbbild vom gewuenschten Zeitpunkt entfernt sein.
DAILY_TOLERANCE = timedelta(minutes=45)
# Schwenk: Kandidaten hoechstens einmal pro Minute, die 5-s-Serien sind fast gleich.
PAN_CANDIDATE_SPACING = 60
# Ein Motiv-Zeitraffer nimmt nur auf, wenn die letzte Aufnahme (gleich welcher
# Serie) laenger als dieser Anteil seines Intervalls her ist; ueberlappende
# Fenster teilen sich so die Bilder, statt die Kamera doppelt zu fragen.
SHARE_FACTOR = 0.8
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
# Protokolldatei unter <storage_path>/logs: 5 Dateien zu je 2 MB, reicht fuer einige Wochen.
LOG_FILE_BYTES = 2_000_000
LOG_FILE_COUNT = 5
# Vorschau-Modus am PC (LIVIEW_SOURCE): Optionen-Export auf HAOS und Abgleich der Datenbank.
PREVIEW_OPTIONS = "optionen.json"
PREVIEW_SYNC_SECONDS = 60
PREVIEW_PORT = 8097
# Mond: so weit (Anteil der Bildbreite) darf er neben dem Bild stehen, der Ausschnitt kommt dann an den Rand.
MOON_EDGE = 0.1
# Fuer die Galerie: so weit im Voraus wird der naechste Vollmond-Termin gesucht.
MOON_LOOKAHEAD_DAYS = 32
# Nacht: Serie der Sternwache und Name der Sternspuren (Video und Bild).
NIGHT_SERIES = "nacht"
TRAILS_SERIES = "sternspuren"
# Sternspuren: zwei Bilder gehoeren zusammen, wenn sie hoechstens so viele Aufnahmeabstaende bei
# klarem Himmel auseinander liegen; darunter entstehen keine Spuren, nur Punkte.
NIGHT_LINK_FACTOR = 3
# So viele klare Bilder braucht eine Nacht, sonst gibt es keine Sternspuren (20 = 10 min bei 30 s).
NIGHT_MIN_CLEAR = 20
# Der Sensor in HA fuer die Sternwache.
SKY_SENSOR = "sensor.liview_sterne"
# Encoder-Probe: so lang ist die Kamerafahrt, die mit CPU und Grafikeinheit gerechnet wird.
ENCODER_PROBE_SECONDS = 10


def taken(frame: Frame) -> datetime:
    moment = datetime.fromisoformat(frame.taken_at)
    # Die ersten Bilder (vor 0.1.1) stehen ohne Zeitzone in der Datenbank: Ortszeit.
    return moment if moment.tzinfo else moment.astimezone()


def regular_spacing(frames: list[Frame]) -> float:
    """Abstand fuer gleichmaessiges Tempo aus gemischten Serien (5-s-, 30-s- und 60-s-Bilder).

    Massgeblich sind die groesseren Luecken (90. Perzentil): dichtere Abschnitte
    werden auf dieses Mass ausgeduennt, sonst liefe der Zeitraffer dort langsamer.
    """
    gaps = sorted((taken(b) - taken(a)).total_seconds() for a, b in zip(frames, frames[1:]))
    if not gaps:
        return 0.0
    return gaps[int(0.9 * (len(gaps) - 1))] * SHARE_FACTOR


def thin(frames: list[Frame], min_seconds: float) -> list[Frame]:
    """Bilder so ausduennen, dass zwischen zweien mindestens min_seconds liegen."""
    kept, last = [], None
    for frame in frames:
        moment = taken(frame)
        if last is None or (moment - last).total_seconds() >= min_seconds:
            kept.append(frame)
            last = moment
    return kept


def setup_timezone(opts: config.Options) -> None:
    """Ortszeit einstellen; alle Zeitfenster und Dateinamen haengen daran.

    Der Supervisor setzt TZ. Fehlt es, kommt die Zeitzone aus der HA-Konfiguration.
    """
    zone = os.environ.get("TZ")
    if not zone and opts.in_home_assistant:
        try:
            zone = ha.core_config().get("time_zone")
        except Exception as exc:  # noqa: BLE001
            log.warning("Zeitzone aus Home Assistant nicht lesbar: %s", exc)
    if zone and hasattr(clock, "tzset"):
        os.environ["TZ"] = zone
        clock.tzset()
    log.info("Zeitzone %s, Ortszeit %s", zone or "-", datetime.now().astimezone().isoformat(timespec="seconds"))


def setup_file_log(opts: config.Options) -> None:
    """Protokoll zusaetzlich als Datei, damit es ueber die Samba-Freigabe lesbar ist.

    Das Protokoll im Supervisor (stdout) bleibt unveraendert. Geht die Datei nicht,
    laeuft liview ohne sie weiter.
    """
    folder = opts.storage_path / "logs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            folder / "liview.log", maxBytes=LOG_FILE_BYTES, backupCount=LOG_FILE_COUNT - 1, encoding="utf-8")
    except OSError as exc:
        log.warning("Protokolldatei unter %s nicht moeglich: %s", folder, exc)
        return
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logging.getLogger().addHandler(handler)


def in_window(now: time, start: time, end: time) -> bool:
    if start <= end:
        return start <= now <= end
    return now >= start or now <= end  # Fenster ueber Mitternacht


class Liview:
    def __init__(self, opts: config.Options, source: Path | None = None):
        """source setzt den Vorschau-Modus: Bilder von dort nur lesen, nichts aufnehmen, nichts planen."""
        self.opts = opts
        self.preview = source is not None
        self.store = Store(opts.storage_path, source)
        self.publisher = Publisher(self.store, MIN_SATURATION, render.format_id(opts.video_fps))
        self.camera = ReolinkCamera(opts)
        self.camera_lock = threading.Lock()
        self.render_lock = threading.Lock()
        self.last_error: str | None = None
        self.render_state: dict = {"running": None, "last": None, "error": None}
        self.windows: list[sun.Window] = []
        self.next_moon: date | None = None  # naechster Tag mit Mondfenster, fuer die Galerie
        # Sternwache: letzte Zaehlung, und je Nacht (Datum des Abends) die Zahl klarer Bilder.
        self.sky: dict = {"sterne": None, "klar": False, "zeit": None}
        self.clear_frames: dict[str, int] = {}
        self.night_window: sun.Window | None = None
        self.motive = {item.name: item for item in opts.motive if item.aktiv}
        self.motif_plan: list[dict] = []
        self.last_capture = 0.0  # clock.monotonic() der letzten gelungenen Aufnahme
        self.observer = None
        self.scheduler = BackgroundScheduler(timezone=sun.local_zone())
        self.cleanup = aufraeumen.Cleanup(self.store, opts, lambda: self.observer, self.daily_pictures, self.preview)
        self.vaapi_error: str | None = "nicht geprueft"
        self.encoder_state: dict = {"laeuft": False, "fertig": None, "fehler": None, "ergebnisse": []}

    def choose_encoder(self) -> None:
        """Grafikeinheit kurz pruefen; encoder: vaapi nur, wenn sie wirklich kodiert, sonst CPU."""
        render.set_encoder("cpu", self.opts.vaapi_bitrate)
        self.vaapi_error = render.check_vaapi()
        if self.opts.encoder == "vaapi" and not self.vaapi_error:
            render.set_encoder("vaapi")
            log.info("Videos auf der Grafikeinheit (h264_vaapi, %s, %d Mbit/s)", render.VAAPI_DEVICE,
                     render.VAAPI_BITRATE)
            return
        render.set_encoder("cpu")
        if self.opts.encoder == "vaapi":
            log.warning("Grafikeinheit nicht nutzbar, Videos mit der CPU: %s", self.vaapi_error)
        else:
            log.info("Videos mit der CPU (libx264); Grafikeinheit %s", "verfuegbar" if not self.vaapi_error
                     else "nicht verfuegbar")

    @property
    def probe_dir(self) -> Path:
        return self.store.work_dir / "encoder-probe"

    def encoder_probe(self) -> None:
        """Dieselbe 10-s-Kamerafahrt ueber das letzte Farbbild mit CPU und Grafikeinheit:
        Rechenzeit, CPU-Zeit von ffmpeg, Groesse und je ein Standbild zum Vergleich."""
        if not self.render_lock.acquire(blocking=False):
            self.encoder_state["fehler"] = "es laeuft gerade ein Render-Auftrag"
            return
        try:
            self.encoder_state.update(laeuft=True, fehler=None, ergebnisse=[])
            frame = self.store.latest_color(MIN_SATURATION)
            if not frame:
                raise ValueError("noch kein Farbbild")
            self.probe_dir.mkdir(parents=True, exist_ok=True)
            half = frame.width // 2
            start, end = (0, 0, half, frame.height), (frame.width - half, 0, half, frame.height)
            for encoder in render.ENCODERS:
                entry: dict = {"encoder": encoder}
                self.encoder_state["ergebnisse"].append(entry)
                if encoder == "vaapi" and self.vaapi_error:
                    entry["fehler"] = self.vaapi_error
                    continue
                target = self.probe_dir / f"{encoder}.mp4"
                before, started = os.times(), clock.monotonic()
                try:
                    render.pan(self.store.file(frame), target, self.opts.video_fps, start, end,
                               ENCODER_PROBE_SECONDS, self.store.work_dir, encoder=encoder)
                except Exception as exc:  # noqa: BLE001 - steht in der Tabelle
                    entry["fehler"] = str(exc)[-300:]
                    continue
                after = os.times()
                size = target.stat().st_size
                entry.update(rechenzeit_s=round(clock.monotonic() - started, 1),
                             cpu_s=round(after.children_user + after.children_system
                                         - before.children_user - before.children_system, 1),
                             bytes=size, mbit_s=round(size * 8 / ENCODER_PROBE_SECONDS / 1e6, 1))
                subprocess.run([render.ffmpeg_binary(), "-y", "-hide_banner", "-loglevel", "error",
                                "-ss", str(ENCODER_PROBE_SECONDS / 2), "-i", str(target), "-frames:v", "1",
                                "-q:v", "2", str(self.probe_dir / f"{encoder}.jpg")], capture_output=True, check=False)
            self.encoder_state["fertig"] = datetime.now().astimezone().isoformat(timespec="seconds")
            log.info("Encoder-Probe: %s", "; ".join(
                f"{e['encoder']} " + (f"Fehler {e['fehler'][:80]}" if "fehler" in e else
                                      f"{e['rechenzeit_s']} s, CPU {e['cpu_s']} s, {e['mbit_s']} Mbit/s")
                for e in self.encoder_state["ergebnisse"]))
        except Exception as exc:  # noqa: BLE001
            self.encoder_state["fehler"] = str(exc)
            log.error("Encoder-Probe fehlgeschlagen: %s", exc)
        finally:
            self.encoder_state["laeuft"] = False
            self.render_lock.release()

    def daily_pictures(self, day: str) -> list[Frame]:
        """Tagesbilder aller Tagesbild-Motive an diesem Tag; das Aufraeumen behaelt sie."""
        found = (self.daily_frame(day, item) for item in self.motive.values() if item.typ == "tagesbild")
        return [frame for frame in found if frame]

    # --- Aufnahme -------------------------------------------------------

    def capture(self, series: str, quiet: bool = False) -> dict:
        with self.camera_lock:
            taken_at = datetime.now().astimezone().replace(microsecond=0)
            try:
                data = self.camera.snapshot()
            except Exception as exc:  # noqa: BLE001 - Fehler landen im Status
                self.last_error = f"{taken_at:%H:%M:%S} {exc}"
                log.error("Aufnahme fehlgeschlagen: %s", exc)
                raise
            self.last_capture = clock.monotonic()
        frame = self.store.add(data, series, taken_at)
        self.last_error = None
        self.publisher.update_latest(frame)  # latest-any.jpg immer, latest.jpg nur bei Farbe
        self.publisher.write_index()
        if (not self.publisher.is_color(frame) and self.opts.night_enabled and self.observer
                and not sun.is_daylight(self.observer, taken_at)):
            self.watch_sky(frame, taken_at)
        log.log(logging.DEBUG if quiet else logging.INFO,
                "Bild %s (%dx%d, %.1f MB, Helligkeit %.0f, Saettigung %.0f)", frame.path,
                frame.width, frame.height, frame.bytes / 1e6, frame.brightness, frame.saturation)
        return frame.__dict__

    def interval_job(self) -> None:
        now = datetime.now().astimezone()
        if not in_window(now.time(), self.opts.capture_from, self.opts.capture_until):
            return
        if self.opts.interval_daylight_only and self.observer and not sun.is_daylight(self.observer, now):
            return
        try:
            self.capture("intervall")
        except Exception:  # noqa: BLE001 - schon protokolliert, Planer laeuft weiter
            pass

    def series_job(self, series: str) -> None:
        try:
            self.capture(series, quiet=True)
        except Exception:  # noqa: BLE001
            pass

    def motif_job(self, name: str) -> None:
        item = self.motive[name]
        if clock.monotonic() - self.last_capture < item.intervall * SHARE_FACTOR:
            return  # ein anderes Fenster hat gerade aufgenommen, das Bild wird mitbenutzt
        self.series_job(name)

    def watch_sky(self, frame: Frame, taken_at: datetime) -> None:
        """Sterne im Nachtbild zaehlen: Daran haengen Aufnahmeabstand, Sensor und Sternspuren."""
        try:
            count, brightness, structure = stars.measure(self.store.file(frame))
        except Exception as exc:  # noqa: BLE001 - die Aufnahme selbst ist gelungen
            log.warning("Sterne in %s nicht zaehlbar: %s", frame.path, exc)
            return
        # Wolken im Mondlicht und Daemmerung zaehlen sonst als hunderte Sterne.
        clear = stars.is_clear(count, brightness, structure, self.opts.night_min_stars)
        if clear != self.sky["klar"] or self.sky["sterne"] is None:
            log.info("Himmel %s: %d Sterne, Helligkeit %.0f, Struktur %.1f, Nachtaufnahme alle %d s",
                     "klar" if clear else "nicht klar", count, brightness, structure,
                     self.opts.night_clear_interval_seconds if clear else self.opts.night_interval_seconds)
        self.sky = {"sterne": count, "klar": clear, "zeit": taken_at}
        if clear:
            night = (taken_at - timedelta(hours=12)).date().isoformat()
            self.clear_frames[night] = self.clear_frames.get(night, 0) + 1
        if self.opts.in_home_assistant:
            try:
                ha.set_state(SKY_SENSOR, count, {
                    "friendly_name": "liview Sterne", "icon": "mdi:weather-night", "unit_of_measurement": "Sterne",
                    "state_class": "measurement", "klar": clear, "bild": frame.path,
                    "himmel_helligkeit": round(brightness), "himmel_struktur": round(structure, 1),
                    "zeit": taken_at.isoformat(timespec="seconds")})
            except Exception as exc:  # noqa: BLE001
                log.debug("Sensor %s nicht gesetzt: %s", SKY_SENSOR, exc)

    def night_job(self) -> None:
        """Nachtaufnahme: selten bei bewoelktem Himmel, dicht bei klarem; teilt sich Bilder mit dem Mond."""
        now = datetime.now().astimezone()
        if not self.observer or sun.is_daylight(self.observer, now):
            return
        wanted = self.opts.night_clear_interval_seconds if self.sky["klar"] else self.opts.night_interval_seconds
        if clock.monotonic() - self.last_capture < wanted * SHARE_FACTOR:
            return
        self.series_job(NIGHT_SERIES)

    def trails_job(self, day: str) -> None:
        """Am Morgen: Sternspuren der Nacht, aber nur wenn sie lange genug klar war."""
        clear = self.clear_frames.pop(day, 0)
        if clear < NIGHT_MIN_CLEAR:
            log.info("Nacht vom %s: %d klare Bilder, keine Sternspuren", day, clear)
            return
        _quiet(self.render_series, day, TRAILS_SERIES, True)

    def moon_job(self, series: str) -> None:
        # Ueberschneidet sich das Mondfenster mit einem Sonnenfenster, reichen dessen Bilder.
        if clock.monotonic() - self.last_capture < self.opts.moon_interval_seconds * SHARE_FACTOR:
            return
        self.series_job(series)

    # --- Planung --------------------------------------------------------

    def schedule(self, *args, **kwargs) -> None:
        """Aufnahme- und Render-Auftraege; in der Vorschau wird nur geplant, nicht ausgefuehrt."""
        if not self.preview:
            self.scheduler.add_job(*args, **kwargs)

    def locate(self) -> None:
        if self.observer:
            return
        try:
            self.observer = sun.observer(self.opts.in_home_assistant)
        except Exception as exc:  # noqa: BLE001
            log.warning("Standort aus Home Assistant nicht lesbar: %s", exc)
        if self.observer:
            log.info("Standort %.4f, %.4f", self.observer.latitude, self.observer.longitude)
        else:
            log.warning("Kein Standort: Sonnenfenster und Tageslichtpruefung sind aus")

    def plan_day(self, day: date | None = None) -> None:
        """Aufnahme- und Render-Auftraege fuer Sonnenfenster und Motive eines Tages anlegen."""
        self.locate()
        day = day or date.today()
        now = datetime.now().astimezone()
        self.windows = []
        if self.observer:
            self.windows = sun.windows(self.observer, day, self.opts.sun_minutes_before,
                                       self.opts.sun_minutes_after, self.opts.sunrise_enabled,
                                       self.opts.sunset_enabled)
        for window in self.windows:
            label = f"{window.series} {window.start:%H:%M}-{window.end:%H:%M} (Ereignis {window.event:%H:%M})"
            if window.end <= now:
                log.info("Fenster %s ist heute schon vorbei", label)
                continue
            self.schedule(
                self.series_job, "interval", seconds=self.opts.sun_interval_seconds,
                start_date=max(window.start, now), end_date=window.end, args=[window.series],
                id=f"capture-{window.series}", replace_existing=True, max_instances=1, coalesce=True)
            self.plan_render(window.end, window.event.strftime("%Y-%m-%d"), window.series)
            log.info("Fenster %s geplant, alle %d s", label, self.opts.sun_interval_seconds)
        self.plan_moon(day, now)
        self.plan_night(day, now)
        self.plan_motifs(day, now)

    def plan_night(self, day: date, now: datetime) -> None:
        """Sternspuren der vergangenen Nacht nach der Morgendaemmerung rechnen."""
        if not self.observer or not self.opts.night_enabled:
            return
        self.night_window = sun.night(self.observer, day)
        window = sun.night(self.observer, day - timedelta(days=1))
        if window and window.end > now:
            night = window.start.date().isoformat()
            self.schedule(_quiet, "date", run_date=window.end + RENDER_DELAY, args=[self.trails_job, night],
                          id=f"render-{TRAILS_SERIES}", replace_existing=True, misfire_grace_time=3600)
            log.info("Sternspuren der Nacht vom %s um %s geplant", night, (window.end + RENDER_DELAY).strftime("%H:%M"))

    def plan_render(self, after: datetime, day: str, series: str, job: str | None = None) -> None:
        self.schedule(
            _quiet, "date", run_date=after + RENDER_DELAY, args=[self.render_series, day, series, True],
            id=f"render-{job or series}", replace_existing=True, misfire_grace_time=3600)

    def moon_windows(self, day: date, min_illumination: float | None = None) -> list[sun.Window]:
        """Mondfenster dieses Tages und eines des Folgetags, das schon heute beginnt (kurz vor Mitternacht)."""
        opts = self.opts
        if min_illumination is None:
            min_illumination = opts.moon_min_illumination / 100
        found = []
        for entry in (day, day + timedelta(days=1)):
            for window in sun.moon_windows(self.observer, entry, opts.moon_minutes_before,
                                           opts.moon_minutes_after, min_illumination):
                if entry == day or window.start.date() <= day:
                    found.append(window)
        return found

    def moon_fraction(self, window: sun.Window, quiet: bool = False) -> float:
        """Lage des Mondes im Panorama in der Mitte der Zeit, in der er ueber dem Horizont steht."""
        middle = sun.moon_visible_middle(window)
        direction = sun.moon_azimuth(self.observer, middle)
        fraction = sun.panorama_fraction(direction, self.opts.camera_azimuth, self.opts.camera_fov)
        where = ("links neben dem Bild" if fraction < 0 else "rechts neben dem Bild" if fraction > 1
                 else f"{fraction:.0%} von links")
        log.log(logging.DEBUG if quiet else logging.INFO, "Mondrichtung %s um %s: Azimut %.0f Grad, im Panorama %s",
                window.series, middle.strftime("%H:%M"), direction, where)
        return fraction

    def plan_moon(self, day: date, now: datetime) -> None:
        """Aufnahmen um Mondauf- und -untergang, nur wenn der Mond fast voll ist und im Bild steht."""
        self.next_moon = None
        if not self.observer or not self.opts.moon_enabled:
            return
        windows = self.moon_windows(day)
        for window in windows:
            label = (f"{window.series} {window.start:%d.%m. %H:%M}-{window.end:%H:%M} (Ereignis {window.event:%H:%M}, "
                     f"Mond {sun.moon_illumination(window.event.date()):.0%} beleuchtet)")
            if window.end <= now:
                log.info("Fenster %s ist schon vorbei", label)
                continue
            fraction = self.moon_fraction(window)
            if not -MOON_EDGE <= fraction <= 1 + MOON_EDGE:
                log.info("Fenster %s nicht geplant: der Mond steht neben dem Bild", label)
                continue
            key = f"{window.series}-{window.event:%Y-%m-%d}"
            self.schedule(
                self.moon_job, "interval", seconds=self.opts.moon_interval_seconds,
                start_date=max(window.start, now), end_date=window.end, args=[window.series],
                id=f"capture-{key}", replace_existing=True, max_instances=1, coalesce=True)
            self.plan_render(window.end, window.event.strftime("%Y-%m-%d"), window.series, key)
            log.info("Fenster %s geplant, alle %d s", label, self.opts.moon_interval_seconds)
        self.windows += windows
        if not windows:
            for ahead in range(1, MOON_LOOKAHEAD_DAYS):
                if self.moon_windows(day + timedelta(days=ahead)):
                    self.next_moon = day + timedelta(days=ahead)
                    break

    def motif_times(self, item: motive.Motiv, day: date) -> tuple[datetime | None, datetime | None]:
        start = motive.resolve(item.von, day, self.observer)
        end = motive.resolve(item.bis, day, self.observer) if item.bis else None
        return start, end

    def plan_motifs(self, day: date, now: datetime) -> None:
        self.motif_plan = []
        for item in self.motive.values():
            start, end = self.motif_times(item, day)
            self.motif_plan.append({"name": item.name, "typ": item.typ, "box": list(item.box),
                                    "start": start and start.isoformat(timespec="minutes"),
                                    "end": end and end.isoformat(timespec="minutes")})
            if start is None or (item.bis and end is None):
                log.warning("Motiv %s: Zeit unbekannt (kein Standort?), heute nicht geplant", item.name)
                continue
            label = f"Motiv {item.name} ({item.typ}) {start:%H:%M}" + (f"-{end:%H:%M}" if end else "")
            if item.typ == "tagesbild":
                end = start
            elif end <= start:
                log.warning("%s: bis liegt nicht nach von, nicht geplant", label)
                continue
            if end <= now:
                log.info("%s ist heute schon vorbei", label)
                continue
            if item.typ == "zeitraffer":
                self.schedule(
                    self.motif_job, "interval", seconds=item.intervall, start_date=max(start, now), end_date=end,
                    args=[item.name], id=f"capture-{item.name}", replace_existing=True, max_instances=1,
                    coalesce=True)
            elif item.typ == "tagesbild":
                self.schedule(
                    self.series_job, "date", run_date=start, args=[item.name], id=f"capture-{item.name}",
                    replace_existing=True, misfire_grace_time=600)
            self.plan_render(end, day.isoformat(), item.name)
            log.info("%s geplant", label)

    # --- Videos ---------------------------------------------------------

    def position_for(self, series: str) -> str:
        if series == "sonnenaufgang":
            return self.opts.sunrise_position
        if series == "sonnenuntergang":
            return self.opts.sunset_position
        return "auto"

    def sun_fraction(self, day: str, series: str, quiet: bool = False) -> float | None:
        """Lage der Sonne beim Auf- bzw. Untergang im Panorama (0 = links, 1 = rechts)."""
        self.locate()
        if not self.observer:
            return None
        for window in sun.windows(self.observer, date.fromisoformat(day), 0, 0):
            if window.series == series:
                direction = sun.sun_azimuth(self.observer, window.event)
                fraction = sun.panorama_fraction(direction, self.opts.camera_azimuth, self.opts.camera_fov)
                where = ("linker Rand" if fraction < 0 else "rechter Rand" if fraction > 1
                         else f"{fraction:.0%} von links")
                log.log(logging.DEBUG if quiet else logging.INFO,
                        "Sonnenrichtung %s %s: Azimut %.0f Grad, im Panorama %s", series,
                        window.event.strftime("%H:%M"), direction, where)
                return fraction
        return None

    def render_series(self, day: str, series: str, wait: bool = False, item: motive.Motiv | None = None) -> dict:
        """Video einer Serie oder eines Motivs; wait=True wartet auf einen laufenden Auftrag.

        item gibt ein Motiv direkt vor, das nicht in der Konfiguration steht (Zeitraum aus der Galerie).
        """
        acquired = (self.render_lock.acquire(timeout=RENDER_WAIT_SECONDS) if wait
                    else self.render_lock.acquire(blocking=False))
        if not acquired:
            raise RuntimeError("es laeuft bereits ein Render-Auftrag")
        try:
            self.render_state.update(running=f"{day} {series}", error=None)
            target = self.store.video_path(day, series)
            started = clock.monotonic()
            item = item or self.motive.get(series)
            if item:
                result = self.render_motif(day, item, target)
            elif series in sun.MOON_SERIES:
                result = self.render_moon(day, series, target)
            elif series == TRAILS_SERIES:
                result = self.render_trails(day, target)
            else:
                result = self.render_sun(day, series, target)
            result["name"] = target.name
            result["render_seconds"] = round(clock.monotonic() - started)
            result["mbit_s"] = round(result["bytes"] * 8 / max(result["seconds"], 0.1) / 1e6, 1)
            self.publisher.write_video_meta(target, day, series, result)
            self.publisher.write_index()
            log.info("Video %(name)s fertig: %(frames)d Bilder, %(seconds)s s, Ausschnitt %(crop)s, "
                     "%(bytes)d Bytes (%(mbit_s)s Mbit/s), %(render_seconds)s s Rechenzeit", result)
            self.render_state["last"] = result
            return result
        except Exception as exc:
            self.render_state["error"] = f"{day} {series}: {exc}"
            log.error("Rendern %s %s fehlgeschlagen: %s", day, series, exc)
            raise
        finally:
            self.render_state["running"] = None
            self.render_lock.release()

    def render_sun(self, day: str, series: str, target: Path) -> dict:
        frames = [frame for frame in self.store.series_frames(day, series)
                  if frame.saturation >= MIN_SATURATION]
        log.info("Rendere %s aus %d Bildern", target.name, len(frames))
        position = self.position_for(series)
        fraction = None
        if position == "sonne":
            fraction = self.sun_fraction(day, series)
            if fraction is None:
                log.warning("Sonnenrichtung fuer %s %s unbekannt, nehme die Automatik", day, series)
            position = "auto"
        return render.timelapse([self.store.file(frame) for frame in frames], target,
                                self.opts.video_fps, position, self.store.work_dir, fraction)

    def render_moon(self, day: str, series: str, target: Path) -> dict:
        """Mondzeitraffer aus allen Bildern im Fenster, gleich welcher Serie, auch den grauen Nachtbildern.

        Das Fenster kann ueber Mitternacht reichen; die Bilder liegen dann unter zwei Tagen.
        """
        self.locate()
        if not self.observer:
            raise ValueError("kein Standort, Mondzeiten unbekannt")
        window = next((entry for entry in self.moon_windows(date.fromisoformat(day), 0.0)
                       if entry.series == series and entry.event.date().isoformat() == day), None)
        if window is None:
            raise ValueError(f"am {day} kein {series}")
        frames = []
        for entry in sorted({window.start.date(), window.end.date()}):
            frames += [frame for frame in self.store.day_frames(entry.isoformat())
                       if window.start <= taken(frame) <= window.end]
        frames = thin(frames, self.opts.moon_interval_seconds * SHARE_FACTOR)
        log.info("Rendere %s aus %d Bildern (%s-%s)%s", target.name, len(frames), f"{window.start:%H:%M}",
                 f"{window.end:%H:%M}", ", schwarzweiss" if self.opts.moon_grayscale else "")
        return render.timelapse([self.store.file(frame) for frame in frames], target, self.opts.video_fps,
                                "auto", self.store.work_dir, self.moon_fraction(window),
                                grayscale=self.opts.moon_grayscale)

    def trails_path(self, day: str) -> Path:
        return self.opts.storage_path / TRAILS_SERIES / f"{day}.jpg"

    def render_trails(self, day: str, target: Path) -> dict:
        """Sternspuren der Nacht vom Abend des Tages bis zum Morgen danach, aus allen Bildern dazwischen.

        Spuren entstehen nur aus dicht aufeinanderfolgenden Bildern; Video und Bild umfassen
        deshalb die Zeit vom ersten bis zum letzten dichten Bild.
        """
        self.locate()
        window = sun.night(self.observer, date.fromisoformat(day)) if self.observer else None
        if window is None:
            raise ValueError("Nachtzeiten unbekannt (kein Standort?)")
        frames = []
        for entry in sorted({window.start.date(), window.end.date()}):
            frames += [frame for frame in self.store.day_frames(entry.isoformat())
                       if window.start <= taken(frame) <= window.end]
        step = self.opts.night_clear_interval_seconds
        frames = thin(frames, step * SHARE_FACTOR)
        linked = [index > 0 and (taken(frame) - taken(frames[index - 1])).total_seconds() <= step * NIGHT_LINK_FACTOR
                  for index, frame in enumerate(frames)]
        if sum(linked) < NIGHT_MIN_CLEAR:
            raise ValueError(f"nur {sum(linked)} dichte Nachtbilder, mindestens {NIGHT_MIN_CLEAR} noetig")
        first, last = linked.index(True) - 1, len(linked) - 1 - linked[::-1].index(True)
        frames, linked = frames[first:last + 1], linked[first:last + 1]
        if len(frames) < render.MIN_FRAMES:
            raise ValueError(f"nur {len(frames)} Bilder, mindestens {render.MIN_FRAMES} noetig")
        north = sun.panorama_fraction(0, self.opts.camera_azimuth, self.opts.camera_fov)
        log.info("Rendere Sternspuren %s aus %d Bildern (%s bis %s)", day, len(frames), taken(frames[0]).strftime("%H:%M"),
                 taken(frames[-1]).strftime("%H:%M"))
        result = stars.trails([self.store.file(frame) for frame in frames], self.trails_path(day), target,
                              self.opts.video_fps, north, self.store.work_dir, linked)
        log.info("Sternspuren %s: in %d von %d Bildern bestaetigte Sterne, Bild %s", day, result["bestaetigt"],
                 len(frames), self.trails_path(day))
        return result

    def render_motif(self, day: str, item: motive.Motiv, target: Path) -> dict:
        fps, work = self.opts.video_fps, self.store.work_dir
        if item.typ == "zeitraffer":
            frames = self.window_frames(day, item, item.intervall * SHARE_FACTOR)
            log.info("Rendere %s aus %d Bildern, Ausschnitt %s", target.name, len(frames), list(item.box))
            return render.timelapse([self.store.file(frame) for frame in frames], target, fps, "50", work,
                                    box=item.box, min_seconds=item.zeitlupe)
        if item.typ == "tagesbild":
            frames = self.daily_frames(day, item)
            log.info("Rendere %s aus %d Tagesbildern%s", target.name, len(frames),
                     f" ({frames[0].day} bis {frames[-1].day})" if frames else "")
            return render.daily([self.store.file(frame) for frame in frames], target, fps, item.box,
                                item.dauer, work)
        candidates = self.window_frames(day, item, PAN_CANDIDATE_SPACING)
        if not candidates:
            raise ValueError("kein Farbbild im Zeitfenster")
        rating, best = max(((self.store.rate(frame), frame) for frame in candidates), key=lambda pair: pair[0])
        log.info("Schwenk %s ueber das Bild von %s (%s), Bewertung %.1f, bestes von %d", target.name,
                 best.taken_at[11:19], best.series, rating, len(candidates))
        result = render.pan(self.store.file(best), target, fps, item.box, item.target_box, item.dauer, work)
        result["quelle"] = best.path
        return result

    def window_frames(self, day: str, item: motive.Motiv, spacing: float) -> list[Frame]:
        """Farbbilder aller Serien zwischen von und bis, ausgeduennt auf spacing Sekunden.

        spacing 0 waehlt den Abstand selbst, so dass das Tempo gleichmaessig bleibt.
        """
        start, end = self.motif_times(item, date.fromisoformat(day))
        if start is None or end is None:
            raise ValueError(f"Zeitfenster von {item.name} unbekannt (kein Standort?)")
        frames = [frame for frame in self.store.day_frames(day)
                  if frame.saturation >= MIN_SATURATION and start <= taken(frame) <= end]
        if spacing <= 0:
            spacing = regular_spacing(frames)
            log.info("%s: %d Bilder im Zeitraum, Abstand %.0f s", item.name, len(frames), spacing / SHARE_FACTOR)
        return thin(frames, spacing)

    def daily_frames(self, day: str, item: motive.Motiv) -> list[Frame]:
        """Je Tag das Farbbild, das dem Zeitpunkt von am naechsten liegt, fuer die letzten tage Tage."""
        days = sorted(entry for entry, _ in self.store.days() if entry <= day)[-item.tage:]
        return [frame for frame in (self.daily_frame(entry, item) for entry in days) if frame]

    def daily_frame(self, day: str, item: motive.Motiv) -> Frame | None:
        """Das Tagesbild eines Tages; das Aufraeumen behaelt genau dieses Bild."""
        when = motive.resolve(item.von, date.fromisoformat(day), self.observer)
        frames = [frame for frame in self.store.day_frames(day) if frame.saturation >= MIN_SATURATION]
        if when is None or not frames:
            return None
        best = min(frames, key=lambda frame: abs(taken(frame) - when))
        if abs(taken(best) - when) <= DAILY_TOLERANCE:
            return best
        log.info("Tagesbild %s: am %s kein Farbbild um %s", item.name, day, when.strftime("%H:%M"))
        return None

    # --- Rendergruppen fuer die Galerie -----------------------------------

    def latest_videos(self) -> dict[str, str]:
        """Neuestes Video je Serie; die Namen beginnen mit dem Tag, also genuegt die Sortierung."""
        result = {}
        for video in self.store.videos():
            series = video["name"][:-4].partition("_")[2]
            result.setdefault(series, video["name"])
        return result

    def groups(self) -> list[dict]:
        """Sonnenserien und Motive mit Einstellungen, Vorschau und letztem Video."""
        videos = self.latest_videos()
        frame = self.store.latest_color(MIN_SATURATION)
        result = []
        for window in self.windows:
            if window.series in sun.MOON_SERIES:
                continue
            position = self.position_for(window.series)
            settings = [
                ["Fenster heute", f"{window.start:%H:%M}–{window.end:%H:%M}"],
                ["Ereignis", f"{window.event:%H:%M}"],
                ["Intervall", f"{self.opts.sun_interval_seconds} s"],
                ["Ausschnitt", {"sonne": "nach Sonnenrichtung", "auto": "hellste Himmelsstelle"}.get(
                    position, f"{position} % von links")],
            ]
            result.append({"name": window.series, "typ": "sonne", "einstellungen": settings,
                           "zeit": f"{window.start:%H:%M}–{window.end:%H:%M}"})
        result += self.moon_groups()
        result += self.night_groups()
        for item in self.motive.values():
            start, end = self.motif_times(item, date.today())

            def when(expression: str | None, moment: datetime | None) -> str:
                if expression is None:
                    return "-"
                return expression if moment is None or ":" in expression else f"{expression} ({moment:%H:%M})"

            box = f"x {item.x}, y {item.y}, {item.box[2]}×{item.box[3]}"
            settings = [["von" if item.typ != "tagesbild" else "Zeitpunkt", when(item.von, start)]]
            if item.typ != "tagesbild":
                settings.append(["bis", when(item.bis, end)])
            if item.typ == "zeitraffer":
                settings += [["Intervall", f"{item.intervall} s"], ["Ausschnitt", box]]
                if item.zeitlupe:
                    settings.append(["Zeitlupe", f"mindestens {item.zeitlupe} s"])
            elif item.typ == "tagesbild":
                settings += [["Tage", str(item.tage)], ["Länge", f"etwa {item.dauer} s"], ["Ausschnitt", box]]
            else:
                tx, ty, tw, th = item.target_box
                settings += [["Länge", f"{item.dauer} s"], ["Start", box], ["Ziel", f"x {tx}, y {ty}, {tw}×{th}"]]
            time_text = "?" if start is None else f"{start:%H:%M}" + (
                f"–{end:%H:%M}" if end and item.typ != "tagesbild" else "")
            result.append({"name": item.name, "typ": item.typ, "einstellungen": settings, "zeit": time_text})
        for group in result:
            group["video"] = videos.get(group["name"])
            group["vorschau"] = f"preview/{group['name']}?f={frame.id}" if frame else None
            if group["name"] == TRAILS_SERIES:
                image = self.latest_trails()
                group["vorschau"] = f"preview/{TRAILS_SERIES}?f={image.stem}" if image else None
        return result

    def night_groups(self) -> list[dict]:
        """Karte fuer Sternwache und Sternspuren."""
        if not self.opts.night_enabled:
            return []
        sky, opts = self.sky, self.opts
        seen = ("noch nicht gemessen" if sky["sterne"] is None else
                f"{sky['sterne']} Sterne um {sky['zeit']:%H:%M}, {'klar' if sky['klar'] else 'nicht klar'}")
        settings = [["Himmel", seen],
                    ["Aufnahme", f"alle {opts.night_interval_seconds} s, klar alle {opts.night_clear_interval_seconds} s"],
                    ["klar ab", f"{opts.night_min_stars} Sternen"],
                    ["Sternspuren", "morgens aus der Nacht davor, wenn sie klar war"]]
        time_text = "?"
        if self.night_window:
            time_text = f"{self.night_window.start:%H:%M}–{self.night_window.end:%H:%M}"
            settings.insert(0, ["Nacht", time_text])
        return [{"name": TRAILS_SERIES, "typ": "nacht", "einstellungen": settings, "zeit": time_text}]

    def latest_trails(self) -> Path | None:
        """Neuestes Sternspuren-Bild, in der Vorschau auch von der Quelle."""
        folders = [self.opts.storage_path / TRAILS_SERIES]
        if self.store.source:
            folders.append(self.store.source / TRAILS_SERIES)
        images = [path for folder in folders if folder.is_dir() for path in folder.glob("????-??-??.jpg")]
        return max(images, key=lambda path: path.name) if images else None

    def moon_groups(self) -> list[dict]:
        """Karten fuer Mondauf- und -untergang; ohne Fenster heute mit dem naechsten Termin."""
        if not self.opts.moon_enabled:
            return []
        result = []
        for series in sun.MOON_SERIES:
            window = next((entry for entry in self.windows if entry.series == series), None)
            settings = [["Bedingung", f"Mond mindestens {self.opts.moon_min_illumination} % beleuchtet"],
                        ["Intervall", f"{self.opts.moon_interval_seconds} s"],
                        ["Ausschnitt", "nach Mondrichtung"],
                        ["Farbe", "schwarzweiß" if self.opts.moon_grayscale else "wie aufgenommen"]]
            if window:
                settings = [["Fenster", f"{window.start:%d.%m. %H:%M}–{window.end:%H:%M}"],
                            ["Ereignis", f"{window.event:%H:%M}"],
                            ["Mond", f"{sun.moon_illumination(window.event.date()) * 100:.0f} % beleuchtet"]] + settings
                time_text = f"{window.start:%H:%M}–{window.end:%H:%M}"
            else:
                time_text = f"ab {self.next_moon:%d.%m.}" if self.next_moon else "nicht um Vollmond"
            result.append({"name": series, "typ": "mond", "einstellungen": settings, "zeit": time_text})
        return result

    def preview_box(self, name: str, width: int, height: int) -> tuple[int, int, int, int] | None:
        """Ausschnitt fuer das Vorschaubild; None heisst ganzes Panorama."""
        item = self.motive.get(name)
        if item:
            return None if item.typ == "schwenk" else render.fit_box(item.box, width, height)
        if name in sun.MOON_SERIES:
            window = next((entry for entry in self.windows if entry.series == name), None)
            fraction = self.moon_fraction(window, quiet=True) if window and self.observer else 0.5
            return render.crop_box(width, height, width * min(1.0, max(0.0, fraction)))
        position = self.position_for(name)
        fraction = self.sun_fraction(date.today().isoformat(), name, quiet=True) if position == "sonne" else None
        crop_w = min(width, round(height * 16 / 9))
        if fraction is not None:
            center = width * min(1.0, max(0.0, fraction))
        else:
            percent = 50.0 if position in ("sonne", "auto") else float(position)
            center = crop_w / 2 + (width - crop_w) * percent / 100
        return render.crop_box(width, height, center)

    def preview_image(self, name: str) -> Path | None:
        """Ausschnitt einer Rendergruppe aus dem letzten Farbbild, 640 Pixel breit, zwischengespeichert."""
        if name == TRAILS_SERIES:
            return self.trails_preview()
        if name not in self.motive and name not in ("sonnenaufgang", "sonnenuntergang", *sun.MOON_SERIES):
            return None
        frame = self.store.latest_color(MIN_SATURATION)
        if not frame:
            return None
        target = self.store.thumbs_dir / "preview" / f"{name}-{frame.id}.jpg"
        if target.exists():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        for old in target.parent.glob(f"{name}-*.jpg"):
            old.unlink(missing_ok=True)
        box = self.preview_box(name, frame.width, frame.height)
        with Image.open(self.store.file(frame)) as image:
            image.draft("RGB", (image.width // 2, image.height // 2))
            image = image.convert("RGB")
            scale = image.width / frame.width
            if box:
                x, y, w, h = box
                image = image.crop((round(x * scale), round(y * scale), round((x + w) * scale),
                                    round((y + h) * scale)))
            image.thumbnail((640, 360))
            part = target.with_suffix(".part")
            image.save(part, "JPEG", quality=82)
        part.replace(target)
        return target

    def video_poster(self, name: str) -> Path | None:
        """Standbild aus der Mitte eines Videos, 640 Pixel breit, zwischengespeichert je Fassung des Videos."""
        video = self.store.video_file(name)
        if not video:
            return None
        stat = video.stat()
        target = self.store.thumbs_dir / "poster" / f"{video.stem}-{int(stat.st_mtime)}.jpg"
        if target.exists():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        for old in target.parent.glob(f"{video.stem}-*.jpg"):
            old.unlink(missing_ok=True)
        seconds = next((entry["dauer_s"] for entry in self.store.videos() if entry["name"] == name), None) or 2
        part = target.with_name(target.stem + ".part.jpg")
        command = [render.ffmpeg_binary(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{seconds / 2:.2f}",
                   "-i", str(video), "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4", str(part)]
        result = subprocess.run(command, capture_output=True, check=False)
        if result.returncode != 0 or not part.exists():
            part.unlink(missing_ok=True)
            log.warning("Standbild fuer %s nicht moeglich: %s", name, result.stderr.decode(errors="replace")[-200:])
            return None
        part.replace(target)
        return target

    def trails_preview(self) -> Path | None:
        """Ausschnitt nach Norden aus dem neuesten Sternspuren-Bild, wie im Video."""
        source = self.latest_trails()
        if not source:
            return None
        target = self.store.thumbs_dir / "preview" / f"{TRAILS_SERIES}-{source.stem}.jpg"
        if target.exists():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        for old in target.parent.glob(f"{TRAILS_SERIES}-*.jpg"):
            old.unlink(missing_ok=True)
        with Image.open(source) as image:
            north = sun.panorama_fraction(0, self.opts.camera_azimuth, self.opts.camera_fov)
            x, y, w, h = render.crop_box(image.width, image.height, image.width * min(1.0, max(0.0, north)))
            image = image.convert("RGB").crop((x, y, x + w, y + h))
            image.thumbnail((640, 360))
            part = target.with_suffix(".part")
            image.save(part, "JPEG", quality=82)
        part.replace(target)
        return target

    # --- Start ----------------------------------------------------------

    def start(self) -> None:
        opts = self.opts
        # Standort vor dem ersten Lauf der Intervallaufnahme, sonst nimmt sie auch nachts ein Bild.
        self.locate()
        if self.preview:
            # Neue Bilder von HAOS jede Minute nachziehen; aufgenommen wird nichts.
            self.scheduler.add_job(self.store.sync, "interval", seconds=PREVIEW_SYNC_SECONDS, id="sync",
                                   max_instances=1, coalesce=True)
            log.info("Vorschau: liest %s, schreibt nach %s, keine Aufnahmen", self.store.source,
                     opts.storage_path)
        elif opts.capture_interval_seconds > 0:
            self.scheduler.add_job(self.interval_job, "interval", seconds=opts.capture_interval_seconds,
                                   next_run_time=datetime.now().astimezone(), max_instances=1, coalesce=True,
                                   id="intervall")
            log.info("Intervallaufnahme alle %d s zwischen %s und %s%s", opts.capture_interval_seconds,
                     opts.capture_from, opts.capture_until,
                     ", nur bei Tageslicht" if opts.interval_daylight_only else "")
        if opts.night_enabled and not self.preview:
            self.scheduler.add_job(self.night_job, "interval", seconds=opts.night_clear_interval_seconds, id="nacht",
                                   max_instances=1, coalesce=True)
            log.info("Nachtaufnahme alle %d s, bei klarem Himmel (ab %d Sternen) alle %d s",
                     opts.night_interval_seconds, opts.night_min_stars, opts.night_clear_interval_seconds)
        self.scheduler.add_job(self.plan_day, "cron", hour=0, minute=5, id="plan")
        # Aufraeumen: Auswahl fuer gestern am Mittag, Lauf nachts; beim Start fehlende Tage nachholen.
        self.scheduler.add_job(self.cleanup.run_pending, "cron", hour=12, minute=5, id="auswahl",
                               max_instances=1, coalesce=True)
        if opts.aufraeumen != "aus":
            self.scheduler.add_job(self.cleanup.run_cleanup, "cron", hour=3, minute=30, id="aufraeumen",
                                   max_instances=1, coalesce=True)
        threading.Thread(target=self.cleanup.run_pending, daemon=True, name="auswahl").start()
        log.info("Aufraeumen: %s, Rohbilder bleiben mindestens %d Tage%s", opts.aufraeumen, opts.aufraeumen_tage,
                 " (Vorschau: hoechstens Probelauf)" if self.preview else "")
        self.choose_encoder()
        self.publisher.refresh()
        log.info("Schnittstelle: %s und %s, Videoformat %s", self.publisher.index_path,
                 self.publisher.latest_path, self.publisher.current_format)
        self.scheduler.start()
        self.plan_day()

    def export_options(self, options_path: Path) -> None:
        """Optionen ohne Kamera-Passwort nach <storage_path>/optionen.json.

        Der Vorschau-Modus am PC liest sie ueber die Samba-Freigabe und arbeitet so
        mit denselben Motiven, demselben Standort und derselben Zeitzone.
        """
        try:
            raw = json.loads(options_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("Optionen fuer die Vorschau nicht exportiert: %s", exc)
            return
        raw["camera_password"] = ""
        if self.observer:
            raw["_standort"] = [self.observer.latitude, self.observer.longitude]
        raw["_zeitzone"] = os.environ.get("TZ")
        target = self.opts.storage_path / PREVIEW_OPTIONS
        part = target.with_name(target.name + ".part")
        part.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        part.replace(target)


class RenderRequest(BaseModel):
    day: str
    series: str


class RangeRequest(BaseModel):
    """Zeitraffer eines frei gewaehlten Zeitraums aus der Galerie."""
    day: str
    von: str
    bis: str
    x: int
    y: int
    breite: int
    zeitlupe: int = 10
    name: str = ""


class RatingRequest(BaseModel):
    """Herz und Sterne sind unabhaengig voneinander; beides leer loescht die Bewertung."""
    sterne: int = Field(0, ge=0, le=5)
    favorit: bool = False


def create_app(liview: Liview) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def only_ingress(request: Request, call_next):
        if liview.opts.in_home_assistant and request.client and request.client.host != INGRESS_PROXY:
            return JSONResponse({"detail": "nur ueber Home Assistant"}, status_code=403)
        return await call_next(request)

    @app.get("/")
    def index():
        # Ohne no-cache zeigte HA nach einem Update noch tagelang die alte Seite.
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/status")
    def status():
        latest = liview.store.latest()
        return {
            "version": VERSION,
            "latest": latest.__dict__ if latest else None,
            "last_error": liview.last_error,
            "interval_seconds": liview.opts.capture_interval_seconds,
            "windows": [{"series": w.series, "event": w.event.isoformat(timespec="minutes"),
                         "start": w.start.isoformat(timespec="minutes"), "end": w.end.isoformat(timespec="minutes")}
                        for w in liview.windows],
            "motive": liview.motif_plan,
            "render": liview.render_state,
            "storage": storage_report(liview.opts.storage_path),
            "aufraeumen": liview.cleanup.state,
            "encoder": {"gewuenscht": liview.opts.encoder, "aktiv": render.active_encoder(),
                        "vaapi_mbit": render.VAAPI_BITRATE,
                        "grafikeinheit": liview.vaapi_error or "verfuegbar"},
            "encoder_probe": liview.encoder_state,
            "vorschau": None if not liview.preview else {
                "quelle": str(liview.store.source),
                "stand": liview.store.synced_at and liview.store.synced_at.isoformat(timespec="seconds")},
        }

    @app.get("/api/groups")
    def groups():
        return liview.groups()

    @app.get("/preview/{name}")
    def preview(name: str):
        path = liview.preview_image(name)
        if not path:
            raise HTTPException(status_code=404)
        # Die Adresse enthaelt die Bildnummer, ein neues Bild hat also eine neue Adresse.
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})

    @app.get("/api/days")
    def days():
        return [{"day": day, "count": count} for day, count in liview.store.days()]

    def rated_frames(favorit: bool, sterne: int) -> list[int] | None:
        """Filter der Galerie: None = alle Bilder, sonst nur diese Bildnummern."""
        if not favorit and sterne <= 0:
            return None
        return [int(key) for key in liview.store.rated("bild", favorit, max(0, sterne))]

    @app.get("/api/days/{day}")
    def frames_of_day(day: str, series: str | None = None, limit: int = 500, offset: int = 0,
                      favorit: bool = False, sterne: int = 0):
        limit = max(1, min(limit, 500))
        frames = liview.store.frames_of_day(day, series, limit, max(0, offset), rated_frames(favorit, sterne))
        ratings = liview.store.ratings("bild", [frame.id for frame in frames])
        return [{**frame.__dict__, **ratings.get(str(frame.id), NO_RATING)} for frame in frames]

    @app.get("/api/days/{day}/count")
    def count_of_day(day: str, series: str | None = None, favorit: bool = False, sterne: int = 0):
        return {"count": liview.store.count_of_day(day, series, rated_frames(favorit, sterne))}

    @app.get("/api/ausgewaehlt")
    def selected_days():
        """Tage mit fertiger Auswahl: Zahl der behaltenen Bilder und Messwerte."""
        return [{"tag": day, **entry} for day, entry in liview.store.selected_days().items()]

    @app.get("/api/ausgewaehlt/{day}")
    def selected_frames(day: str):
        rows = liview.store.selection(day)
        reasons: dict[int, list] = {}
        for row in rows:
            reasons.setdefault(row["frame_id"], []).append({"grund": row["grund"], "wert": row["wert"]})
        frames = [frame for frame in (liview.store.get(frame_id) for frame_id in reasons) if frame]
        ratings = liview.store.ratings("bild", [frame.id for frame in frames])
        info = liview.store.selected_days().get(day)
        return {"tag": day, "auswahl": info, "bilder": [
            {**frame.__dict__, **ratings.get(str(frame.id), NO_RATING), "gruende": reasons[frame.id]}
            for frame in sorted(frames, key=lambda f: f.id)]}

    @app.post("/api/ausgewaehlt/{day}", status_code=202)
    def reselect(day: str):
        """Auswahl eines Tages neu berechnen, z.B. nach einer Aenderung der Schwellen."""
        try:
            date.fromisoformat(day)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Tag ungueltig") from exc
        threading.Thread(target=lambda: _quiet(liview.cleanup.select_day, day), daemon=True).start()
        return {"started": day}

    @app.post("/api/encoder-probe", status_code=202)
    def start_encoder_probe():
        if liview.render_lock.locked():
            raise HTTPException(status_code=409, detail="es laeuft gerade ein Render-Auftrag")
        threading.Thread(target=liview.encoder_probe, daemon=True).start()
        return {"started": True}

    @app.get("/encoder-probe/{name}")
    def encoder_probe_file(name: str):
        if name not in {f"{e}.{ext}" for e in render.ENCODERS for ext in ("mp4", "jpg")}:
            raise HTTPException(status_code=404)
        path = liview.probe_dir / name
        if not path.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type="video/mp4" if name.endswith(".mp4") else "image/jpeg",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/api/aufraeumen")
    def cleanup_report():
        return {"stand": liview.cleanup.state, "letzter_bericht": liview.cleanup.last_report()}

    @app.post("/api/aufraeumen/probelauf", status_code=202)
    def cleanup_probe():
        """Probelauf jetzt: listet nur auf, auch wenn aufraeumen auf "an" steht."""
        def probe():
            saved = liview.cleanup.opts
            liview.cleanup.opts = dataclasses.replace(saved, aufraeumen="probe")
            try:
                liview.cleanup.run_cleanup()
            finally:
                liview.cleanup.opts = saved
        threading.Thread(target=lambda: _quiet(probe), daemon=True).start()
        return {"started": True}

    @app.put("/api/bewertung/{art}/{schluessel}")
    def set_rating(art: str, schluessel: str, request: RatingRequest):
        if art == "bild":
            if not schluessel.isdigit() or not liview.store.get(int(schluessel)):
                raise HTTPException(status_code=404, detail="Bild nicht gefunden")
        elif art == "video":
            if "/" in schluessel or "\\" in schluessel or not liview.store.video_file(schluessel):
                raise HTTPException(status_code=404, detail="Video nicht gefunden")
        else:
            raise HTTPException(status_code=404, detail="art ist video oder bild")
        result = liview.store.set_rating(art, schluessel, request.sterne, request.favorit)
        log.info("Bewertung %s %s: %d Sterne%s", art, schluessel, request.sterne,
                 ", Favorit" if request.favorit else "")
        if art == "video":  # tv_sender liest favorit/sterne aus index.json
            liview.publisher.write_index()
        return result

    @app.get("/api/days/{day}/series")
    def series_of_day(day: str):
        return [{"series": series, "count": count} for series, count in liview.store.series_of_day(day)]

    @app.post("/api/capture")
    def capture_now():
        if liview.preview:
            raise HTTPException(status_code=409, detail="Vorschau: hier wird nicht aufgenommen")
        try:
            return liview.capture("manuell")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/render", status_code=202)
    def render_now(request: RenderRequest):
        if liview.render_lock.locked():
            raise HTTPException(status_code=409, detail="es laeuft bereits ein Render-Auftrag")
        thread = threading.Thread(target=lambda: _quiet(liview.render_series, request.day, request.series),
                                  daemon=True)
        thread.start()
        return {"started": f"{request.day} {request.series}"}

    @app.post("/api/render-range", status_code=202)
    def render_range(request: RangeRequest):
        name = request.name.strip().lower() or f"zeitraum-{request.von.replace(':', '')}-{request.bis.replace(':', '')}"
        try:
            date.fromisoformat(request.day)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Tag ungueltig") from exc
        items, problems = motive.parse([{
            "name": name, "typ": "zeitraffer", "x": request.x, "y": request.y, "breite": request.breite,
            "von": request.von, "bis": request.bis, "intervall": 2, "zeitlupe": request.zeitlupe}])
        if problems:
            raise HTTPException(status_code=400, detail=problems[0].split(": ", 1)[-1])
        # intervall 0: Abstand aus den vorhandenen Bildern, damit das Tempo gleichmaessig bleibt.
        item = dataclasses.replace(items[0], intervall=0)
        if liview.render_lock.locked():
            raise HTTPException(status_code=409, detail="es laeuft bereits ein Render-Auftrag")
        thread = threading.Thread(
            target=lambda: _quiet(liview.render_series, request.day, item.name, False, item), daemon=True)
        thread.start()
        return {"started": f"{request.day} {item.name}"}

    @app.get("/api/videos")
    def videos():
        return liview.store.videos()

    @app.get("/poster/{name}")
    def video_poster(name: str):
        if "/" in name or "\\" in name or not name.endswith(".mp4"):
            raise HTTPException(status_code=404)
        path = liview.video_poster(name)
        if not path:
            raise HTTPException(status_code=404)
        # Die Adresse traegt den Stand des Videos (?v=), ein neues Video hat also eine neue Adresse.
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})

    @app.get("/video/{name}")
    def video_file(name: str):
        if "/" in name or "\\" in name or not name.endswith(".mp4"):
            raise HTTPException(status_code=404)
        path = liview.store.video_file(name)
        if not path:
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type="video/mp4")

    def frame_or_404(frame_id: int):
        frame = liview.store.get(frame_id)
        if not frame:
            raise HTTPException(status_code=404)
        return frame

    @app.get("/frame/{frame_id}")
    def frame_file(frame_id: int):
        return FileResponse(liview.store.file(frame_or_404(frame_id)), media_type="image/jpeg")

    @app.get("/thumb/{frame_id}")
    def frame_thumb(frame_id: int):
        return FileResponse(liview.store.thumbnail(frame_or_404(frame_id)), media_type="image/jpeg")

    return app


def _quiet(func, *args) -> None:
    try:
        func(*args)
    except Exception:  # noqa: BLE001 - steht schon im Protokoll und im Status
        pass


def preview_setup() -> tuple[Path | None, Path]:
    """Vorschau-Modus am PC: LIVIEW_SOURCE zeigt auf die Ablage von HAOS (Samba-Freigabe, z.B. \\\\<HA-IP>\\media\\liview).

    Optionen kommen dann aus LIVIEW_OPTIONS, sonst aus deren optionen.json (ohne Passwort,
    von HAOS exportiert), sonst aus dev-options.json oder dev-options.example.json im Repo.
    Der Standort steht dort als "_standort": [breite, laenge].
    """
    source = Path(os.environ["LIVIEW_SOURCE"]) if os.environ.get("LIVIEW_SOURCE") else None
    options_path = config.OPTIONS_PATH
    if source and "LIVIEW_OPTIONS" not in os.environ:
        repo = WEB_DIR.parents[2]
        candidates = [source / PREVIEW_OPTIONS, repo / "dev-options.json", repo / "dev-options.example.json"]
        options_path = next(path for path in candidates if path.is_file() or path == candidates[-1])
    if source and not os.environ.get("LIVIEW_LOCATION"):
        try:
            latitude, longitude = json.loads(options_path.read_text(encoding="utf-8"))["_standort"]
            os.environ["LIVIEW_LOCATION"] = f"{latitude},{longitude}"
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return source, options_path


def main() -> None:
    source, options_path = preview_setup()
    opts = config.load(options_path)
    if source:
        opts = dataclasses.replace(opts, storage_path=Path(os.environ.get("LIVIEW_OUTPUT", "vorschau-media")))
    logging.basicConfig(level=opts.log_level.upper(), format=LOG_FORMAT)
    setup_file_log(opts)
    # httpx schreibt sonst jede Adresse samt Anmelde-Token ins Protokoll,
    # der Planer jede Ausfuehrung (bei 5-s-Serien hunderte Zeilen).
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    log.info("liview %s, Home Assistant erkannt: %s", VERSION, "ja" if opts.in_home_assistant else "nein")
    for problem in opts.motive_problems:
        log.warning("Uebersprungen: %s", problem)
    log.info("Motive: %s", ", ".join(f"{item.name} ({item.typ}{'' if item.aktiv else ', aus'})"
                                     for item in opts.motive) or "keine")
    setup_timezone(opts)
    log.info("Ablage %s", opts.storage_path)
    for entry in storage_report(opts.storage_path):
        log.info("Speicher %(path)s: %(total_gb)s GB, frei %(free_gb)s GB, %(device)s", entry)

    liview = Liview(opts, source)
    liview.start()
    if not source:
        liview.export_options(options_path)
    # Die Vorschau ist nur auf diesem PC erreichbar, nicht im Netz.
    host, port = ("127.0.0.1", int(os.environ.get("LIVIEW_PORT", PREVIEW_PORT))) if source else ("0.0.0.0", PORT)
    if source:
        log.info("Vorschau unter http://localhost:%d", port)
    try:
        uvicorn.run(create_app(liview), host=host, port=port, log_level="warning")
    finally:
        liview.scheduler.shutdown(wait=False)
        liview.camera.close()


if __name__ == "__main__":
    main()
