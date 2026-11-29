"""Optionen des Add-ons laden.

Unter HAOS schreibt der Supervisor sie nach /data/options.json. Lokal zeigt
LIVIEW_OPTIONS auf eine eigene JSON-Datei (Vorlage: dev-options.example.json).
"""

import json
import os
from dataclasses import dataclass
from datetime import time
from pathlib import Path

from .motive import Motiv, parse as parse_motive

OPTIONS_PATH = Path(os.environ.get("LIVIEW_OPTIONS", "/data/options.json"))


def version() -> str:
    """Version aus dem Image (BUILD_VERSION), lokal aus config.yaml neben app/."""
    if os.environ.get("LIVIEW_VERSION"):
        return os.environ["LIVIEW_VERSION"]
    manifest = Path(__file__).parent.parent / "config.yaml"
    try:
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "?"


@dataclass(frozen=True)
class Options:
    camera_host: str
    camera_protocol: str
    camera_username: str
    camera_password: str
    camera_channel: int
    storage_path: Path
    capture_interval_seconds: int
    capture_from: time
    capture_until: time
    interval_daylight_only: bool
    sun_interval_seconds: int
    sun_minutes_before: int
    sun_minutes_after: int
    sunrise_enabled: bool
    sunset_enabled: bool
    sunrise_position: str
    sunset_position: str
    camera_azimuth: int
    camera_fov: int
    video_fps: int
    log_level: str
    motive: tuple[Motiv, ...] = ()
    motive_problems: tuple[str, ...] = ()
    # Mondauf- und -untergang, nur um Vollmond
    moon_enabled: bool = True
    moon_min_illumination: int = 90   # Prozent der Mondscheibe
    moon_interval_seconds: int = 10
    moon_minutes_before: int = 10
    moon_minutes_after: int = 90
    moon_grayscale: bool = True
    # Nacht: Sternwache und Sternspuren
    night_enabled: bool = True
    night_interval_seconds: int = 300        # Abstand bei bewoelktem Himmel
    night_clear_interval_seconds: int = 30   # Abstand bei klarem Himmel
    night_min_stars: int = 15                # ab so vielen Sternen gilt der Himmel als klar
    # Aufraeumen der Rohbilder, siehe aufraeumen.py: aus | probe (nur auflisten) | an (loeschen)
    aufraeumen: str = "probe"
    aufraeumen_tage: int = 14                # Rohbilder bleiben mindestens so viele Tage
    # Kodierer der Videos: cpu (libx264) oder vaapi (Grafikeinheit, siehe render.py)
    encoder: str = "cpu"
    vaapi_bitrate: int = 12                  # Zielbitrate der Grafikeinheit in Mbit/s (hoechstens 25)

    @property
    def in_home_assistant(self) -> bool:
        return "SUPERVISOR_TOKEN" in os.environ


def _parse_time(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def load(path: Path = OPTIONS_PATH) -> Options:
    raw = json.loads(path.read_text(encoding="utf-8"))
    motifs, problems = parse_motive(raw.get("motive", []))
    storage = Path(raw.get("storage_path", "/media/liview"))
    return Options(
        camera_host=raw["camera_host"].strip(),
        camera_protocol=raw.get("camera_protocol", "http"),
        camera_username=raw["camera_username"],
        camera_password=raw["camera_password"],
        camera_channel=int(raw.get("camera_channel", 0)),
        storage_path=storage,
        capture_interval_seconds=int(raw.get("capture_interval_seconds", 60)),
        capture_from=_parse_time(raw.get("capture_from", "00:00")),
        capture_until=_parse_time(raw.get("capture_until", "23:59")),
        interval_daylight_only=bool(raw.get("interval_daylight_only", True)),
        sun_interval_seconds=int(raw.get("sun_interval_seconds", 5)),
        sun_minutes_before=int(raw.get("sun_minutes_before", 40)),
        sun_minutes_after=int(raw.get("sun_minutes_after", 30)),
        sunrise_enabled=bool(raw.get("sunrise_enabled", True)),
        sunset_enabled=bool(raw.get("sunset_enabled", True)),
        sunrise_position=str(raw.get("sunrise_position", "sonne")).strip().lower(),
        sunset_position=str(raw.get("sunset_position", "sonne")).strip().lower(),
        camera_azimuth=int(raw.get("camera_azimuth", 0)),
        camera_fov=int(raw.get("camera_fov", 180)),
        video_fps=int(raw.get("video_fps", 30)),
        log_level=raw.get("log_level", "info"),
        motive=motifs,
        motive_problems=tuple(problems),
        moon_enabled=bool(raw.get("moon_enabled", True)),
        moon_min_illumination=int(raw.get("moon_min_illumination", 90)),
        moon_interval_seconds=int(raw.get("moon_interval_seconds", 10)),
        moon_minutes_before=int(raw.get("moon_minutes_before", 10)),
        moon_minutes_after=int(raw.get("moon_minutes_after", 90)),
        moon_grayscale=bool(raw.get("moon_grayscale", True)),
        night_enabled=bool(raw.get("night_enabled", True)),
        night_interval_seconds=int(raw.get("night_interval_seconds", 300)),
        night_clear_interval_seconds=int(raw.get("night_clear_interval_seconds", 30)),
        night_min_stars=int(raw.get("night_min_stars", 15)),
        aufraeumen=str(raw.get("aufraeumen", "probe")).strip().lower(),
        aufraeumen_tage=max(7, int(raw.get("aufraeumen_tage", 14))),
        encoder=str(raw.get("encoder", "cpu")).strip().lower(),
        vaapi_bitrate=max(2, min(25, int(raw.get("vaapi_bitrate", 12)))),
    )
