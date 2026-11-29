"""Rohbilder aufraeumen: je Tag die schoensten Bilder auswaehlen, den Rest nach einigen Tagen loeschen.

Auswahl fuer Tag D am Mittag von D+1 (dann sind Nacht und Monduntergang vorbei), Gruende:

  morgenrot, abendrot  roetestes Bild der Sonnenserie, wenn der Himmel deutlich rot ist
  mond                 erstes Bild nach dem Aufgang bzw. letztes vor dem Untergang mit sichtbarem Mond
  sterne               Bild mit den meisten Sternen der Nacht von D auf D+1, nur bei klarem Himmel
  bestes               die 3 besten Farbbilder (score.rate), mindestens 2 h auseinander
  tagesbild            das Tagesbild jedes Tagesbild-Motivs, sonst bricht dessen Video

Bewertete Bilder (Herz oder Sterne) bleiben immer. Videos und Sternspuren-Bilder sind keine
Rohbilder und werden nie angefasst. Die Schwellen sind im November 2026 an Bildern der Duo 3V
geeicht (Rot, Sterne, Mond), Werte siehe unten.

Loeschen: taeglich 03:30 alle Rohbilder, die aelter als aufraeumen_tage sind und weder ausgewaehlt
noch bewertet. Modus "probe" schreibt nur auf, was weg wuerde; erst "an" loescht wirklich.
"""

import json
import logging
import threading
from collections import deque
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable

import numpy as np
from astral import moon
from astral.sun import elevation
from PIL import Image

from . import stars, sun
from .store import Frame, Store

log = logging.getLogger(__name__)

MIN_SATURATION = 2.0          # darunter Infrarot-/Nachtbild, wie in main.py
SELECT_AT = time(12, 0)       # Auswahl fuer D ab diesem Zeitpunkt an D+1
STEP = 12                     # Sonnenserie: jedes 12. Bild (1 min bei 5 s), dann um das beste herum dicht
# Rot am Himmel (Anteil der Himmelspixel in %): rot, orange, rosa
RED_HUE = (45, 300)           # Farbton <= 45 Grad oder >= 300 Grad
RED_MIN = 0.3                 # Saettigung >= 0,30, Helligkeit >= 0,20
SOFT_MIN = 4.0                # Saettigung >= 0,15, Helligkeit >= 0,20
# Sterne
NIGHT_STEP = 10
NIGHT_MIN_STARS = 30
# Mond: hellster runder, ueberbelichteter Fleck, der sich zwischen zwei Bildern bewegt (Lampen nicht)
MOON_SAMPLE = timedelta(minutes=4)
MOON_SPAN = timedelta(hours=4)
MOON_SKY = 0.62               # Anteil der Bildhoehe von oben, darunter liegt das Tal
MOON_MOVE = (6, 400)          # so weit (Pixel, volle Aufloesung) bewegt er sich in 4-15 min
MOON_RIDGE = 4                # Zeilen (1/8) unter dem Himmelsrand, die noch als Himmel zaehlen
MOON_BORDER = 2               # Pixel (1/2) Abstand zum Bildrand
MOON_MAX_SUN = -6.0           # Sonnenhoehe in Grad, ab der der Himmel dunkel genug ist
# Bestes des Tages
BEST_COUNT = 3
BEST_GAP = timedelta(hours=2)
REPORT_DIR = "aufraeumen"


def _when(frame: Frame) -> datetime:
    # Bilder der allerersten Version haben keine Zeitzone: dann Ortszeit annehmen.
    moment = datetime.fromisoformat(frame.taken_at)
    return moment if moment.tzinfo else moment.astimezone()


# --- Himmelsmaske ------------------------------------------------------------

