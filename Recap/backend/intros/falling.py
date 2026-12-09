"""Intro 'Túnel de fotos' — estilo CapCut (túnel infinito en perspectiva).

Cómo funciona
-------------
Cada pixel de la pantalla se convierte a coordenadas log-polares respecto a un
punto de fuga (el "fondo" del túnel):

    U = ángulo  -> columna de la pared del túnel (N_SECTORS fotos por vuelta)
    V = -log(r) -> profundidad (cada unidad es un anillo de fotos)

Con la escala log-polar todas las celdas conservan la misma proporción
(cuadradas) a cualquier profundidad, y los anillos se repiten hasta el
infinito hacia el centro. Para animar basta con sumar el tiempo a V (la cámara
avanza) y a U (el túnel gira lento). El resultado es un movimiento continuo y
suave, sin "saltos" de fotos.

Detalles visuales:
  - Ladrillos desfasados medio sector por anillo (como en CapCut).
  - Bordes finos oscuros entre fotos con grosor constante en pixeles.
  - Niebla oscura hacia el fondo para dar profundidad.
  - Punto de fuga desplazado hacia abajo y con un leve vaivén.
  - Muestreo con mip-maps (varias resoluciones por foto) para que las fotos
    lejanas no "parpadeen".
  - Título dentro de un círculo negro en el fondo del túnel, con entrada
    animada; al final el círculo se agranda y "entramos" al recap.
"""
import math
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .. import frames

try:  # cv2 da muestreo bilineal rápido; si no está, usamos numpy (más simple)
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

# ── Parámetros de estilo ────────────────────────────────────────────────────
N_SECTORS     = 12      # fotos por vuelta del túnel
RINGS_PER_SEC = 1.15    # velocidad de avance de la cámara (anillos/segundo)
SPIN_PER_SEC  = 0.18    # giro del túnel (sectores/segundo)
VP_Y          = 0.60    # punto de fuga (fracción de la altura)
DISC_R        = 0.145   # radio del círculo del título (fracción del ancho)
SEAM_PX       = 2.2     # grosor de las líneas entre fotos (px)
LOD_SIZES     = (32, 64, 128, 256, 512)

_GEOM_CACHE: dict  = {}
_ATLAS_CACHE: dict = {}
_TEXT_CACHE: dict  = {}


# ── Utilidades ──────────────────────────────────────────────────────────────

def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def _ease_out_back(p):
    c1, c3 = 1.70158, 2.70158
    return 1 + c3 * (p - 1) ** 3 + c1 * (p - 1) ** 2


def _ease_in_cubic(p):
    return p * p * p


def _hex_rgb(hx):
    hx = (hx or "#FFFFFF").lstrip("#")
    if len(hx) == 3:
        hx = "".join(c * 2 for c in hx)
    return int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)


# ── Atlas de fotos con mip-maps ─────────────────────────────────────────────

