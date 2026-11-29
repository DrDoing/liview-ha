"""Ablage der Bilder und SQLite-Index.

Layout unter storage_path:
  frames/JJJJ-MM-TT/<serie>/HHMMSS.jpg
  .thumbs/<gleicher Pfad>          Vorschaubilder, bei Bedarf erzeugt
  liview.db                        Index, liegt bewusst neben den Bildern
  bewertung.db                     Favoriten und Sterne; eigene Datei, weil die
                                   Vorschau liview.db jede Minute ueberschreibt
"""

import io
import json
import logging
import shutil
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageStat

from . import score

log = logging.getLogger(__name__)

THUMB_SIZE = (640, 360)

SCHEMA = """
CREATE TABLE IF NOT EXISTS frames (
    id INTEGER PRIMARY KEY,
    taken_at TEXT NOT NULL,
    day TEXT NOT NULL,
    series TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    bytes INTEGER NOT NULL,
    brightness REAL NOT NULL,
    saturation REAL NOT NULL,
    score REAL
);
CREATE INDEX IF NOT EXISTS frames_day_series ON frames(day, series, taken_at);
"""

# Schluessel: Video = Dateiname (<tag>_<serie>.mp4), Bild = frames.id.
# Ohne Herz und ohne Sterne gibt es keine Zeile.
RATING_SCHEMA = """
CREATE TABLE IF NOT EXISTS bewertung (
    art TEXT NOT NULL CHECK (art IN ('video', 'bild')),
    schluessel TEXT NOT NULL,
    sterne INTEGER NOT NULL DEFAULT 0 CHECK (sterne BETWEEN 0 AND 5),
    favorit INTEGER NOT NULL DEFAULT 0,
    geaendert TEXT NOT NULL,
    PRIMARY KEY (art, schluessel)
);
"""
RATING_KINDS = ("video", "bild")

# Aufraeumen (aufraeumen.py): Bilder, die dauerhaft bleiben, mit Grund; dazu je Tag, wann ausgewaehlt wurde.
# Liegt in bewertung.db, weil die Vorschau liview.db jede Minute ersetzt.
KEEP_SCHEMA = """
CREATE TABLE IF NOT EXISTS behalten (
    frame_id INTEGER NOT NULL,
    tag TEXT NOT NULL,
    grund TEXT NOT NULL,
    wert REAL,
    PRIMARY KEY (frame_id, grund)
);
CREATE INDEX IF NOT EXISTS behalten_tag ON behalten(tag);
CREATE TABLE IF NOT EXISTS auswahl_tage (
    tag TEXT PRIMARY KEY,
    ausgewaehlt TEXT NOT NULL,
    info TEXT
);
"""
NO_RATING = {"sterne": 0, "favorit": False}


@dataclass(frozen=True)
class Frame:
    id: int
    taken_at: str
    day: str
    series: str
    path: str
    width: int
    height: int
    bytes: int
    brightness: float
    saturation: float
    score: float | None = None  # Regelbewertung, siehe score.py; fehlt bei Bildern vor 0.5.0