def sky_mask(store: Store, days: list[str]) -> np.ndarray | None:
    """Himmel bis zum Grat, in 1/8-Aufloesung: blaue Pixel klarer Mittagsbilder, je Spalte von oben.

    Je Tag das am besten bewertete Mittagsbild (11-14 Uhr); ueber mehrere Tage vereint, damit
    Wolken nicht stoeren. Berge sind nie blauer als rot, auch im Dunst nicht durchgehend von oben.
    """
    union = None
    for day in days:
        frames = [f for f in store.day_frames(day)
                  if f.saturation >= MIN_SATURATION and f.score is not None and 11 <= _when(f).hour < 14]
        if not frames:
            continue
        best = max(frames, key=lambda f: f.score)
        try:
            rgb = np.asarray(_scaled(store.file(best), 8, "RGB"), dtype=np.int16)
        except OSError:
            continue
        blue = (rgb[..., 2] > rgb[..., 0] + 20) & (rgb[..., 2] > 90)
        union = blue if union is None or union.shape != blue.shape else union | blue
    if union is None:
        return None
    h, w = union.shape
    mask = np.zeros_like(union)
    for x in range(w):
        column = union[:, x]
        y = int(np.argmin(column)) if not column.all() else h
        mask[:max(0, y - 3), x] = True
    return mask if mask.mean() > 0.05 else None


