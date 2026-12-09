"""Generación de frames con Pillow/numpy: cover-fit, texto, transiciones."""
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import config


# --- Cover fit ---------------------------------------------------------------

def cover_fit(
    img: Image.Image,
    target_w: int,
    target_h: int,
    crop_x: float = 0.5,
    crop_y: float = 0.5,
) -> Image.Image:
    """Redimensiona con recorte (cover) sin deformar.

    crop_x, crop_y ∈ [0..1]: punto de anclaje del recorte.
      0.5, 0.5 = centrado (por defecto)
      0.0, 0.0 = esquina superior-izquierda
      1.0, 1.0 = esquina inferior-derecha
    """
    img = img.convert("RGB")
    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    img = img.resize((new_w, new_h), Image.LANCZOS)
    # margen disponible en cada eje
    max_left = new_w - target_w
    max_top  = new_h - target_h
    left = int(round(max(0, min(max_left, max_left * crop_x))))
    top  = int(round(max(0, min(max_top,  max_top  * crop_y))))
    return img.crop((left, top, left + target_w, top + target_h))


# --- Texto animado -----------------------------------------------------------

def _ease_out_cubic(p: float) -> float:
    return 1 - (1 - p) ** 3


def _hex_to_rgb(hex_color: str) -> tuple:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _load_font(font_name: str, size: int) -> ImageFont.ImageFont:
    candidates = []
    if font_name:
        # primero en la carpeta de fuentes del proyecto
        candidates.append(config.FONTS_DIR / font_name)
        # después por nombre de archivo mapeado en el sistema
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
        # Respaldo para Linux / Docker (Railway), donde no existen las fuentes de Windows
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


def make_text_frame(
    title: str,
    subtitle: str,
    color_hex: str,
    font_name: str,
    w: int,
    h: int,
    progress: float,
) -> Image.Image:
    """Frame de la intro 'Solo texto': título/subtítulo sobre fondo negro con
    animación de entrada (fade + slide) según progress (0..1)."""
    base = Image.new("RGB", (w, h), (0, 0, 0))
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    rgb = _hex_to_rgb(color_hex or "#FFFFFF")
    p = max(0.0, min(1.0, progress))

    title_size = int(w * 0.095)
    title_font = _load_font(font_name or config.DEFAULT_FONT, title_size)

    tbbox = draw.textbbox((0, 0), title, font=title_font)
    tw = tbbox[2] - tbbox[0]
    th = tbbox[3] - tbbox[1]

    # Fade-in en la primera mitad, slide (ease-out) a lo largo del 70%
    alpha = int(255 * min(1.0, p / 0.5))
    slide = int((1 - _ease_out_cubic(min(1.0, p / 0.7))) * h * 0.06)

    ty = h // 2 - th // 2 - slide - tbbox[1]
    tx = w // 2 - tw // 2 - tbbox[0]
    draw.text((tx, ty), title, font=title_font, fill=(*rgb, alpha))

    if subtitle:
        sub_size = int(w * 0.045)
        sub_font = _load_font(None, sub_size)
        sbbox = draw.textbbox((0, 0), subtitle, font=sub_font)
        sw = sbbox[2] - sbbox[0]
        sy = ty + th + tbbox[1] + int(h * 0.04)
        sx = w // 2 - sw // 2 - sbbox[0]
        sub_alpha = int(255 * min(1.0, max(0.0, (p - 0.25) / 0.5))
)  # subtítulo aparece algo después
        draw.text((sx, sy), subtitle, font=sub_font, fill=(*rgb, sub_alpha))

    return Image.alpha_composite(base.convert("RGBA"), layer).convert("RGB")


# --- Transiciones ------------------------------------------------------------

def apply_flash(img: Image.Image, intensity: float) -> Image.Image:
    """Superpone un flash blanco proporcional a intensity (0..1)."""
    intensity = max(0.0, min(1.0, intensity))
    if intensity <= 0:
        return img
    arr = np.asarray(img.convert("RGB")).astype(np.float32)
    arr = arr + (255.0 - arr) * intensity
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")


