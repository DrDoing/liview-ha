"""Feste Datei-Schnittstelle fuer andere Add-ons (z.B. tv_sender).

  index.json   Videoliste und letztes Farbbild, Felder siehe build_index
  latest.jpg   letztes Farbbild als volles Panorama
  videos/<name>.json  Kodierparameter je Video, Grundlage fuer index.json

Alles wird atomar ersetzt (.part schreiben, dann umbenennen), damit Leser
nie eine halbe Datei sehen. liview.db ist kein Teil der Schnittstelle.
"""

import json
import logging
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path

from .store import NO_RATING, Frame, Store

log = logging.getLogger(__name__)

SCHEMA = 1
UNKNOWN_FORMAT = "unbekannt"


def _write_atomic(target: Path, text: str) -> None:
    part = target.with_name(target.name + ".part")
    part.write_text(text, encoding="utf-8")
    os.replace(part, target)


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec="seconds")


class Publisher:
    def __init__(self, store: Store, min_saturation: float, current_format: str):
        self.store = store
        self.min_saturation = min_saturation
        self.current_format = current_format
        self.index_path = store.root / "index.json"
        self.latest_path = store.root / "latest.jpg"
        self.latest_any_path = store.root / "latest-any.jpg"  # neuestes Bild, auch nachts (grau)
        self.lock = threading.Lock()

    def is_color(self, frame: Frame) -> bool:
        return frame.saturation >= self.min_saturation

    def write_video_meta(self, video: Path, day: str, series: str, result: dict) -> None:
        meta = {key: result[key] for key in ("width", "height", "fps", "codec", "format", "frames", "crop")}
        meta["encoder"] = result.get("encoder", "cpu")  # cpu (libx264) oder vaapi (Grafikeinheit)
        meta.update(serie=series, tag=day, dauer_s=result["seconds"])
        _write_atomic(video.with_suffix(".json"), json.dumps(meta, ensure_ascii=False, indent=2))

    def _video_entry(self, video: Path, rating: dict) -> dict:
        stat = video.stat()
        day, _, series = video.stem.partition("_")
        # favorit (Herz) und sterne (0-5) setzt man in der Galerie, unabhaengig voneinander.
        entry = {"name": video.name, "pfad": f"videos/{video.name}", "serie": series, "tag": day,
                 "dauer_s": None, "groesse": stat.st_size, "zeitpunkt": _iso(stat.st_mtime),
                 "width": None, "height": None, "fps": None, "codec": None, "format": UNKNOWN_FORMAT, "encoder": None,
                 "favorit": rating["favorit"], "sterne": rating["sterne"]}
        meta_path = video.with_suffix(".json")
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                for key in ("serie", "tag", "dauer_s", "width", "height", "fps", "codec", "format", "encoder"):
                    if key in meta:
                        entry[key] = meta[key]
            except (OSError, ValueError) as exc:
                log.warning("Metadaten %s unlesbar: %s", meta_path.name, exc)
        return entry

    def build_index(self) -> dict:
        videos = sorted((path for path in self.store.videos_dir.glob("*.mp4")
                         if not path.name.endswith(".part.mp4")),
                        key=lambda path: path.stat().st_mtime, reverse=True)
        latest = self.store.latest_color(self.min_saturation)
        newest = self.store.latest()
        ratings = self.store.ratings("video", [path.name for path in videos])
        return {
            "schema": SCHEMA,
            "erzeugt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "format": self.current_format,
            "videos": [self._video_entry(path, ratings.get(path.name, NO_RATING)) for path in videos],
            "latest_frame": None if latest is None else {
                "pfad": latest.path, "zeitpunkt": latest.taken_at, "serie": latest.series,
                "width": latest.width, "height": latest.height,
            },
            "latest_any_frame": None if newest is None else {
                "pfad": newest.path, "zeitpunkt": newest.taken_at, "serie": newest.series,
                "width": newest.width, "height": newest.height,
            },
        }

    def write_index(self) -> None:
        with self.lock:
            try:
                _write_atomic(self.index_path, json.dumps(self.build_index(), ensure_ascii=False, indent=2))
            except OSError as exc:
                log.error("index.json nicht geschrieben: %s", exc)

    def _link(self, frame: Frame, target: Path) -> None:
        with self.lock:
            part = target.with_name(target.name + ".part")
            part.unlink(missing_ok=True)
            try:
                os.link(self.store.file(frame), part)  # harter Link: keine Kopie, gleiche Platte
            except OSError:
                shutil.copyfile(self.store.file(frame), part)
            os.replace(part, target)

    def update_latest(self, frame: Frame) -> None:
        """latest-any.jpg immer auf dieses Bild setzen, latest.jpg nur bei einem Farbbild."""
        self._link(frame, self.latest_any_path)
        if self.is_color(frame):
            self._link(frame, self.latest_path)

    def refresh(self) -> None:
        """Beim Start: latest.jpg und index.json aus dem Bestand nachziehen."""
        latest = self.store.latest_color(self.min_saturation)
        if latest and self.store.file(latest).is_file():
            self._link(latest, self.latest_path)
        newest = self.store.latest()
        if newest and self.store.file(newest).is_file():
            self._link(newest, self.latest_any_path)
        self.write_index()