def measure(data: bytes) -> tuple[int, int, float, float, float]:
    """Breite, Hoehe, mittlere Helligkeit, Saettigung (0..255) und Bewertung.

    draft() laesst den JPEG-Decoder nur ein verkleinertes Bild auspacken,
    das spart bei 16 MP den groessten Teil der Zeit.
    """
    image = Image.open(io.BytesIO(data))
    width, height = image.size
    image.draft("RGB", (width // 8, height // 8))
    rgb = image.convert("RGB")
    _, s_mean, v_mean = ImageStat.Stat(rgb.convert("HSV")).mean
    return width, height, v_mean, s_mean, score.rate(rgb)


class Store:
    def __init__(self, root: Path, source: Path | None = None):
        """source: Vorschau-Modus. Bilder, Videos und Datenbank kommen von dort und werden
        nur gelesen (z.B. die Samba-Freigabe von HAOS); alles Neue entsteht unter root."""
        self.root = root
        self.source = source
        self.frames_dir = root / "frames"
        self.thumbs_dir = root / ".thumbs"
        self.videos_dir = root / "videos"
        self.work_dir = root / ".work"
        self.frames_dir.mkdir(parents=True, exist_ok=True)
        self.videos_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.synced_at: datetime | None = None
        self.db = sqlite3.connect(root / "liview.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        if source:
            self.sync()
        self.db.executescript(SCHEMA)
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(frames)")}
        if "score" not in columns:  # Datenbanken vor 0.5.0
            with self.db:
                self.db.execute("ALTER TABLE frames ADD COLUMN score REAL")
        self.rating_lock = threading.Lock()
        self.rating_db = sqlite3.connect(root / "bewertung.db", check_same_thread=False)
        self.rating_db.row_factory = sqlite3.Row
        self.rating_db.executescript(RATING_SCHEMA + KEEP_SCHEMA)

    def sync(self) -> None:
        """Vorschau: Datenbank der Quelle als konsistente Kopie uebernehmen; die Quelle bleibt unberuehrt."""
        uri = (self.source / "liview.db").as_uri()
        if uri.startswith("file://") and not uri.startswith("file:///"):
            # UNC-Pfad (\\server\freigabe): SQLite will den Rechner im Pfad, nicht als URI-Authority.
            uri = "file:////" + uri[len("file://"):]
        source = sqlite3.connect(f"{uri}?mode=ro", uri=True)
        try:
            with self.lock:
                source.backup(self.db)
        finally:
            source.close()
        self.synced_at = datetime.now().astimezone().replace(microsecond=0)

    def add(self, data: bytes, series: str, taken_at: datetime) -> Frame:
        if self.source:
            raise RuntimeError("Vorschau: es wird nur gelesen, keine Aufnahmen")
        width, height, brightness, saturation, rating = measure(data)
        day = taken_at.strftime("%Y-%m-%d")
        relative = Path("frames") / day / series / f"{taken_at:%H%M%S}.jpg"
        # Bei der Zeitumstellung im Herbst gibt es eine Stunde doppelt.
        counter = 2
        while (self.root / relative).exists():
            relative = relative.with_name(f"{taken_at:%H%M%S}-{counter}.jpg")
            counter += 1
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(".part")
        temp.write_bytes(data)
        temp.replace(target)
        with self.lock, self.db:
            cursor = self.db.execute(
                "INSERT OR REPLACE INTO frames (taken_at, day, series, path, width, height, bytes,"
                " brightness, saturation, score) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (taken_at.isoformat(timespec="seconds"), day, series, relative.as_posix(),
                 width, height, len(data), brightness, saturation, rating),
            )
            frame_id = cursor.lastrowid
        return self.get(frame_id)

    def get(self, frame_id: int) -> Frame | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM frames WHERE id = ?", (frame_id,)).fetchone()
        return Frame(**row) if row else None

    def days(self) -> list[tuple[str, int]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT day, COUNT(*) AS n FROM frames GROUP BY day ORDER BY day DESC").fetchall()
        return [(row["day"], row["n"]) for row in rows]

    # Reihenfolge immer ueber die id: sie steigt mit der Aufnahme, auch wenn die
    # Uhr bei der Zeitumstellung zurueckspringt.

    @staticmethod
    def _day_filter(day: str, series: str | None, only: list[int] | None) -> tuple[str, list]:
        """only: nur diese Bildnummern (z.B. die bewerteten); als JSON, damit es keine Grenze gibt."""
        query = " WHERE day = ?"
        params: list = [day]
        if series:
            query += " AND series = ?"
            params.append(series)
        if only is not None:
            query += " AND id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(only))
        return query, params

    def frames_of_day(self, day: str, series: str | None = None, limit: int = 500, offset: int = 0,
                      only: list[int] | None = None) -> list[Frame]:
        """Neueste zuerst; limit und offset blaettern seitenweise."""
        where, params = self._day_filter(day, series, only)
        with self.lock:
            rows = self.db.execute(f"SELECT * FROM frames{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                                   params + [limit, offset]).fetchall()
        return [Frame(**row) for row in rows]

    def count_of_day(self, day: str, series: str | None = None, only: list[int] | None = None) -> int:
        where, params = self._day_filter(day, series, only)
        with self.lock:
            return self.db.execute(f"SELECT COUNT(*) FROM frames{where}", params).fetchone()[0]

    def series_of_day(self, day: str) -> list[tuple[str, int]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT series, COUNT(*) AS n FROM frames WHERE day = ? GROUP BY series ORDER BY series",
                (day,)).fetchall()
        return [(row["series"], row["n"]) for row in rows]

    def series_frames(self, day: str, series: str) -> list[Frame]:
        """Alle Bilder einer Serie in Aufnahmereihenfolge, fuer das Rendern."""
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM frames WHERE day = ? AND series = ? ORDER BY id", (day, series)).fetchall()
        return [Frame(**row) for row in rows]

    def day_frames(self, day: str) -> list[Frame]:
        """Alle Bilder eines Tages ueber alle Serien in Aufnahmereihenfolge."""
        with self.lock:
            rows = self.db.execute("SELECT * FROM frames WHERE day = ? ORDER BY id", (day,)).fetchall()
        return [Frame(**row) for row in rows]

    def rate(self, frame: Frame) -> float:
        """Bewertung nachholen (Bilder vor 0.5.0) und speichern."""
        if frame.score is not None:
            return frame.score
        with Image.open(self.file(frame)) as image:
            image.draft("RGB", (image.width // 8, image.height // 8))
            rating = score.rate(image)
        with self.lock, self.db:
            self.db.execute("UPDATE frames SET score = ? WHERE id = ?", (rating, frame.id))
        return rating

    def latest(self) -> Frame | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM frames ORDER BY id DESC LIMIT 1").fetchone()
        return Frame(**row) if row else None

    def latest_color(self, min_saturation: float) -> Frame | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM frames WHERE saturation >= ? ORDER BY id DESC LIMIT 1",
                                  (min_saturation,)).fetchone()
        return Frame(**row) if row else None

    # --- Bewertung: Herz und 0-5 Sterne, getrennt voneinander ---------------

    def ratings(self, kind: str, keys: list) -> dict[str, dict]:
        """Bewertung je Schluessel; Schluessel ohne Bewertung fehlen im Ergebnis."""
        with self.rating_lock:
            rows = self.rating_db.execute(
                "SELECT schluessel, sterne, favorit FROM bewertung"
                " WHERE art = ? AND schluessel IN (SELECT value FROM json_each(?))",
                (kind, json.dumps([str(key) for key in keys]))).fetchall()
        return {row["schluessel"]: {"sterne": row["sterne"], "favorit": bool(row["favorit"])} for row in rows}

    def set_rating(self, kind: str, key, stars: int, favorite: bool) -> dict:
        if kind not in RATING_KINDS or not 0 <= stars <= 5:
            raise ValueError("Bewertung ungueltig")
        with self.rating_lock, self.rating_db:
            if stars == 0 and not favorite:
                self.rating_db.execute("DELETE FROM bewertung WHERE art = ? AND schluessel = ?", (kind, str(key)))
            else:
                self.rating_db.execute(
                    "INSERT OR REPLACE INTO bewertung (art, schluessel, sterne, favorit, geaendert)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (kind, str(key), stars, int(favorite),
                     datetime.now().astimezone().isoformat(timespec="seconds")))
        return {"sterne": stars, "favorit": favorite}

    def rated(self, kind: str, favorite: bool = False, min_stars: int = 0) -> list[str]:
        """Schluessel mit Herz (favorite) und/oder mindestens min_stars Sternen."""
        query = "SELECT schluessel FROM bewertung WHERE art = ?"
        params: list = [kind]
        if favorite:
            query += " AND favorit = 1"
        if min_stars:
            query += " AND sterne >= ?"
            params.append(min_stars)
        with self.rating_lock:
            return [row[0] for row in self.rating_db.execute(query, params)]

    # --- Aufraeumen: ausgewaehlte Bilder je Tag ------------------------------

    def set_selection(self, day: str, items: list[tuple[int, str, float | None]], info: dict) -> None:
        """Auswahl eines Tages ersetzen: (frame_id, grund, wert) je behaltenem Bild."""
        with self.rating_lock, self.rating_db:
            self.rating_db.execute("DELETE FROM behalten WHERE tag = ?", (day,))
            self.rating_db.executemany("INSERT OR REPLACE INTO behalten (frame_id, tag, grund, wert) VALUES (?, ?, ?, ?)",
                                       [(frame_id, day, reason, value) for frame_id, reason, value in items])
            self.rating_db.execute(
                "INSERT OR REPLACE INTO auswahl_tage (tag, ausgewaehlt, info) VALUES (?, ?, ?)",
                (day, datetime.now().astimezone().isoformat(timespec="seconds"), json.dumps(info, ensure_ascii=False)))

    def selection(self, day: str) -> list[dict]:
        with self.rating_lock:
            rows = self.rating_db.execute("SELECT frame_id, grund, wert FROM behalten WHERE tag = ? ORDER BY frame_id",
                                          (day,)).fetchall()
        return [dict(row) for row in rows]

    def selected_days(self) -> dict[str, dict]:
        """Tage mit fertiger Auswahl: Zeitpunkt, Info und Zahl der behaltenen Bilder."""
        with self.rating_lock:
            rows = self.rating_db.execute(
                "SELECT a.tag, a.ausgewaehlt, a.info, (SELECT COUNT(DISTINCT frame_id) FROM behalten b"
                " WHERE b.tag = a.tag) AS n FROM auswahl_tage a ORDER BY a.tag DESC").fetchall()
        return {row["tag"]: {"ausgewaehlt": row["ausgewaehlt"], "info": json.loads(row["info"] or "{}"),
                             "anzahl": row["n"]} for row in rows}

    def kept_ids(self) -> set[int]:
        """Alle Bilder, die bleiben: ausgewaehlt oder bewertet (Herz oder Sterne)."""
        with self.rating_lock:
            kept = {row[0] for row in self.rating_db.execute("SELECT frame_id FROM behalten")}
            kept |= {int(row[0]) for row in self.rating_db.execute(
                "SELECT schluessel FROM bewertung WHERE art = 'bild'")}
        return kept

    def delete_frames(self, frames: list[Frame]) -> int:
        """Bilder endgueltig loeschen: Datei, Vorschaubild, Zeile im Index. Nie in der Vorschau."""
        if self.source:
            raise RuntimeError("Vorschau: es wird nichts geloescht")
        freed = 0
        for frame in frames:
            path = self.root / frame.path
            try:
                freed += path.stat().st_size
                path.unlink()
            except FileNotFoundError:
                pass
            (self.thumbs_dir / frame.path).unlink(missing_ok=True)
        with self.lock, self.db:
            self.db.executemany("DELETE FROM frames WHERE id = ?", [(frame.id,) for frame in frames])
        return freed

    def video_path(self, day: str, series: str) -> Path:
        return self.videos_dir / f"{day}_{series}.mp4"

    def video_dirs(self) -> list[Path]:
        """Eigene Videos zuerst; in der Vorschau dahinter die der Quelle."""
        return [self.videos_dir] + ([self.source / "videos"] if self.source else [])

    def videos(self) -> list[dict]:
        found = {}
        for folder in self.video_dirs():
            for path in folder.glob("*.mp4"):
                if path.name.endswith(".part.mp4") or path.name in found:
                    continue
                stat = path.stat()
                day, _, series = path.stem.partition("_")
                seconds = None
                try:  # Laenge aus den Kodierdaten daneben (publish.write_video_meta)
                    seconds = json.loads(path.with_suffix(".json").read_text(encoding="utf-8")).get("dauer_s")
                except (OSError, ValueError):
                    pass
                found[path.name] = {"name": path.name, "bytes": stat.st_size, "tag": day, "serie": series,
                                    "dauer_s": seconds,
                                    "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")}
        ratings = self.ratings("video", list(found))
        for name, video in found.items():
            video.update(ratings.get(name, NO_RATING))
        return [found[name] for name in sorted(found, reverse=True)]

    def video_file(self, name: str) -> Path | None:
        for folder in self.video_dirs():
            if (folder / name).is_file():
                return folder / name
        return None

    def file(self, frame: Frame) -> Path:
        return (self.source or self.root) / frame.path

    def thumbnail(self, frame: Frame) -> Path:
        target = self.thumbs_dir / frame.path
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(self.file(frame)) as image:
                image.draft("RGB", (THUMB_SIZE[0] * 2, THUMB_SIZE[1] * 2))
                image = image.convert("RGB")
                image.thumbnail(THUMB_SIZE)
                image.save(target, "JPEG", quality=80)
        return target


def storage_report(root: Path) -> list[dict]:
    """Belegung des Ablageorts und aller Datentraeger unter /media.

    Damit sieht man im Protokoll, ob HAOS die zusaetzlichen SSDs eingebunden hat.
    """
    candidates = [root]
    media = Path("/media")
    if media.is_dir():
        candidates += [entry for entry in media.iterdir() if entry.is_dir()]
    mounts = {}
    try:
        for line in Path("/proc/mounts").read_text().splitlines():
            device, mountpoint, fstype, *_ = line.split()
            mounts[mountpoint] = f"{device} ({fstype})"
    except OSError:
        pass

    def device_of(path: Path) -> str:
        # Laengster Einhaengepunkt, unter dem der Pfad liegt.
        best = ""
        for mountpoint in mounts:
            inside = path.as_posix() == mountpoint or path.as_posix().startswith(mountpoint.rstrip("/") + "/")
            if inside and len(mountpoint) > len(best):
                best = mountpoint
        return mounts.get(best, "-")

    report = []
    seen = set()
    for path in candidates:
        path = path.resolve()
        if path in seen:
            continue
        seen.add(path)
        try:
            usage = shutil.disk_usage(path)
        except OSError:
            continue
        report.append({
            "path": str(path),
            "device": device_of(path),
            "total_gb": round(usage.total / 1e9, 1),
            "free_gb": round(usage.free / 1e9, 1),
        })
    return report
