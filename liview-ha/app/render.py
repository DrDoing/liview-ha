"""Videos aus Bildserien rendern.

Zeitraffer: 16:9-Ausschnitt aus dem Panorama in voller Hoehe. Bei 7680x2160
sind das genau 3840x2160, also 4K ohne Skalierung. Wo der Ausschnitt sitzt,
bestimmt entweder eine feste Position (0..100 %) oder die Automatik, die die
hellste Stelle am Himmel sucht. Motive geben ein eigenes Rechteck vor; ist es
kleiner als 4K, wird es hochskaliert.

Alle Videos kommen mit denselben Kodierparametern heraus (format_id), damit der
TV-Sender sie ohne Umwandlung aneinanderhaengen kann.
"""

import logging
import math
import os
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)

OUTPUT_SIZE = (3840, 2160)
MIN_FRAMES = 30
# Obergrenze fuer WLAN-Wiedergabe; der TV-Sender haengt Videos per -c copy zu HLS
# aneinander und braucht dafuer eine feste GOP von 2 s.
MAX_BITRATE = "25M"
BUFFER_SIZE = "25M"  # 1 s Puffer: auch 2-s-HLS-Segmente bleiben nahe an der Obergrenze
GOP_SECONDS = 2
# Bei jeder Aenderung an den Kodierparametern hochzaehlen: Videos mit
# unterschiedlicher Kennung lassen sich nicht ohne Umwandlung aneinanderhaengen.
FORMAT_REVISION = 1
# Tagesbilder: Standzeit je Bild, Rest ist Ueberblendung zum naechsten.
DAILY_MIN_SECONDS = 0.25
DAILY_MAX_SECONDS = 2.0
# Zeitlupe: laenger als so lange steht kein Einzelbild, sonst wird es zur Diashow.
SLOW_MAX_SECONDS = 1.0
# Kamerafahrt: so lange steht das Bild am Anfang und am Ende still.
PAN_HOLD_SECONDS = 1.0


def format_id(fps: int) -> str:
    gop = GOP_SECONDS * fps
    return (f"h264-high51-{OUTPUT_SIZE[0]}x{OUTPUT_SIZE[1]}p{fps}-tv709-gop{gop}"
            f"-max{MAX_BITRATE.lower()}-v{FORMAT_REVISION}")
# Fuer die Automatik reicht jedes n-te Bild, verkleinert auf ein Achtel.
AUTO_SAMPLE_STEP = 10
AUTO_SKY_SHARE = 0.6


def crop_box(width: int, height: int, center_x: float) -> tuple[int, int, int, int]:
    """16:9-Ausschnitt in voller Hoehe, mittig auf center_x (Pixel), am Rand begrenzt."""
    crop_w = min(width, round(height * OUTPUT_SIZE[0] / OUTPUT_SIZE[1]))
    crop_h = height if crop_w < width else round(width * OUTPUT_SIZE[1] / OUTPUT_SIZE[0])
    x = int(round(center_x - crop_w / 2))
    x = max(0, min(width - crop_w, x))
    return x, 0, crop_w - crop_w % 2, crop_h - crop_h % 2


def fit_box(box: tuple[float, float, float, float], width: int, height: int) -> tuple[int, int, int, int]:
    """Rechteck aus einem Motiv ins Bild schieben, bei Bedarf verkleinern; gerade Masse."""
    x, y, w, h = box
    scale = min(1.0, width / w, height / h)
    w, h = int(w * scale) // 2 * 2, int(h * scale) // 2 * 2
    x = int(max(0, min(width - w, x)))
    y = int(max(0, min(height - h, y)))
    return x, y, w, h


