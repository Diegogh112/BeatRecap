"""Generación de frames con Pillow/numpy: cover-fit, texto, transiciones,
etiquetas de mes (Great Vibes), filtro cálido."""
import math
import numpy as np
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter

from . import config

# Carpeta de fuentes incluidas en el proyecto
_FONTS_DIR = Path(__file__).resolve().parent / "fonts"


# ---------------------------------------------------------------------------
# Cover fit
# ---------------------------------------------------------------------------

def cover_fit(
    img: Image.Image,
    target_w: int,
    target_h: int,
    crop_x: float = 0.5,
    crop_y: float = 0.5,
) -> Image.Image:
    img = img.convert("RGB")
    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    img = img.resize((new_w, new_h), Image.LANCZOS)
    max_left = new_w - target_w
    max_top  = new_h - target_h
    left = int(round(max(0, min(max_left, max_left * crop_x))))
    top  = int(round(max(0, min(max_top,  max_top  * crop_y))))
    return img.crop((left, top, left + target_w, top + target_h))


# ---------------------------------------------------------------------------
# Font loaders
# ---------------------------------------------------------------------------

def _ease_out_cubic(p: float) -> float:
    return 1 - (1 - p) ** 3


def _hex_to_rgb(hex_color: str) -> tuple:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _load_font(font_name: str, size: int) -> ImageFont.ImageFont:
    """Carga una fuente del sistema o de config.FONTS_DIR. Fallback al default."""
    candidates = []
    if font_name:
        candidates.append(config.FONTS_DIR / font_name)
        mapped = config.FONT_MAP.get(font_name)
        if mapped:
            candidates.append(config.FONTS_DIR / mapped)
            candidates.append(mapped)
        candidates.append(font_name)
    candidates += [
        config.FONTS_DIR / config.FONT_MAP[config.DEFAULT_FONT],
        config.FONT_MAP[config.DEFAULT_FONT],
        "arialbd.ttf",
        "arial.ttf",
        "DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for c in candidates:
        try:
            return ImageFont.truetype(str(c), size)
        except Exception:
            continue
    return ImageFont.load_default()


def _load_great_vibes(size: int) -> ImageFont.ImageFont:
    """Carga Great Vibes desde backend/fonts/. Fallback a _load_font si no existe."""
    path = _FONTS_DIR / "GreatVibes-Regular.ttf"
    try:
        return ImageFont.truetype(str(path), size)
    except Exception:
        return _load_font(None, size)


# ---------------------------------------------------------------------------
# Texto animado (intro)
# ---------------------------------------------------------------------------

def make_text_frame(title, subtitle, color_hex, font_name, w, h, progress):
    base  = Image.new("RGB", (w, h), (0, 0, 0))
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw  = ImageDraw.Draw(layer)
    rgb   = _hex_to_rgb(color_hex or "#FFFFFF")
    p     = max(0.0, min(1.0, progress))

    title_size = int(w * 0.095)
    title_font = _load_font(font_name or config.DEFAULT_FONT, title_size)
    tbbox = draw.textbbox((0, 0), title, font=title_font)
    tw, th = tbbox[2] - tbbox[0], tbbox[3] - tbbox[1]

    alpha = int(255 * min(1.0, p / 0.5))
    slide = int((1 - _ease_out_cubic(min(1.0, p / 0.7))) * h * 0.06)
    ty = h // 2 - th // 2 - slide - tbbox[1]
    tx = w // 2 - tw // 2 - tbbox[0]
    draw.text((tx, ty), title, font=title_font, fill=(*rgb, alpha))

    if subtitle:
        sub_font = _load_font(None, int(w * 0.045))
        sbbox = draw.textbbox((0, 0), subtitle, font=sub_font)
        sw = sbbox[2] - sbbox[0]
        sy = ty + th + tbbox[1] + int(h * 0.04)
        sx = w // 2 - sw // 2 - sbbox[0]
        sub_alpha = int(255 * min(1.0, max(0.0, (p - 0.25) / 0.5)))
        draw.text((sx, sy), subtitle, font=sub_font, fill=(*rgb, sub_alpha))

    return Image.alpha_composite(base.convert("RGBA"), layer).convert("RGB")


# ---------------------------------------------------------------------------
# Transiciones
# ---------------------------------------------------------------------------

def apply_flash(img, intensity):
    intensity = max(0.0, min(1.0, intensity))
    if intensity <= 0:
        return img
    arr = np.asarray(img.convert("RGB")).astype(np.float32)
    arr = arr + (255.0 - arr) * intensity
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")


def apply_zoom(img, factor):
    factor = max(1.0, factor)
    if factor <= 1.0 + 1e-3:
        return img
    w, h = img.size
    new_w = max(1, int(round(w * factor)))
    new_h = max(1, int(round(h * factor)))
    resized = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - w) // 2
    top  = (new_h - h) // 2
    return resized.crop((left, top, left + w, top + h))