def _build_atlases(images):
    """Para cada tamaño de LOD crea un atlas (rejilla) con todas las fotos
    recortadas en cuadrado, con 1px de borde replicado para el bilineal."""
    key = tuple(id(im) for im in images)
    if key in _ATLAS_CACHE:
        return _ATLAS_CACHE[key]
    P = len(images)
    cols = math.ceil(math.sqrt(P))
    rows = math.ceil(P / cols)
    atlases = []
    for T in LOD_SIZES:
        S = T + 2
        atlas = np.zeros((rows * S, cols * S, 3), dtype=np.uint8)
        for i, im in enumerate(images):
            tile = np.asarray(frames.cover_fit(im, T, T), dtype=np.uint8)
            tile = np.pad(tile, ((1, 1), (1, 1), (0, 0)), mode="edge")
            r, c = divmod(i, cols)
            atlas[r * S:(r + 1) * S, c * S:(c + 1) * S] = tile
        atlases.append(atlas)
    ox = (np.arange(P) % cols) * 1.0
    oy = (np.arange(P) // cols) * 1.0
    _ATLAS_CACHE.clear()          # solo guardamos el set de fotos actual
    _ATLAS_CACHE[key] = (atlases, ox, oy)
    return _ATLAS_CACHE[key]


# ── Geometría por tamaño de pantalla y punto de fuga ────────────────────────

def _geometry(w, h, cx, cy):
    key = (w, h, round(cx, 1), round(cy, 1))
    if key in _GEOM_CACHE:
        return _GEOM_CACHE[key]
    xs = np.arange(w, dtype=np.float32) - cx
    ys = np.arange(h, dtype=np.float32) - cy
    X, Y = np.meshgrid(xs, ys)
    R = np.sqrt(X * X + Y * Y) + 1e-3
    THETA = np.arctan2(Y, X)
    U0 = (THETA / (2 * math.pi)) * N_SECTORS             # sectores
    V0 = -np.log(R) * (N_SECTORS / (2 * math.pi))         # anillos (celdas cuadradas)
    CELL = (2 * math.pi * R) / N_SECTORS                  # tamaño de celda en px
    lod = np.searchsorted(np.array(LOD_SIZES), CELL)      # LOD adecuado por pixel
    lod = np.clip(lod, 0, len(LOD_SIZES) - 1).astype(np.int8)
    if len(_GEOM_CACHE) > 6:
        _GEOM_CACHE.clear()
    _GEOM_CACHE[key] = (R, U0.astype(np.float32), V0.astype(np.float32),
                        CELL.astype(np.float32), lod)
    return _GEOM_CACHE[key]


# ── Render del túnel ────────────────────────────────────────────────────────

def _render_tunnel(images, w, h, t):
    P = len(images)
    atlases, ox, oy = _build_atlases(images)

    # Punto de fuga con vaivén suave (sensación de cámara en mano)
    cx = w * (0.5 + 0.025 * math.sin(t * 0.9))
    cy = h * (VP_Y + 0.012 * math.sin(t * 0.6 + 1.0))
    R, U0, V0, CELL, lod = _geometry(w, h, cx, cy)

    V = V0 + RINGS_PER_SEC * t
    row = np.floor(V)
    U = U0 + SPIN_PER_SEC * t + 0.5 * row          # ladrillos desfasados
    col = np.floor(U)
    fu = U - col
    fv = V - row

    colm = np.mod(col, N_SECTORS).astype(np.int64)
    rowi = row.astype(np.int64)
    pid = np.mod(colm * 5 + rowi * 7, P) if P > 1 else np.zeros_like(colm)

    out = np.zeros((h, w, 3), dtype=np.float32)
    for li, T in enumerate(LOD_SIZES):
        mask = lod == li
        if not mask.any():
            continue
        S = T + 2
        p_m = pid[mask]
        mx = (ox[p_m] * S + 1 + fu[mask] * (T - 1)).astype(np.float32)
        # fv=0 es el borde exterior (cercano): la parte de arriba de la foto
        my = (oy[p_m] * S + 1 + fv[mask] * (T - 1)).astype(np.float32)
        atlas = atlases[li]
        if cv2 is not None:
            # cv2.remap exige < 32767 filas: reacomodamos en bloques de 1024
            n = mx.size
            pad = (-n) % 1024
            mxp = np.pad(mx, (0, pad)).reshape(-1, 1024)
            myp = np.pad(my, (0, pad)).reshape(-1, 1024)
            samp = cv2.remap(atlas, mxp, myp, cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_REPLICATE)
            out[mask] = samp.reshape(-1, 3)[:n]
        else:
            out[mask] = atlas[np.round(my).astype(int), np.round(mx).astype(int)]

    # Líneas entre fotos (grosor constante en px, con antialias)
    e = np.clip(SEAM_PX / np.maximum(CELL, 1.0), 0.002, 0.25)
    edge = np.minimum(np.minimum(fu, 1 - fu), np.minimum(fv, 1 - fv))
    seam = _smoothstep(0.0, e, edge)
    shade = 0.12 + 0.88 * seam

    # Niebla hacia el fondo + viñeta suave en los bordes
    disc_px = DISC_R * w
    fog = 0.32 + 0.68 * _smoothstep(disc_px * 0.95, disc_px * 3.6, R)
    shade = shade * fog
    out *= shade[:, :, None]
    return out, cx, cy, R


# ── Capa de título ──────────────────────────────────────────────────────────

def _title_layer(w, title, subtitle, color, font):
    """RGBA (numpy float 0..1) con el título en dos líneas, centrado."""
    key = (w, title, subtitle, color, font)
    if key in _TEXT_CACHE:
        return _TEXT_CACHE[key]
    words = (title or "").split()
    if len(words) >= 2:
        line1, line2 = words[0], " ".join(words[1:])
    else:
        line1, line2 = (title or ""), ""

    max_w = int(2 * DISC_R * w * 0.82)
    rgb = _hex_rgb(color)

    def fit(text, size):
        f = frames._load_font(font, size)
        while size > 10:
            bb = f.getbbox(text)
            if bb[2] - bb[0] <= max_w:
                break
            size = int(size * 0.92)
            f = frames._load_font(font, size)
        return f

    f1 = fit(line1, int(w * 0.105))
    f2 = fit(line2, int(w * 0.052)) if line2 else None
    f3 = frames._load_font(None, int(w * 0.03)) if subtitle else None

    pieces = [(line1, f1)] + ([(line2, f2)] if line2 else []) + ([(subtitle, f3)] if subtitle else [])
    boxes = [f.getbbox(tx) for tx, f in pieces]
    gap = int(w * 0.008)
    total_h = sum(b[3] - b[1] for b in boxes) + gap * (len(pieces) - 1)
    W = max_w + 20
    H = total_h + 20
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    y = 10
    for (tx, f), b in zip(pieces, boxes):
        tw = b[2] - b[0]
        d.text(((W - tw) // 2 - b[0], y - b[1]), tx, font=f, fill=(*rgb, 255))
        y += (b[3] - b[1]) + gap
    arr = np.asarray(img, dtype=np.float32) / 255.0
    _TEXT_CACHE.clear()
    _TEXT_CACHE[key] = arr
    return arr


def _paste_rgba(out, layer, cx, cy, scale, alpha):
    """Compone una capa RGBA (float 0..1) centrada en (cx, cy) sobre out."""
    if alpha <= 0.01 or scale <= 0.02:
        return
    lh, lw = layer.shape[:2]
    nw, nh = max(1, int(lw * scale)), max(1, int(lh * scale))
    if (nw, nh) != (lw, lh):
        if cv2 is not None:
            layer = cv2.resize(layer, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        else:
            im = Image.fromarray((layer * 255).astype(np.uint8), "RGBA").resize((nw, nh), Image.LANCZOS)
            layer = np.asarray(im, dtype=np.float32) / 255.0
    H, W = out.shape[:2]
    x0, y0 = int(round(cx - nw / 2)), int(round(cy - nh / 2))
    sx0, sy0 = max(0, -x0), max(0, -y0)
    dx0, dy0 = max(0, x0), max(0, y0)
    dx1, dy1 = min(W, x0 + nw), min(H, y0 + nh)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sub = layer[sy0:sy0 + (dy1 - dy0), sx0:sx0 + (dx1 - dx0)]
    a = sub[:, :, 3:4] * alpha
    region = out[dy0:dy1, dx0:dx1]
    out[dy0:dy1, dx0:dx1] = region * (1 - a) + sub[:, :, :3] * 255.0 * a


# ── Entrada principal ───────────────────────────────────────────────────────

def generate(cfg: dict, progress: float) -> Image.Image:
    images     = cfg["images"]
    w, h       = cfg["w"], cfg["h"]
    title      = cfg.get("title", "")
    subtitle   = cfg.get("subtitle", "")
    text_color = cfg.get("text_color", "#FFFFFF")
    font       = cfg.get("font", None)
    duration   = float(cfg.get("duration") or 4.0)
    p          = max(0.0, min(1.0, progress))

    if not images:
        return Image.new("RGB", (w, h), (0, 0, 0))

    # Ligera aceleración al final para "caer" al recap
    t = p * duration
    if p > 0.8:
        extra = (p - 0.8) / 0.2
        t += _ease_in_cubic(extra) * 1.2

    out, cx, cy, R = _render_tunnel(images, w, h, t)

    # ── Círculo negro del fondo (con halo suave) ──────────────────────────
    pop = _ease_out_back(min(1.0, p / 0.14)) if p < 0.14 else 1.0
    grow = _ease_in_cubic((p - 0.9) / 0.1) if p > 0.9 else 0.0
    max_r = math.hypot(max(cx, w - cx), max(cy, h - cy)) + 10
    disc_r = DISC_R * w * pop
    disc_r = disc_r + (max_r - disc_r) * grow
    if disc_r > 1:
        halo = 1.0 - 0.55 * (1.0 - _smoothstep(disc_r, disc_r * 1.35, R))
        out *= halo[:, :, None]
        disc = 1.0 - _smoothstep(disc_r - 1.5, disc_r + 1.5, R)
        out *= (1.0 - disc)[:, :, None]

    # ── Título ─────────────────────────────────────────────────────────────
    if title:
        layer = _title_layer(w, title, subtitle, text_color, font)
        t_in  = _smoothstep(0.08, 0.22, p)
        t_out = 1.0 - _smoothstep(0.88, 0.94, p)
        scale = (0.85 + 0.15 * _smoothstep(0.08, 0.3, p)) * (1.0 + 0.4 * grow)
        _paste_rgba(out, layer, cx, cy, float(scale) * max(pop, 0.01), float(t_in * t_out))

    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")
