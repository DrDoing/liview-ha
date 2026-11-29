"""Motive: frei konfigurierbare Ausschnitte mit eigenem Zeitplan.

Ein Motiv ist ein 16:9-Rechteck im Panorama (x, y und breite in Pixeln des
Originals, die Hoehe folgt aus 16:9) und eine von drei Arten:

  zeitraffer  Bilder zwischen von und bis im Abstand intervall, Video nach bis;
              zeitlupe streckt zu kurze Videos auf diese Mindestlaenge
  tagesbild   ein Bild pro Tag zum Zeitpunkt von, Video aus den letzten tage Tagen
  schwenk     das schoenste Bild zwischen von und bis als Kamerafahrt vom Rechteck
              zum Zielrechteck (ziel_x, ziel_y, ziel_breite), dauer Sekunden lang

Zeiten sind "HH:MM" oder relativ zur Sonne: "sonnenaufgang+30",
"sonnenuntergang-15", "mittag" (Sonnenhoechststand), Abstand in Minuten.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from astral import Observer

from . import sun

KINDS = ("zeitraffer", "tagesbild", "schwenk")
# Serien, die liview selbst belegt; ein Motiv darf nicht so heissen.
RESERVED = {"intervall", "manuell", "sonnenaufgang", "sonnenuntergang"}
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
TIME = re.compile(r"^(?:(\d{2}):(\d{2})|(sonnenaufgang|sonnenuntergang|mittag)([+-]\d{1,3})?)$")
MIN_WIDTH = 320


@dataclass(frozen=True)
class Motiv:
    name: str
    typ: str
    x: int
    y: int
    breite: int
    von: str
    bis: str | None = None
    ziel_x: int | None = None
    ziel_y: int | None = None
    ziel_breite: int | None = None
    intervall: int = 10
    tage: int = 30
    dauer: int = 15
    zeitlupe: int = 0  # zeitraffer: Mindestlaenge in Sekunden, 0 = aus
    aktiv: bool = True

    @property
    def box(self) -> tuple[int, int, int, int]:
        return _box(self.x, self.y, self.breite)

    @property
    def target_box(self) -> tuple[int, int, int, int]:
        return _box(self.x if self.ziel_x is None else self.ziel_x,
                    self.y if self.ziel_y is None else self.ziel_y,
                    self.breite if self.ziel_breite is None else self.ziel_breite)


def _box(x: int, y: int, width: int) -> tuple[int, int, int, int]:
    return x, y, width, round(width * 9 / 16)


def resolve(expression: str, day: date, obs: Observer | None) -> datetime | None:
    """Zeitausdruck fuer einen Tag in Ortszeit; None, wenn die Sonnenzeit fehlt."""
    hours, minutes, event, offset = TIME.match(expression.strip().lower()).groups()
    if hours is not None:
        return datetime.combine(day, time(int(hours), int(minutes)), tzinfo=sun.local_zone())
    if obs is None:
        return None
    times = sun.events(obs, day)
    if not times:
        return None
    return times[event] + timedelta(minutes=int(offset or 0))


def parse(raw: list) -> tuple[tuple[Motiv, ...], list[str]]:
    """Motive aus den Optionen; fehlerhafte Eintraege werden mit Grund uebersprungen."""
    result, problems, names = [], [], set()
    for index, entry in enumerate(raw or [], start=1):
        label = f"Motiv {index} ({entry.get('name', '?')})"
        try:
            item = Motiv(
                name=str(entry["name"]).strip().lower(),
                typ=str(entry["typ"]).strip().lower(),
                x=int(entry.get("x", 0)), y=int(entry.get("y", 0)), breite=int(entry["breite"]),
                von=str(entry["von"]).strip().lower(),
                bis=str(entry["bis"]).strip().lower() if entry.get("bis") else None,
                ziel_x=_optional_int(entry, "ziel_x"), ziel_y=_optional_int(entry, "ziel_y"),
                ziel_breite=_optional_int(entry, "ziel_breite"),
                intervall=int(entry.get("intervall", 10)), tage=int(entry.get("tage", 30)),
                dauer=int(entry.get("dauer", 15)), zeitlupe=int(entry.get("zeitlupe", 0)),
                aktiv=bool(entry.get("aktiv", True)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            problems.append(f"{label}: Angabe fehlt oder ist ungueltig ({exc})")
            continue
        reason = _check(item, names)
        if reason:
            problems.append(f"{label}: {reason}")
            continue
        names.add(item.name)
        result.append(item)
    return tuple(result), problems


def _optional_int(entry: dict, key: str) -> int | None:
    value = entry.get(key)
    return None if value is None or value == "" else int(value)


def _check(item: Motiv, names: set[str]) -> str | None:
    if not NAME.match(item.name):
        return "name nur aus a-z, 0-9 und -"
    if item.name in RESERVED:
        return f"name {item.name} ist vergeben"
    if item.name in names:
        return "name doppelt"
    if item.typ not in KINDS:
        return f"typ muss {', '.join(KINDS)} sein"
    if min(item.breite, item.ziel_breite or item.breite) < MIN_WIDTH:
        return f"breite mindestens {MIN_WIDTH}"
    for key in ("von", "bis"):
        value = getattr(item, key)
        if value is not None and not TIME.match(value):
            return f"{key} '{value}' ist keine Zeit (HH:MM, sonnenaufgang+N, sonnenuntergang-N, mittag)"
    if item.typ in ("zeitraffer", "schwenk") and item.bis is None:
        return f"{item.typ} braucht bis"
    if item.intervall < 2:
        return "intervall mindestens 2 s"
    return None