# ---------------------------------------------------------------------------
# Etiqueta de mes  (Great Vibes · blanco con brillo dorado)
# ---------------------------------------------------------------------------

_MONTH_LAYER_CACHE: dict = {}
_VIGNETTE_CACHE:    dict = {}

_GOLD = (232, 184, 74)   # #E8B84A


def _blend_layer(base_np, layer, cx, cy, scale=1.0, alpha=1.0):
    """Composita una capa RGBA float (0..1) centrada en (cx, cy) sobre base_np."""
    if alpha <= 0.01:
        return
    if abs(scale - 1.0) > 1e-3:
        lh, lw = layer.shape[:2]
        nw, nh = max(1, int(lw * scale)), max(1, int(lh * scale))
        im = Image.fromarray((layer * 255).astype(np.uint8), "RGBA").resize(
            (nw, nh), Image.BILINEAR)
        layer = np.asarray(im, dtype=np.float32) / 255.0
    H, W = base_np.shape[:2]
    lh, lw = layer.shape[:2]
    x0 = int(round(cx - lw / 2));  y0 = int(round(cy - lh / 2))
    sx0 = max(0, -x0);             sy0 = max(0, -y0)
    dx0 = max(0, x0);              dy0 = max(0, y0)
    dx1 = min(W, x0 + lw);        dy1 = min(H, y0 + lh)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sub = layer[sy0:sy0 + (dy1 - dy0), sx0:sx0 + (dx1 - dx0)]
    a   = sub[:, :, 3:4] * alpha
    reg = base_np[dy0:dy1, dx0:dx1]
    base_np[dy0:dy1, dx0:dx1] = reg * (1 - a) + sub[:, :, :3] * 255.0 * a