def brightest_column(paths: list[Path]) -> float | None:
    """Mittlere Spalte (in Pixeln des Originals) der hellsten Himmelsstelle.

    Je Bild das Helligkeitsprofil ueber die Breite im oberen Bildteil, geteilt durch
    die mittlere Helligkeit, damit dunkle und helle Bilder gleich zaehlen.
    """
    profile = None
    scale = 1.0
    for path in paths[::AUTO_SAMPLE_STEP] or paths:
        with Image.open(path) as image:
            width = image.width
            image.draft("L", (image.width // 8, image.height // 8))
            gray = np.asarray(image.convert("L"), dtype=np.float32)
        scale = width / gray.shape[1]
        sky = gray[: max(1, int(gray.shape[0] * AUTO_SKY_SHARE))]
        columns = sky.mean(axis=0)
        mean = columns.mean()
        if mean < 1:
            continue
        columns /= mean
        profile = columns if profile is None else profile + columns
    if profile is None:
        return None
    window = max(3, len(profile) // 24)
    smooth = np.convolve(profile, np.ones(window) / window, mode="same")
    return (float(np.argmax(smooth)) + 0.5) * scale


def ffmpeg_binary() -> str:
    return os.environ.get("LIVIEW_FFMPEG", "ffmpeg")


# JPEG ist voller Farbbereich mit BT.601-Matrix; Fernseher erwarten TV-Bereich und BT.709.
_TO_TV = [
    f"scale={OUTPUT_SIZE[0]}:{OUTPUT_SIZE[1]}:flags=lanczos"
    ":in_range=pc:out_range=tv:in_color_matrix=bt601:out_color_matrix=bt709",
    "format=yuv420p",
]
# setsar=1: Rohbilder und der framerate-Filter bringen kein Seitenverhaeltnis mit.
_TAG_TV = "setsar=1,setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709"


# --- Kodierer: CPU (libx264) oder Grafikeinheit (VAAPI, h264_vaapi) -----------------------
# Beide liefern dasselbe Format (format_id): H.264 High 5.1, 4K, feste GOP, TV-Bereich, BT.709,
# hoechstens MAX_BITRATE. Die Grafikeinheit braucht eine feste Zielbitrate statt CRF.
VAAPI_DEVICE = "/dev/dri/renderD128"
VAAPI_BITRATE = 12            # Mbit/s, Option vaapi_bitrate; geeicht 29.11.: 20M gab 3x die Groesse von libx264
ENCODERS = ("cpu", "vaapi")
_encoder = "cpu"


def set_encoder(name: str, vaapi_bitrate: int | None = None) -> None:
    global _encoder, VAAPI_BITRATE
    _encoder = name if name in ENCODERS else "cpu"
    if vaapi_bitrate:
        VAAPI_BITRATE = max(2, min(25, int(vaapi_bitrate)))


def active_encoder() -> str:
    return _encoder


def _device_args(encoder: str | None = None) -> list[str]:
    """Globale Optionen vor dem Eingang: das Geraet der Grafikeinheit."""
    return ["-vaapi_device", VAAPI_DEVICE] if (encoder or _encoder) == "vaapi" else []


def _upload(filters: list[str], encoder: str | None = None) -> list[str]:
    """Am Ende der Filterkette die Bilder in den Speicher der Grafikeinheit laden."""
    return [*filters, "format=nv12", "hwupload"] if (encoder or _encoder) == "vaapi" else filters


def _encoder_args(fps: int, encoder: str | None = None) -> list[str]:
    gop = str(GOP_SECONDS * fps)
    tags = ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-movflags", "+faststart"]
    if (encoder or _encoder) == "vaapi":
        # Jedes I-Bild ist ein IDR-Bild (idr_interval 0), also feste GOP wie bei libx264.
        return ["-c:v", "h264_vaapi", "-rc_mode", "VBR", "-b:v", f"{VAAPI_BITRATE}M",
                "-maxrate", MAX_BITRATE, "-bufsize", BUFFER_SIZE, "-g", gop,
                "-profile:v", "high", "-level", "5.1", *tags]
    return [
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-maxrate", MAX_BITRATE, "-bufsize", BUFFER_SIZE,
        "-g", gop, "-keyint_min", gop, "-sc_threshold", "0",
        "-profile:v", "high", "-level", "5.1", *tags,
    ]


def check_vaapi() -> str | None:
    """Kurzer Probelauf auf der Grafikeinheit; None wenn sie kodiert, sonst der Fehler."""
    command = [ffmpeg_binary(), "-hide_banner", "-loglevel", "error", *_device_args("vaapi"),
               "-f", "lavfi", "-i", f"testsrc2=size={OUTPUT_SIZE[0]}x{OUTPUT_SIZE[1]}:rate=30", "-t", "1",
               "-vf", ",".join(_upload(["format=yuv420p"], "vaapi")), *_encoder_args(30, "vaapi")[:-2],
               "-f", "null", "-"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    if result.returncode != 0:
        return result.stderr.decode(errors="replace").strip()[-300:] or f"ffmpeg Fehler {result.returncode}"
    return None


def _result(frames: int, crop: list, seconds: float, target: Path, fps: int, encoder: str | None = None) -> dict:
    return {"frames": frames, "crop": crop, "seconds": round(seconds, 1),
            "bytes": target.stat().st_size, "width": OUTPUT_SIZE[0], "height": OUTPUT_SIZE[1], "fps": fps,
            "codec": "h264", "format": format_id(fps), "encoder": encoder or _encoder}


def _encode_sequence(paths: list[Path], target: Path, input_rate: str, filters: list[str], fps: int,
                     work_dir: Path) -> None:
    """Bildfolge ueber durchnummerierte harte Links an ffmpeg geben."""
    work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work_dir) as temp:
        for index, path in enumerate(paths):
            link = Path(temp) / f"{index:06d}.jpg"
            try:
                os.link(path, link)
            except OSError:
                shutil.copyfile(path, link)
        part = target.with_name(target.stem + ".part.mp4")
        target.parent.mkdir(parents=True, exist_ok=True)
        command = [
            ffmpeg_binary(), "-y", "-hide_banner", "-loglevel", "error", *_device_args(),
            "-framerate", input_rate, "-i", str(Path(temp) / "%06d.jpg"),
            "-vf", ",".join(_upload(filters)), "-r", str(fps), *_encoder_args(fps), str(part),
        ]
        result = subprocess.run(command, capture_output=True, check=False)
        if result.returncode != 0:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"ffmpeg: {result.stderr.decode(errors='replace')[-500:]}")
        part.replace(target)


def timelapse(paths: list[Path], target: Path, fps: int, position: str, work_dir: Path,
              center_fraction: float | None = None,
              box: tuple[int, int, int, int] | None = None, min_seconds: float = 0,
              grayscale: bool = False) -> dict:
    """Rendert die Bilder in Reihenfolge als H.264-Video in 3840x2160.

    position: "auto" oder 0..100 (Prozent von links). center_fraction (0..1 der
    Breite) setzt die Mitte des Ausschnitts direkt, z.B. aus der Sonnenrichtung;
    der Ausschnitt bleibt dabei im Bild. box (x, y, breite, hoehe) gibt ein
    festes Rechteck vor und hat Vorrang vor beidem.

    min_seconds > 0 schaltet die Zeitlupe ein: Waere das Video kuerzer, laufen die
    Bilder langsamer und blenden fliessend ineinander (hoechstens 1 s je Bild).

    grayscale entfaerbt alle Bilder; das Videoformat bleibt dasselbe.
    """
    if len(paths) < MIN_FRAMES:
        raise ValueError(f"nur {len(paths)} Bilder, mindestens {MIN_FRAMES} noetig")
    with Image.open(paths[0]) as first:
        width, height = first.size

    if box is not None:
        x, y, crop_w, crop_h = fit_box(box, width, height)
    else:
        center = None
        if center_fraction is not None:
            center = width * min(1.0, max(0.0, center_fraction))
        elif position == "auto":
            center = brightest_column(paths)
            log.info("Automatik: hellste Stelle bei x=%s von %d", None if center is None else round(center), width)
        if center is None:
            percent = 50.0 if position == "auto" else float(position)
            crop_w = min(width, round(height * 16 / 9))
            center = crop_w / 2 + (width - crop_w) * percent / 100
        x, y, crop_w, crop_h = crop_box(width, height, center)

    input_rate, seconds, slow = str(fps), len(paths) / fps, []
    if min_seconds and seconds < min_seconds:
        per_image = min(SLOW_MAX_SECONDS, min_seconds / len(paths))
        rate = Fraction(1 / per_image).limit_denominator(1000)
        input_rate, seconds = f"{rate.numerator}/{rate.denominator}", len(paths) / float(rate)
        # Jedes Ausgabebild ist eine Mischung der beiden Nachbarbilder: fliessend statt ruckelnd.
        slow = [f"framerate=fps={fps}:interp_start=0:interp_end=255:scene=100"]
        log.info("Zeitlupe: %d Bilder mit %.2f Bildern/s auf %.1f s gestreckt", len(paths), float(rate), seconds)
    gray = ["hue=s=0"] if grayscale else []
    filters = [f"crop={crop_w}:{crop_h}:{x}:{y}", "deflicker=size=10:mode=pm", *gray, *_TO_TV, *slow, _TAG_TV]
    _encode_sequence(paths, target, input_rate, filters, fps, work_dir)
    return _result(len(paths), [x, y, crop_w, crop_h], seconds, target, fps)


def daily(paths: list[Path], target: Path, fps: int, box: tuple[int, int, int, int], total_seconds: float,
          work_dir: Path) -> dict:
    """Ein Bild pro Tag, jedes steht kurz und blendet weich ins naechste ueber.

    Die Standzeit richtet sich nach total_seconds, bleibt aber zwischen 0,25 und 2 s:
    wenige Tage werden nicht endlos lang, ein Jahr nicht zum Flimmern.
    """
    if len(paths) < 2:
        raise ValueError(f"nur {len(paths)} Tagesbild(er), mindestens 2 noetig")
    with Image.open(paths[0]) as first:
        width, height = first.size
    x, y, crop_w, crop_h = fit_box(box, width, height)
    per_image = min(DAILY_MAX_SECONDS, max(DAILY_MIN_SECONDS, total_seconds / len(paths)))
    rate = Fraction(1 / per_image).limit_denominator(100)
    # framerate blendet zwischen zwei Bildern; ausserhalb 64..192 von 256 steht das Bild.
    # scene=100 schaltet die Schnitterkennung ab, sonst gaebe es zwischen Tagen harte Spruenge.
    filters = [f"crop={crop_w}:{crop_h}:{x}:{y}", "deflicker=size=5:mode=pm", *_TO_TV,
               f"framerate=fps={fps}:interp_start=64:interp_end=192:scene=100", _TAG_TV]
    _encode_sequence(paths, target, f"{rate.numerator}/{rate.denominator}", filters, fps, work_dir)
    return _result(len(paths), [x, y, crop_w, crop_h], len(paths) * per_image, target, fps)


def _ease(t: float) -> float:
    """Sanft anfahren und abbremsen."""
    return 0.5 - 0.5 * math.cos(math.pi * t)


def pan(path: Path, target: Path, fps: int, start: tuple[int, int, int, int], end: tuple[int, int, int, int],
        seconds: float, work_dir: Path, encoder: str | None = None) -> dict:
    """Kamerafahrt ueber ein Einzelbild vom Rechteck start zum Rechteck end.

    Die Bilder entstehen hier mit Subpixel-Genauigkeit (PIL resize mit box) und
    gehen roh an ffmpeg; der zoompan-Filter von ffmpeg rundet auf ganze Pixel
    und ruckelt bei langsamen Fahrten.
    """
    with Image.open(path) as image:
        image = image.convert("RGB")
    width, height = image.size
    start_box, end_box = fit_box(start, width, height), fit_box(end, width, height)
    total = max(2, round(seconds * fps))
    hold = min(total // 3, round(PAN_HOLD_SECONDS * fps))
    moving = total - 2 * hold

    def frame_box(index: int) -> tuple[float, float, float, float]:
        t = _ease(min(1.0, max(0.0, (index - hold) / max(1, moving - 1))))
        # Breite geometrisch, damit ein Zoom gleichmaessig wirkt; Mitte linear.
        w = start_box[2] * (end_box[2] / start_box[2]) ** t
        h = w * OUTPUT_SIZE[1] / OUTPUT_SIZE[0]
        cx = (start_box[0] + start_box[2] / 2) * (1 - t) + (end_box[0] + end_box[2] / 2) * t
        cy = (start_box[1] + start_box[3] / 2) * (1 - t) + (end_box[1] + end_box[3] / 2) * t
        x0 = min(width - w, max(0.0, cx - w / 2))
        y0 = min(height - h, max(0.0, cy - h / 2))
        return x0, y0, x0 + w, y0 + h

    work_dir.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.stem + ".part.mp4")
    target.parent.mkdir(parents=True, exist_ok=True)
    filters = ["scale=in_range=pc:out_range=tv:out_color_matrix=bt709", "format=yuv420p", _TAG_TV]
    command = [
        ffmpeg_binary(), "-y", "-hide_banner", "-loglevel", "error", *_device_args(encoder),
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{OUTPUT_SIZE[0]}x{OUTPUT_SIZE[1]}",
        "-framerate", str(fps), "-i", "-",
        "-vf", ",".join(_upload(filters, encoder)), *_encoder_args(fps, encoder), str(part),
    ]
    with tempfile.TemporaryFile(dir=work_dir) as errors:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors)
        try:
            for index in range(total):
                frame = image.resize(OUTPUT_SIZE, Image.Resampling.BICUBIC, box=frame_box(index))
                process.stdin.write(frame.tobytes())
            process.stdin.close()
        except BrokenPipeError:
            pass
        returncode = process.wait()
        if returncode != 0:
            part.unlink(missing_ok=True)
            errors.seek(0)
            raise RuntimeError(f"ffmpeg: {errors.read().decode(errors='replace')[-500:]}")
    part.replace(target)
    return _result(total, [list(start_box), list(end_box)], total / fps, target, fps, encoder)
