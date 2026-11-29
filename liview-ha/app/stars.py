"""Sterne zaehlen und Sternspuren aus einer Nacht legen.

Gerechnet wird in halber Aufloesung (3840x1080): Das JPEG liefert sie fast
umsonst, das Rauschen der Nachtbilder mittelt sich dabei etwas heraus, und
die Sterne bleiben 1-2 Pixel gross. Geeicht am 25.10.2026 an Bildern der
Duo 3V: klarer Himmel bei Vollmond 38 Sterne, bewoelkt 2-6.
"""

import logging
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from . import render

log = logging.getLogger(__name__)

# Himmel ohne Daecher, Baeume und Berge; Anteile der Bildbreite und -hoehe.
SKY_BOX = (0.04, 0.0, 0.95, 0.36)
# So viel heller als die Umgebung muss ein Punkt sein, um als Stern zu zaehlen.
STAR_CONTRAST = 24
# Sternspuren: Ein Stern zaehlt nur, wenn er im Bild davor in der Naehe schon da war (Rauschen nicht).
CONFIRM_PIXELS = 5
# Klarer Himmel: so dunkel (Median 0..255) und so gleichmaessig (Streuung) muss er sein, siehe measure.
MAX_SKY_BRIGHTNESS = 25
MAX_SKY_STRUCTURE = 8


def _half_gray(path: Path) -> Image.Image:
    with Image.open(path) as image:
        image.draft("L", (image.width // 2, image.height // 2))
        return image.convert("L")


def _star_mask(gray: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    """Geglaettetes Bild und Maske der Punkte, die deutlich heller sind als ihre Umgebung."""
    smooth = gray.filter(ImageFilter.GaussianBlur(0.8))
    background = gray.filter(ImageFilter.BoxBlur(8))
    values = np.asarray(smooth, dtype=np.int16)
    return values, values - np.asarray(background, dtype=np.int16) > STAR_CONTRAST


def measure(path: Path) -> tuple[int, float, float]:
    """Sterne, Himmelshelligkeit (Median) und Wolkenstruktur im Himmelsbereich eines Nachtbilds.

    Struktur ist die Streuung der grob geglaetteten Helligkeit. Geeicht im November 2026:
    klare Naechte 0,4-9, Wolken im Mondlicht und Daemmerung 14-58. In Wolken und in der
    Daemmerung findet die reine Zaehlung sonst hunderte "Sterne".
    """
    gray = _half_gray(path)
    w, h = gray.size
    sky = gray.crop((int(SKY_BOX[0] * w), int(SKY_BOX[1] * h), int(SKY_BOX[2] * w), int(SKY_BOX[3] * h)))
    values, mask = _star_mask(sky)
    peaks = values >= np.asarray(Image.fromarray(values.astype(np.uint8)).filter(ImageFilter.MaxFilter(5)))
    background = np.asarray(sky.filter(ImageFilter.BoxBlur(16)), dtype=np.float32)
    return int((mask & peaks).sum()), float(np.median(background)), float(background.std())


def is_clear(stars: int, brightness: float, structure: float, min_stars: int) -> bool:
    """Klarer Sternenhimmel: genug Sterne bei dunklem, gleichmaessigem Himmel."""
    return stars >= min_stars and brightness <= MAX_SKY_BRIGHTNESS and structure <= MAX_SKY_STRUCTURE


def count(path: Path) -> int:
    """Anzahl der Sterne im Himmelsbereich eines Nachtbilds."""
    return measure(path)[0]


def trails(paths: list[Path], image_target: Path, video_target: Path | None, fps: int, center_fraction: float,
           work_dir: Path, linked: list[bool]) -> dict:
    """Sternspuren einer Nacht als Panoramabild und, wenn video_target, als Video, in dem sie wachsen.

    linked[i] sagt, ob Bild i nah genug am Bild davor liegt, um einen Stern zu bestaetigen.
    Die Landschaft im Bild ist der Mittelwert aller Bilder (rauscharm), im Video das jeweilige Bild.
    """
    layer = None
    total = None
    previous = None
    confirmed_frames = 0
    process = errors = None
    part = None
    crop = None
    try:
        for index, path in enumerate(paths):
            gray = _half_gray(path)
            values, mask = _star_mask(gray)
            if layer is None:
                layer = np.zeros(values.shape, dtype=np.uint8)
                total = np.zeros(values.shape, dtype=np.float64)
                if video_target:
                    width = values.shape[1]
                    crop = render.crop_box(width, values.shape[0], width * min(1.0, max(0.0, center_fraction)))
                    process, errors, part = _start_video(video_target, crop, fps, work_dir)
            if previous is not None and linked[index]:
                near = np.asarray(Image.fromarray(previous.astype(np.uint8) * 255)
                                  .filter(ImageFilter.MaxFilter(2 * CONFIRM_PIXELS + 1))) > 0
                stars = mask & near
                h, w = stars.shape  # gezaehlt nur am Himmel, Lichter im Tal sind immer da
                if stars[int(SKY_BOX[1] * h):int(SKY_BOX[3] * h), int(SKY_BOX[0] * w):int(SKY_BOX[2] * w)].any():
                    confirmed_frames += 1
                np.maximum(layer, np.where(stars, values, 0).astype(np.uint8), out=layer)
            previous = mask
            total += np.asarray(gray, dtype=np.float64)
            if process:
                frame = np.maximum(np.asarray(gray), layer)
                x, y, w, h = crop
                process.stdin.write(np.ascontiguousarray(frame[y:y + h, x:x + w]).tobytes())
        if layer is None:
            raise ValueError("keine Bilder")
        if process:
            process.stdin.close()
            if process.wait() != 0:
                errors.seek(0)
                raise RuntimeError(f"ffmpeg: {errors.read().decode(errors='replace')[-500:]}")
            part.replace(video_target)
    except BaseException:
        if process:
            process.kill()
            process.wait()
            part.unlink(missing_ok=True)
        raise
    finally:
        if errors:
            errors.close()
    landscape = (total / len(paths)).clip(0, 255).astype(np.uint8)
    image_target.parent.mkdir(parents=True, exist_ok=True)
    image_part = image_target.with_name(image_target.stem + ".part.jpg")
    Image.fromarray(np.maximum(landscape, layer)).save(image_part, "JPEG", quality=92)
    image_part.replace(image_target)
    result = {"frames": len(paths), "bestaetigt": confirmed_frames, "bild": image_target.name}
    if video_target:
        result.update(render._result(len(paths), list(crop), len(paths) / fps, video_target, fps))
    return result


def _start_video(target: Path, crop: tuple[int, int, int, int], fps: int, work_dir: Path):
    work_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.stem + ".part.mp4")
    _, _, w, h = crop
    command = [
        render.ffmpeg_binary(), "-y", "-hide_banner", "-loglevel", "error", *render._device_args(),
        "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}", "-framerate", str(fps), "-i", "-",
        "-vf", ",".join(render._upload([*render._TO_TV, render._TAG_TV])), *render._encoder_args(fps), str(part),
    ]
    errors = tempfile.TemporaryFile(dir=work_dir)
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors)
    except OSError:
        errors.close()
        raise
    return process, errors, part