def apply_zoom(img: Image.Image, factor: float) -> Image.Image:
    """Zoom breve desde el centro (factor >= 1)."""
    factor = max(1.0, factor)
    if factor <= 1.0 + 1e-3:
        return img
    w, h = img.size
    new_w = max(1, int(round(w * factor)))
    new_h = max(1, int(round(h * factor)))
    resized = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - w) // 2
    top = (new_h - h) // 2
    return resized.crop((left, top, left + w, top + h))


# --- Etiqueta de mes ---------------------------------------------------------
#
# Diseño: nombre del mes grande y centrado, SIN franja negra. La legibilidad
# se consigue con una sombra difusa detrás del texto y un oscurecimiento
# radial muy suave en el centro del cuadro. Entra con fade + leve escala y
# sale con fade. Durante el resto del mes queda una etiqueta pequeña abajo
# ("2025 | ENERO"), estilo CapCut.

_MONTH_LAYER_CACHE: dict = {}
_VIGNETTE_CACHE: dict = {}
_TAG_CACHE: dict = {}


def _blend_layer(base_np: np.ndarray, layer: np.ndarray, cx: float, cy: float,
                 scale: float = 1.0, alpha: float = 1.0) -> None:
    """Compone en sitio una capa RGBA float (0..1) centrada en (cx, cy)."""
    if alpha <= 0.01:
        return
    if abs(scale - 1.0) > 1e-3:
        lh, lw = layer.shape[:2]
        nw, nh = max(1, int(lw * scale)), max(1, int(lh * scale))
        im = Image.fromarray((layer * 255).astype(np.uint8), "RGBA").resize((nw, nh), Image.BILINEAR)
        layer = np.asarray(im, dtype=np.float32) / 255.0
    H, W = base_np.shape[:2]
    lh, lw = layer.shape[:2]
    x0, y0 = int(round(cx - lw / 2)), int(round(cy - lh / 2))
    sx0, sy0 = max(0, -x0), max(0, -y0)
    dx0, dy0 = max(0, x0), max(0, y0)
    dx1, dy1 = min(W, x0 + lw), min(H, y0 + lh)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sub = layer[sy0:sy0 + (dy1 - dy0), sx0:sx0 + (dx1 - dx0)]
    a = sub[:, :, 3:4] * alpha
    reg = base_np[dy0:dy1, dx0:dx1]
    base_np[dy0:dy1, dx0:dx1] = reg * (1 - a) + sub[:, :, :3] * 255.0 * a