def _scaled(path: Path, factor: int, mode: str) -> Image.Image:
    with Image.open(path) as image:
        image.draft(mode, (image.width // factor, image.height // factor))
        return image.convert(mode)


def red_share(path: Path, mask: np.ndarray) -> tuple[float, float]:
    """Anteil kraeftig roter und zart roter Himmelspixel in Prozent."""
    hsv = np.asarray(_scaled(path, 8, "RGB").convert("HSV"), dtype=np.float32)
    if hsv.shape[:2] != mask.shape:
        return 0.0, 0.0
    hsv = hsv[mask]
    hue, sat, val = hsv[:, 0] * 360 / 255, hsv[:, 1] / 255, hsv[:, 2] / 255
    red = (hue <= RED_HUE[0]) | (hue >= RED_HUE[1])
    strong = float((red & (sat >= 0.30) & (val >= 0.20)).mean()) * 100
    soft = float((red & (sat >= 0.15) & (val >= 0.20)).mean()) * 100
    return round(strong, 2), round(soft, 2)


# --- Mond --------------------------------------------------------------------

def _components(mask: np.ndarray):
    seen = np.zeros_like(mask, dtype=bool)
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys, xs):
        if seen[y0, x0]:
            continue
        queue, pixels = deque([(y0, x0)]), []
        seen[y0, x0] = True
        while queue:
            y, x = queue.popleft()
            pixels.append((y, x))
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny, nx = y + dy, x + dx
                if 0 <= ny < mask.shape[0] and 0 <= nx < mask.shape[1] and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    queue.append((ny, nx))
        yield np.array(pixels)


def moon_spot(path: Path, east: bool, sky: np.ndarray | None = None) -> tuple[int, int] | None:
    """Mitte des groessten runden, ueberbelichteten Flecks am Himmel auf der Ost- bzw. Westhaelfte.

    sky (Himmelsmaske in 1/8): der Fleck muss am Himmel liegen, hoechstens MOON_RIDGE Zeilen unter
    dessen Rand (der aufgehende Mond lugt ueber den Grat); Lampen am Hang fallen so heraus. Flecken
    am Bildrand sind helle Wolken oder Blendung, kein Mond.
    """
    gray = np.asarray(_scaled(path, 2, "L"), dtype=np.int16)
    h, w = gray.shape
    top = gray[: int(h * MOON_SKY)]
    offset = w // 2 if east else 0
    half = top[:, offset:offset + w // 2]
    bright = half >= 250
    if not bright.any() or bright.sum() > 30000:
        return None
    best = None
    for pixels in _components(bright):
        if len(pixels) < 6:
            continue
        ys, xs = pixels[:, 0], pixels[:, 1] + offset
        if xs.min() <= MOON_BORDER or xs.max() >= w - 1 - MOON_BORDER or ys.min() <= MOON_BORDER:
            continue
        ph, pw = np.ptp(ys) + 1, np.ptp(xs) + 1
        if len(pixels) / (np.pi / 4 * pw * ph) < 0.5 or not 0.5 <= pw / ph <= 2:
            continue
        if sky is not None:
            col = min(sky.shape[1] - 1, int(xs.mean() * 2 // 8))
            row = min(sky.shape[0] - 1, int(ys.mean() * 2 // 8))
            if not sky[max(0, row - MOON_RIDGE):row + 1, col].any():
                continue
        if best is None or len(pixels) > len(best):
            best = pixels
    if best is None:
        return None
    return round((best[:, 1].mean() + offset) * 2), round(best[:, 0].mean() * 2)


# --- Auswahl -----------------------------------------------------------------

class Cleanup:
    def __init__(self, store: Store, opts, observer: Callable, daily_frames: Callable[[str], list[Frame]],
                 preview: bool):
        """daily_frames(tag): Tagesbilder aller Tagesbild-Motive dieses Tages."""
        self.store = store
        self.opts = opts
        self.observer = observer
        self.daily_frames = daily_frames
        self.preview = preview
        self.lock = threading.Lock()
        self.mask: np.ndarray | None = None
        self.mask_day: str | None = None
        self.state: dict = {"modus": opts.aufraeumen, "tage": opts.aufraeumen_tage, "auswahl_laeuft": None,
                            "auswahl_offen": None, "letzter_lauf": None, "fehler": None}
        self.report_dir = store.root / REPORT_DIR

    # Himmelsmaske einmal am Tag aus den letzten zwei Wochen
    def _mask(self) -> np.ndarray | None:
        today = date.today().isoformat()
        if self.mask_day != today:
            days = sorted(day for day, _ in self.store.days() if day < today)[-14:]
            self.mask = sky_mask(self.store, days)
            self.mask_day = today
            log.info("Himmelsmaske aus %d Tagen: %s", len(days),
                     f"{self.mask.mean() * 100:.0f} % des Bildes" if self.mask is not None else "keine")
        return self.mask

    def pending_days(self, now: datetime | None = None) -> list[str]:
        """Tage mit Bildern ohne Auswahl, deren Auswahlzeit (Mittag des Folgetags) vorbei ist."""
        now = now or datetime.now().astimezone()
        done = self.store.selected_days()
        result = []
        for day, _ in self.store.days():
            ready = datetime.combine(date.fromisoformat(day) + timedelta(days=1), SELECT_AT).astimezone()
            if day not in done and now >= ready:
                result.append(day)
        return sorted(result)

    def run_pending(self) -> None:
        """Alle offenen Tage auswaehlen, aelteste zuerst; laeuft im Hintergrund."""
        if not self.lock.acquire(blocking=False):
            return
        try:
            days = self.pending_days()
            if days:
                log.info("Auswahl fuer %d Tage: %s bis %s", len(days), days[0], days[-1])
            for index, day in enumerate(days):
                self.state.update(auswahl_laeuft=day, auswahl_offen=len(days) - index)
                try:
                    self.select_day(day)
                except Exception as exc:  # noqa: BLE001 - naechster Tag, Fehler im Status
                    self.state["fehler"] = f"Auswahl {day}: {exc}"
                    log.exception("Auswahl fuer %s fehlgeschlagen", day)
        finally:
            self.state.update(auswahl_laeuft=None, auswahl_offen=0)
            self.lock.release()

    def select_day(self, day: str) -> list[tuple[int, str, float | None]]:
        frames = self.store.day_frames(day)
        chosen: list[tuple[int, str, float | None]] = []
        info: dict = {}
        mask = self._mask()
        for series, reason in (("sonnenaufgang", "morgenrot"), ("sonnenuntergang", "abendrot")):
            pick = self._reddest([f for f in frames if f.series == series], mask)
            if pick:
                frame, strong, soft = pick
                info[reason] = {"rot": strong, "zart": soft, "zeit": frame.taken_at[11:16]}
                if strong >= RED_MIN or soft >= SOFT_MIN:
                    chosen.append((frame.id, reason, strong))
        night = self._starriest(day)
        if night:
            frame, count = night
            info["sterne"] = {"anzahl": count, "zeit": frame.taken_at[11:16]}
            if count >= NIGHT_MIN_STARS:
                chosen.append((frame.id, "sterne", count))
        for frame, kind in self._moon(day):
            info.setdefault("mond", []).append({"art": kind, "zeit": frame.taken_at[11:16]})
            chosen.append((frame.id, "mond", None))
        for frame in self.daily_frames(day):
            chosen.append((frame.id, "tagesbild", None))
        taken_ids = {frame_id for frame_id, _, _ in chosen}
        for frame in self._best(frames, taken_ids):
            chosen.append((frame.id, "bestes", frame.score))
        self.store.set_selection(day, chosen, info)
        log.info("Auswahl %s: %d Bilder (%s)", day, len({c[0] for c in chosen}),
                 ", ".join(sorted({reason for _, reason, _ in chosen})) or "keine")
        return chosen

    def _reddest(self, frames: list[Frame], mask: np.ndarray | None):
        frames = [f for f in frames if f.saturation >= MIN_SATURATION]
        if not frames or mask is None:
            return None
        values: dict[int, tuple[float, float]] = {}

        def value(i: int) -> tuple[float, float]:
            if i not in values:
                try:
                    values[i] = red_share(self.store.file(frames[i]), mask)
                except OSError:
                    values[i] = (0.0, 0.0)
            return values[i]

        for i in range(0, len(frames), STEP):
            value(i)
        best = max(values, key=lambda i: values[i])
        for i in range(max(0, best - STEP + 1), min(len(frames), best + STEP)):
            value(i)
        best = max(values, key=lambda i: values[i])
        return frames[best], *values[best]

    def _starriest(self, day: str):
        """Meiste Sterne in der Nacht von day auf den Folgetag, nur klare Bilder."""
        start = datetime.combine(date.fromisoformat(day), time(12)).astimezone()
        end = start + timedelta(days=1)
        nexts = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        frames = [f for f in self.store.day_frames(day) + self.store.day_frames(nexts)
                  if f.series == "nacht" and start <= _when(f) < end]
        if not frames:
            return None
        counts: dict[int, int] = {}

        def value(i: int) -> int:
            if i not in counts:
                try:
                    n, brightness, structure = stars.measure(self.store.file(frames[i]))
                    counts[i] = n if brightness <= stars.MAX_SKY_BRIGHTNESS and \
                        structure <= stars.MAX_SKY_STRUCTURE else 0
                except OSError:
                    counts[i] = 0
            return counts[i]

        for i in range(0, len(frames), NIGHT_STEP):
            value(i)
        best = max(counts, key=counts.get)
        for i in range(max(0, best - NIGHT_STEP + 1), min(len(frames), best + NIGHT_STEP)):
            value(i)
        best = max(counts, key=counts.get)
        return frames[best], counts[best]

    def _moon(self, day: str) -> list[tuple[Frame, str]]:
        """Erstes Bild nach dem Mondaufgang und letztes vor dem Monduntergang, auf denen er zu sehen ist."""
        obs = self.observer()
        if obs is None:
            return []
        result = []
        for kind, find in (("aufgang", moon.moonrise), ("untergang", moon.moonset)):
            try:
                event = find(obs, date.fromisoformat(day), tzinfo=sun.local_zone())
            except ValueError:
                event = None
            if event is None:
                continue
            span = (event, event + MOON_SPAN) if kind == "aufgang" else (event - MOON_SPAN, event)
            days = {span[0].date().isoformat(), span[1].date().isoformat()}
            # Nur bei dunklem Himmel (Sonne unter -6 Grad): in der Daemmerung leuchtet der Himmel am
            # Rand selbst ueberbelichtet und wandert mit, das sah wie ein Mond aus.
            frames = sorted((f for d in days for f in self.store.day_frames(d)
                             if f.saturation < MIN_SATURATION and span[0] <= _when(f) <= span[1]
                             and elevation(obs, _when(f)) <= MOON_MAX_SUN),
                            key=lambda f: f.id)
            sample, last = [], None
            for f in frames:
                if last is None or _when(f) - last >= MOON_SAMPLE:
                    sample.append(f)
                    last = _when(f)
            if kind == "untergang":
                sample.reverse()
            east = kind == "aufgang"
            previous = None
            mask = self._mask()
            for f in sample:
                try:
                    spot = moon_spot(self.store.file(f), east, mask)
                except OSError:
                    spot = None
                if spot and previous:
                    moved = abs(spot[0] - previous[1][0]) + abs(spot[1] - previous[1][1])
                    if MOON_MOVE[0] <= moved <= MOON_MOVE[1]:
                        result.append((previous[0], kind))  # das zeitlich naeher am Ereignis liegende
                        break
                previous = (f, spot) if spot else None
        return result

    def _best(self, frames: list[Frame], exclude: set[int]) -> list[Frame]:
        ranked = sorted((f for f in frames if f.saturation >= MIN_SATURATION and f.score is not None
                         and f.id not in exclude), key=lambda f: f.score, reverse=True)
        picked: list[Frame] = []
        for f in ranked:
            if all(abs(_when(f) - _when(p)) >= BEST_GAP for p in picked):
                picked.append(f)
            if len(picked) == BEST_COUNT:
                break
        return picked

    # --- Loeschen --------------------------------------------------------------

    def candidates(self, today: date | None = None) -> dict[str, list[Frame]]:
        """Je Tag die Rohbilder, die weg koennen: aelter als aufraeumen_tage, ausgewaehlt, nicht behalten."""
        today = today or date.today()
        cutoff = (today - timedelta(days=self.opts.aufraeumen_tage)).isoformat()
        done = self.store.selected_days()
        kept = self.store.kept_ids()
        result = {}
        for day, _ in self.store.days():
            if day >= cutoff or day not in done:
                continue  # zu jung, oder ohne Auswahl: dann bleibt alles
            frames = [f for f in self.store.day_frames(day) if f.id not in kept]
            if frames:
                result[day] = frames
        return result

    def run_cleanup(self) -> dict:
        """Taeglich 03:30. probe: nur auflisten; an: loeschen (nie in der Vorschau)."""
        mode = self.opts.aufraeumen
        if mode == "aus":
            return {}
        self.run_pending()
        found = self.candidates()
        delete = mode == "an" and not self.preview
        days = {day: {"bilder": len(frames), "bytes": sum(f.bytes for f in frames)} for day, frames in found.items()}
        total = sum(d["bilder"] for d in days.values())
        size = sum(d["bytes"] for d in days.values())
        freed = 0
        if delete:
            for day, frames in found.items():
                freed += self.store.delete_frames(frames)
                for folder in sorted({(self.store.root / f.path).parent for f in frames}, reverse=True):
                    for path in (folder, folder.parent):
                        try:
                            path.rmdir()  # nur wenn leer
                        except OSError:
                            pass
        report = {"zeit": datetime.now().astimezone().isoformat(timespec="seconds"), "modus": mode,
                  "geloescht": delete, "aelter_als_tage": self.opts.aufraeumen_tage, "bilder": total,
                  "bytes": size, "frei_gemacht": freed, "tage": days}
        self.report_dir.mkdir(parents=True, exist_ok=True)
        target = self.report_dir / f"{'loeschlauf' if delete else 'probelauf'}-{date.today().isoformat()}.json"
        part = target.with_suffix(".part")
        part.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        part.replace(target)
        self.state["letzter_lauf"] = {key: report[key] for key in ("zeit", "modus", "geloescht", "bilder", "bytes")}
        self.state["letzter_lauf"]["tage"] = len(days)
        log.info("Aufraeumen (%s): %d Bilder aus %d Tagen, %.1f GB %s", mode, total, len(days), size / 1e9,
                 "geloescht" if delete else "wuerden geloescht (Probelauf)")
        return report

    def last_report(self) -> dict | None:
        reports = sorted(self.report_dir.glob("*lauf-*.json")) if self.report_dir.is_dir() else []
        if not reports:
            return None
        latest = max(reports, key=lambda p: (p.name.split("-", 1)[1], p.name))
        try:
            return json.loads(latest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