def _month_layer(label: str, w: int) -> np.ndarray:
    """
    Crea la capa RGBA del nombre del mes con Great Vibes, blanco + brillo dorado.

    Orden de capas:
      1. Sombra oscura difusa (legibilidad sobre fotos claras)
      2. Brillo dorado (GaussianBlur sobre el texto en oro)
      3. Texto blanco
    Sin barrita decorativa.
    """
    key = (label, w)
    if key in _MONTH_LAYER_CACHE:
        return _MONTH_LAYER_CACHE[key]

    # Tamaño inicial: 20% del ancho; reducir si no entra
    size = int(w * 0.20)
    font = _load_great_vibes(size)
    while size > 12:
        bb = font.getbbox(label)
        if (bb[2] - bb[0]) <= w * 0.86:
            break
        size = int(size * 0.92)
        font = _load_great_vibes(size)

    bb  = font.getbbox(label)
    tw  = bb[2] - bb[0]
    th  = bb[3] - bb[1]
    pad = int(size * 0.55)
    W   = min(w, tw + 2 * pad)
    H   = th + 2 * pad

    # ── 1. Sombra oscura difusa ──────────────────────────────────────────
    blur_dark = size * 0.075
    offset_y  = int(size * 0.04)
    sh_img    = Image.new("L", (W, H), 0)
    ImageDraw.Draw(sh_img).text(
        (W // 2 - tw // 2 - bb[0], pad - bb[1] + offset_y),
        label, font=font, fill=200,
    )
    sh_img = sh_img.filter(ImageFilter.GaussianBlur(blur_dark))

    # ── 2. Brillo dorado ─────────────────────────────────────────────────
    blur_gold  = size * 0.06
    glow_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow_layer).text(
        (W // 2 - tw // 2 - bb[0], pad - bb[1]),
        label, font=font, fill=(*_GOLD, 255),
    )
    glow_blur = glow_layer.filter(ImageFilter.GaussianBlur(blur_gold))
    # Intensificar el brillo ×1.6 (clampear alpha)
    glow_arr  = np.asarray(glow_blur, dtype=np.float32)
    glow_arr[:, :, 3] = np.clip(glow_arr[:, :, 3] * 1.6, 0, 255)
    glow_blur = Image.fromarray(glow_arr.astype(np.uint8), "RGBA")

    # ── Componer capas ───────────────────────────────────────────────────
    result = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    # sombra oscura (alpha channel from sh_img)
    dark_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dark_layer.putalpha(sh_img)
    # subir la intensidad de la sombra
    dark_arr = np.asarray(dark_layer, dtype=np.float32)
    dark_arr[:, :, 3] = np.clip(dark_arr[:, :, 3] * (200 / 255), 0, 255)
    dark_layer = Image.fromarray(dark_arr.astype(np.uint8), "RGBA")
    result = Image.alpha_composite(result, dark_layer)
    result = Image.alpha_composite(result, glow_blur)
    # texto blanco encima
    ImageDraw.Draw(result).text(
        (W // 2 - tw // 2 - bb[0], pad - bb[1]),
        label, font=font, fill=(255, 255, 255, 255),
    )

    arr = np.asarray(result, dtype=np.float32) / 255.0
    if len(_MONTH_LAYER_CACHE) > 32:
        _MONTH_LAYER_CACHE.clear()
    _MONTH_LAYER_CACHE[key] = arr
    return arr


def _vignette(w: int, h: int) -> np.ndarray:
    key = (w, h)
    if key not in _VIGNETTE_CACHE:
        ys = (np.arange(h, dtype=np.float32) - h / 2) / (h * 0.32)
        xs = (np.arange(w, dtype=np.float32) - w / 2) / (w * 0.75)
        X, Y = np.meshgrid(xs, ys)
        d = np.sqrt(X * X + Y * Y)
        t = np.clip(1.0 - d, 0.0, 1.0)
        _VIGNETTE_CACHE.clear()
        _VIGNETTE_CACHE[key] = (t * t * (3 - 2 * t))[:, :, None]
    return _VIGNETTE_CACHE[key]


def draw_month_label(
    img: Image.Image,
    label: str,
    font_name: str = None,   # ignorado; siempre usa Great Vibes
    color_hex: str = "#FFFFFF",  # ignorado; siempre blanco + dorado
    fade: float = 1.0,
    scale: float = 1.0,
) -> Image.Image:
    """Superpone el nombre del mes en Great Vibes, fijo y centrado."""
    if not label or fade <= 0.01:
        return img
    w, h = img.size
    base  = np.asarray(img.convert("RGB"), dtype=np.float32).copy()
    base *= 1.0 - 0.38 * fade * _vignette(w, h)
    layer = _month_layer(label, w)
    _blend_layer(base, layer, w / 2, h / 2, scale, fade)
    return Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), "RGB")


# draw_month_tag se mantiene por compatibilidad pero ya no se llama
def draw_month_tag(img, text, font_name=None, color_hex="#FFFFFF", fade=1.0):
    return img


# ---------------------------------------------------------------------------
# Tilt
# ---------------------------------------------------------------------------

