"""Regelbewertung: wie eindrucksvoll ein Bild auf den ersten Blick ist.

Erste Stufe ohne KI, auf einem verkleinerten Bild (etwa 960x270):

  Farbigkeit    Mass nach Hasler und Suesstrunk (2003), grauer Himmel ~10, Abendrot 40+
  Kontrast      Streuung der Helligkeit
  Warmer Himmel Anteil kraeftig roter, oranger und rosa Toene im oberen Bildteil
  Abzuege       ausgefressene Lichter und abgesoffene Schatten

Die Gewichte sind Startwerte. Groesser heisst schoener, die Skala ist offen.
"""

import numpy as np
from PIL import Image

SKY_SHARE = 0.45


def rate(image: Image.Image) -> float:
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    rg = r - g
    yb = 0.5 * (r + g) - b
    colorfulness = float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    contrast = float(luma.std())

    sky = rgb[: max(1, int(rgb.shape[0] * SKY_SHARE))]
    sr, sg, sb = sky[..., 0], sky[..., 1], sky[..., 2]
    warm = float(np.mean((sr > 110) & (sr - sb > 40) & (sr >= sg)))

    clipped = float(np.mean(luma > 250))
    dark = float(np.mean(luma < 12))
    return round(colorfulness + 0.5 * contrast + 60 * warm - 80 * clipped - 40 * dark, 1)