def _month_layer(label: str, font_name: str, color_hex: str, w: int) -> np.ndarray:
    key = (label, font_name, color_hex, w)
    if key in _MONTH_LAYER_CACHE:
        return _MONTH_LAYER_CACHE[key]
    from PIL import ImageFilter
    size = int(w * 0.15)
    font = _load_font(font_name or config.DEFAULT_FONT, size)
    while size > 12 and (font.getbbox(label)[2] - font.getbbox(label)[0]) > w * 0.84:
        size = int(size * 0.92)
        font = _load_font(font_name or config.DEFAULT_FONT, size)
    bb = font.getbbox(label)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    pad = int(size * 0.6)
    bar_h = max(3, int(size * 0.06))
    bar_gap = int(size * 0.22)
    W, H = tw + 2 * pad, th + 2 * pad + bar_gap + bar_h
    rgb = _hex_to_rgb(color_hex or "#FFFFFF")

    # Sombra difusa
    shadow = Image.new("L", (W, H), 0)
    ds = ImageDraw.Draw(shadow)
    ds.text((pad - bb[0], pad - bb[1] + int(size * 0.03)), label, font=font, fill=170)
    shadow = shadow.filter(ImageFilter.GaussianBlur(size * 0.14))

    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    layer.putalpha(shadow)
    d = ImageDraw.Draw(layer)
    d.text((pad - bb[0], pad - bb[1]), label, font=font, fill=(*rgb, 255))
    # Pequeña barra decorativa bajo el texto
    bw = int(tw * 0.22)
    by = pad + th + bar_gap
    d.rounded_rectangle([(W // 2 - bw // 2, by), (W // 2 + bw // 2, by + bar_h)],
                        radius=bar_h // 2, fill=(*rgb, 230))
    arr = np.asarray(layer, dtype=np.float32) / 255.0
    if len(_MONTH_LAYER_CACHE) > 24:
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
        _VIGNETTE_CACHE[key] = (t * t * (3 - 2 * t))[:, :, None]   # 1 en el centro
    return _VIGNETTE_CACHE[key]


def draw_month_label(
    img: Image.Image,
    label: str,
    font_name: str = None,
    color_hex: str = "#FFFFFF",
    fade: float = 1.0,        # 0..1 opacidad
    scale: float = 1.0,       # escala de la animación de entrada
) -> Image.Image:
    """Superpone el nombre del mes grande y centrado (sin franja)."""
    if not label or fade <= 0.01:
        return img
    w, h = img.size
    base = np.asarray(img.convert("RGB"), dtype=np.float32).copy()
    base *= 1.0 - 0.38 * fade * _vignette(w, h)          # oscurecido suave
    layer = _month_layer(label, font_name, color_hex, w)
    _blend_layer(base, layer, w / 2, h / 2, scale, fade)
    return Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), "RGB")


def draw_month_tag(
    img: Image.Image,
    text: str,
    font_name: str = None,
    color_hex: str = "#FFFFFF",
    fade: float = 1.0,
) -> Image.Image:
    """Etiqueta pequeña y discreta abajo (p. ej. '2025 | ENERO')."""
    if not text or fade <= 0.01:
        return img
    w, h = img.size
    key = (text, font_name, color_hex, w)
    if key not in _TAG_CACHE:
        from PIL import ImageFilter
        size = max(10, int(w * 0.034))
        font = _load_font(font_name or config.DEFAULT_FONT, size)
        bb = font.getbbox(text)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        pad = int(size * 0.8)
        W, H = tw + 2 * pad, th + 2 * pad
        sh = Image.new("L", (W, H), 0)
        ImageDraw.Draw(sh).text((pad - bb[0], pad - bb[1]), text, font=font, fill=200)
        sh = sh.filter(ImageFilter.GaussianBlur(size * 0.25))
        lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        lay.putalpha(sh)
        ImageDraw.Draw(lay).text((pad - bb[0], pad - bb[1]), text, font=font,
                                 fill=(*_hex_to_rgb(color_hex or "#FFFFFF"), 240))
        if len(_TAG_CACHE) > 24:
            _TAG_CACHE.clear()
        _TAG_CACHE[key] = np.asarray(lay, dtype=np.float32) / 255.0
    base = np.asarray(img.convert("RGB"), dtype=np.float32).copy()
    _blend_layer(base, _TAG_CACHE[key], w / 2, h * 0.86, 1.0, fade)
    return Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), "RGB")


# --- Tilt (inclinación) ------------------------------------------------------

def apply_tilt(img: Image.Image, angle_deg: float) -> Image.Image:
    """Rota la imagen `angle_deg` grados rellenando con negro y recortando
    a las dimensiones originales (el contenido se escala levemente para evitar
    bordes negros visibles)."""
    if abs(angle_deg) < 0.5:
        return img
    w, h = img.size
    # Sobre-escalar un poco para evitar esquinas negras tras la rotación
    pad = abs(angle_deg) / 45.0 * 0.18 + 0.04   # ~4–22% extra
    sw  = int(w * (1 + pad))
    sh  = int(h * (1 + pad))
    enlarged = img.resize((sw, sh), Image.LANCZOS)
    rotated  = enlarged.rotate(angle_deg, resample=Image.BICUBIC, expand=False)
    # Recortar al centro con el tamaño original
    lx = (sw - w) // 2
    ty = (sh - h) // 2
    return rotated.crop((lx, ty, lx + w, ty + h))
