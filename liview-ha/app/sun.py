"""Sonnen- und Mondstand, Aufnahmefenster um Auf- und Untergang."""

import logging
import math
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from astral import Observer, moon
from astral.sun import azimuth, elevation, sun
from tzlocal import get_localzone

from . import ha

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Window:
    series: str        # Name der Serie, zugleich Teil des Videonamens
    event: datetime    # Sonnenauf- oder -untergang
    start: datetime
    end: datetime


def local_zone():
    zone = os.environ.get("TZ")
    return ZoneInfo(zone) if zone else get_localzone()


def observer(in_home_assistant: bool) -> Observer | None:
    """Standort aus der HA-Konfiguration, lokal aus LIVIEW_LOCATION="breite,laenge"."""
    if in_home_assistant:
        cfg = ha.core_config()
        return Observer(cfg["latitude"], cfg["longitude"], cfg.get("elevation") or 0)
    raw = os.environ.get("LIVIEW_LOCATION")
    if raw:
        latitude, longitude = (float(part) for part in raw.split(","))
        return Observer(latitude, longitude)
    return None


def events(obs: Observer, day: date) -> dict[str, datetime] | None:
    """Sonnenaufgang, Sonnenhoechststand und Sonnenuntergang in Ortszeit."""
    try:
        times = sun(obs, date=day, tzinfo=local_zone())
    except ValueError as exc:  # Polartag oder -nacht
        log.warning("Keine Sonnenzeiten fuer %s: %s", day, exc)
        return None
    return {"sonnenaufgang": times["sunrise"], "mittag": times["noon"], "sonnenuntergang": times["sunset"]}


def windows(obs: Observer, day: date, minutes_before: int, minutes_after: int,
            sunrise: bool = True, sunset: bool = True) -> list[Window]:
    try:
        times = sun(obs, date=day, tzinfo=local_zone())
    except ValueError as exc:  # Polartag oder -nacht
        log.warning("Keine Sonnenzeiten fuer %s: %s", day, exc)
        return []
    before, after = timedelta(minutes=minutes_before), timedelta(minutes=minutes_after)
    result = []
    if sunrise:
        event = times["sunrise"]
        result.append(Window("sonnenaufgang", event, event - before, event + after))
    if sunset:
        # Beim Untergang liegt das Schoene danach: Fenster gespiegelt.
        event = times["sunset"]
        result.append(Window("sonnenuntergang", event, event - after, event + before))
    return result


def night(obs: Observer, day: date) -> Window | None:
    """Nacht vom Abend dieses Tages bis zum Morgen danach, zwischen den buergerlichen Daemmerungen."""
    try:
        evening = sun(obs, date=day, tzinfo=local_zone())["dusk"]
        morning = sun(obs, date=day + timedelta(days=1), tzinfo=local_zone())["dawn"]
    except ValueError as exc:  # Polartag oder -nacht
        log.warning("Keine Daemmerungszeiten fuer %s: %s", day, exc)
        return None
    return Window("sternspuren", evening, evening, morning)


def panorama_fraction(sun_azimuth: float, camera_azimuth: float, fov: float) -> float:
    """Lage einer Himmelsrichtung im Panorama: 0 = linker Rand, 1 = rechter Rand.

    camera_azimuth ist die Richtung der Bildmitte (0 = Nord, 90 = Ost). Werte
    ausserhalb 0..1 heissen: die Richtung liegt neben dem Bild. Nimmt eine
    gleichmaessige Verteilung der Winkel ueber die Breite an.
    """
    relative = (sun_azimuth - camera_azimuth + 180) % 360 - 180
    return relative / fov + 0.5


def sun_azimuth(obs: Observer, when: datetime) -> float:
    return azimuth(obs, when)


def is_daylight(obs: Observer, when: datetime, min_elevation: float = -6.0) -> bool:
    """Tageslicht inklusive buergerlicher Daemmerung (Sonne hoeher als -6 Grad)."""
    return elevation(obs, when) > min_elevation


# --- Mond ------------------------------------------------------------------

MOON_SERIES = ("mondaufgang", "monduntergang")
# astral zaehlt die Mondphase von 0 bis 28: 0 Neumond, 14 Vollmond.
_LUNATION = 28.0


def moon_illumination(day: date) -> float:
    """Beleuchteter Anteil der Mondscheibe (0..1) an diesem Tag."""
    return (1 - math.cos(2 * math.pi * moon.phase(day) / _LUNATION)) / 2


def moon_azimuth(obs: Observer, when: datetime) -> float:
    # astral.moon rechnet mit der Uhrzeit, wie sie dasteht, ohne Zeitzone: also UTC uebergeben.
    return moon.azimuth(obs, when.astimezone(timezone.utc).replace(tzinfo=None))


def moon_windows(obs: Observer, day: date, minutes_before: int, minutes_after: int,
                 min_illumination: float = 0.0) -> list[Window]:
    """Fenster um Mondauf- und -untergang dieses Tages, nur bei genug beleuchtetem Mond.

    Wie bei der Sonne liegt beim Untergang das Schoene davor: Fenster gespiegelt.
    An manchen Tagen geht der Mond nicht auf oder nicht unter, dann fehlt das Fenster.
    """
    if moon_illumination(day) < min_illumination:
        return []
    before, after = timedelta(minutes=minutes_before), timedelta(minutes=minutes_after)
    result = []
    for series, find in zip(MOON_SERIES, (moon.moonrise, moon.moonset)):
        try:
            event = find(obs, day, tzinfo=local_zone())
        except ValueError:
            event = None
        if event is None:
            continue
        if series == "mondaufgang":
            result.append(Window(series, event, event - before, event + after))
        else:
            result.append(Window(series, event, event - after, event + before))
    return result


def moon_visible_middle(window: Window) -> datetime:
    """Mitte der Zeit, in der der Mond ueber dem Horizont steht; dorthin kommt der Ausschnitt."""
    if window.series == "mondaufgang":
        return window.event + (window.end - window.event) / 2
    return window.event - (window.event - window.start) / 2