def apply_tilt(img: Image.Image, angle_deg: float) -> Image.Image:
    """Rota la imagen angle_deg grados y recorta al tamaño original centrado.
    No escala la imagen — usa expand=True para que no se corten las esquinas
    y luego recorta el centro al tamaño original. Sin zoom visible."""
    if abs(angle_deg) < 0.5:
        return img
    w, h = img.size
    # Rotar con expand=True: el canvas se agranda para que quepan las esquinas
    rotated = img.rotate(angle_deg, resample=Image.BICUBIC, expand=True)
    rw, rh  = rotated.size
    # Crop centrado al tamaño original
    lx = (rw - w) // 2
    ty = (rh - h) // 2
    return rotated.crop((lx, ty, lx + w, ty + h))


# ---------------------------------------------------------------------------
# Filtro cálido  ("warm" / look de película)
# ---------------------------------------------------------------------------

_WARM_LUT_CACHE:     dict = {}
_WARM_VIGNETTE_CACHE: dict = {}
_GRAIN_TEXTURES:     list = []
_GRAIN_INITIALIZED:  bool = False


def _build_warm_lut() -> list:
    """Construye las 3 LUTs (R, G, B) para Image.point()."""
    key = "warm"
    if key in _WARM_LUT_CACHE:
        return _WARM_LUT_CACHE[key]

    luts = []
    gains = [(1.035, 0.018), (1.000, 0.006), (0.905, 0.010)]
    for gain, bias in gains:
        table = []
        for i in range(256):
            x = i / 255.0
            # Curva S suave
            s = x + 0.035 * math.sin(2 * math.pi * (x - 0.5))
            # Negros lavados
            s = 0.045 + s * 0.94
            # Tono cálido por canal
            s = s * gain + bias
            table.append(int(max(0, min(255, round(s * 255)))))
        luts.append(table)

    # Image.point espera una tabla plana RGB (768 valores)
    flat = luts[0] + luts[1] + luts[2]
    _WARM_LUT_CACHE[key] = flat
    return flat


def _warm_vignette(w: int, h: int) -> np.ndarray:
    key = (w, h)
    if key not in _WARM_VIGNETTE_CACHE:
        cx, cy = w / 2.0, h / 2.0
        xs = (np.arange(w, dtype=np.float32) - cx) / cx
        ys = (np.arange(h, dtype=np.float32) - cy) / cy
        X, Y = np.meshgrid(xs, ys)
        d = np.sqrt(X * X + Y * Y)
        # Viñeta que oscurece hasta 28% en las esquinas (empieza ~r=0.5)
        strength = np.clip((d - 0.5) / 1.0, 0, 1) ** 2 * 0.28
        _WARM_VIGNETTE_CACHE[key] = strength[:, :, np.newaxis]
    return _WARM_VIGNETTE_CACHE[key]


def _init_grain():
    global _GRAIN_TEXTURES, _GRAIN_INITIALIZED
    if _GRAIN_INITIALIZED:
        return
    rng = np.random.RandomState(42)
    for _ in range(6):
        g = rng.randn(256, 256).astype(np.float32) * 5.0
        _GRAIN_TEXTURES.append(g)
    _GRAIN_INITIALIZED = True


def apply_warm_filter(img: Image.Image, frame_index: int = 0) -> Image.Image:
    """Aplica el filtro cálido tipo película al frame dado."""
    _init_grain()
    w, h = img.size

    # 1. LUT (curva S + negros lavados + tono cálido) — muy rápido con point()
    lut   = _build_warm_lut()
    img   = img.convert("RGB").point(lut)

    # 2. Saturación al 90%
    arr   = np.asarray(img, dtype=np.float32)
    luma  = (0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1]
             + 0.114 * arr[:, :, 2])[:, :, np.newaxis]
    arr   = luma + (arr - luma) * 0.90
    arr   = np.clip(arr, 0, 255)

    # 3. Viñeta
    vig   = _warm_vignette(w, h)
    arr  *= (1.0 - vig)

    # 4. Grano animado (mosaico de 256×256 precalculado)
    grain = _GRAIN_TEXTURES[frame_index % 6]
    reps_x = math.ceil(w / 256)
    reps_y = math.ceil(h / 256)
    tiled  = np.tile(grain, (reps_y, reps_x))[:h, :w, np.newaxis]
    arr   += tiled

    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")
