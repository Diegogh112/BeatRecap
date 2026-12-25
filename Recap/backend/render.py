"""Orquestación del render: línea de tiempo + frames por tiempo absoluto +
envío a ffmpeg por stdin (rawvideo) + progreso."""
import math
import re
import threading
import subprocess
from bisect import bisect_right
from pathlib import Path

from PIL import Image

from . import config, frames
from .intros import get_intro

# Estado compartido de los renders: render_id -> dict(status, progress, error, output)
RENDERS: dict = {}


# ---------------------------------------------------------------------------
# Línea de tiempo
# ---------------------------------------------------------------------------

def compute_timeline(beats, drop, n, duration):
    """Calcula los intervalos de imagen del carrusel.

    - El primer intervalo empieza exactamente en `drop`.
    - Los cambios ocurren en cada N-ésimo beat posterior al drop.
    - El último intervalo se extiende hasta `duration`.
    - num_images == ceil(beats_tras_drop / n).
    """
    beats_after_drop = [b for b in beats if drop < b <= duration]
    B = len(beats_after_drop)
    num_images = math.ceil(B / n)

    img_starts = [drop]
    for k in range(1, num_images):
        idx = k * n - 1
        if idx < B:
            img_starts.append(beats_after_drop[idx])
    img_ends = img_starts[1:] + [duration]

    if num_images == 0:
        img_starts = [drop]
        img_ends   = [duration]
        num_images = 1

    return list(zip(img_starts, img_ends)), num_images


def total_frames(duration, fps=config.FPS):
    return math.ceil(duration * fps)


def beats_after_drop_count(beats, drop, duration):
    return len([b for b in beats if drop < b <= duration])


# ---------------------------------------------------------------------------
# Slots: imagen estática o fragmento de video
# ---------------------------------------------------------------------------

VIDEO_EXTS = {"mp4", "mov", "webm", "avi", "mkv"}


def _is_video(path: str) -> bool:
    # detecta por extensión del nombre original (el archivo puede tener nombre _seek2.50.mp4)
    return Path(path).suffix.lower().lstrip(".") in VIDEO_EXTS


def _parse_seek(path: str) -> float:
    """Extrae el seek del stem del archivo si viene codificado como _seekX.XX."""
    stem = Path(path).stem
    if "_seek" in stem:
        try:
            return float(stem.split("_seek")[-1])
        except ValueError:
            pass
    return 0.0


class VideoSlot:
    """Decodifica con ffmpeg los frames de un fragmento de video y los almacena en RAM.

    Los frames se extraen al fps del proyecto, desde seek_sec durante interval_sec.
    Ya llevan el cover-fit aplicado (escala + crop) con el offset cx/cy elegido.
    """

    def __init__(
        self,
        path: str,
        seek_sec: float,
        interval_sec: float,
        w: int,
        h: int,
        fps: int,
        cx: float = 0.5,
        cy: float = 0.5,
    ):
        n_frames    = max(1, math.ceil(interval_sec * fps))
        self._w     = w
        self._h     = h
        self._frames: list = []

        # Filtro: cover-fit al tamaño destino + conversión explícita a rgb24.
        # format=rgb24 al final garantiza la conversión correcta del color space
        # (resuelve videos Android/Xiaomi con mezcla inusual de color primaries
        # que producen frames negros si se usa rawvideo sin conversión explícita).
        vf = (
            f"scale={w}:{h}:force_original_aspect_ratio=increase,"
            f"crop={w}:{h}:(iw-{w})*{cx}:(ih-{h})*{cy},"
            f"format=rgb24"
        )

        cmd = [
            config.FFMPEG_BIN,
            "-ss", str(max(0.0, seek_sec)),
            "-i", str(path),
            "-t", str(interval_sec + 2.0 / fps),
            "-vf", vf,
            "-r", str(fps),
            "-threads", "0",        # usar todos los cores disponibles
            "-f", "rawvideo",
            "-pix_fmt", "rgb24",
            "-an",
            "-",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            raw  = proc.stdout.read()
            proc.wait()
        except Exception:
            raw = b""

        frame_bytes = w * h * 3
        for i in range(min(n_frames, max(1, len(raw) // frame_bytes))):
            chunk = raw[i * frame_bytes : (i + 1) * frame_bytes]
            if len(chunk) == frame_bytes:
                self._frames.append(Image.frombytes("RGB", (w, h), chunk))

        if not self._frames:
            # fallback: frame negro
            self._frames.append(Image.new("RGB", (w, h), (0, 0, 0)))

    def get_frame(self, local_t: float, fps: int) -> Image.Image:
        idx = min(int(local_t * fps), len(self._frames) - 1)
        return self._frames[max(0, idx)]


def _load_slot(path, seek_sec, interval_sec, w, h, fps, cx, cy):
    """Carga un slot: VideoSlot para videos, Image con cover-fit para imágenes."""
    if _is_video(path):
        return VideoSlot(path, seek_sec, interval_sec, w, h, fps, cx, cy)
    img = Image.open(path).convert("RGB")
    return frames.cover_fit(img, w, h, cx, cy)


# ---------------------------------------------------------------------------
# Helpers de render
# ---------------------------------------------------------------------------

def _interval_index(intervals, t):
    """Índice i tal que intervals[i][0] <= t < intervals[i][1] (o el último)."""
    starts = [iv[0] for iv in intervals]
    i = bisect_right(starts, t) - 1
    if i < 0:
        i = 0
    if i >= len(intervals):
        i = len(intervals) - 1
    return i


def _carousel_frame(base, intervals, i, t, transition):
    """Aplica la transición elegida al inicio del intervalo (excepto el primero)."""
    if transition == "cut" or i == 0:
        return base
    start, _ = intervals[i]
    local_t   = t - start
    if transition == "flash":
        flash_dur = 0.08
        if local_t < flash_dur:
            return frames.apply_flash(base, 1.0 - local_t / flash_dur)
    elif transition == "zoom":
        zoom_dur = 0.12
        if local_t < zoom_dur:
            factor = 1.0 + (1.0 - local_t / zoom_dur) * 0.10
            return frames.apply_zoom(base, factor)
    return base


# ---------------------------------------------------------------------------
# Meses
# ---------------------------------------------------------------------------

MONTH_NAMES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio",
               "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]

MONTH_SHOW_MAX = 1.1    # s que se ve el mes grande (como máximo)
MONTH_FADE_IN  = 0.18
MONTH_FADE_OUT = 0.22


def build_month_runs(intervals, order, labels, mode="auto"):
    """Devuelve una lista de tramos (inicio, fin, "Mes").

    - "equal":  reparte los 12 meses de forma equitativa entre las imágenes
                del carrusel (cada mes empieza justo en un cambio de imagen).
    - "manual": usa la asignación del Paso 3 ({índice_de_imagen: "Mes"}).
    - "auto":   "manual" si hay asignación, si no, sin meses.
    - "off":    sin meses.

    Imágenes consecutivas con el mismo mes forman UN solo tramo, así el nombre
    aparece una única vez al empezar el mes (no en cada foto).
    """
    labels = labels or {}
    if mode == "auto":
        mode = "manual" if any(labels.values()) else "off"
    if mode == "off" or not intervals:
        return []

    num = len(intervals)
    per_interval = []
    for i in range(num):
        if mode == "equal":
            per_interval.append(MONTH_NAMES[min(11, (i * 12) // num)])
        else:
            img_idx = order[i % len(order)] if order else i
            per_interval.append(labels.get(str(img_idx), "") or "")

    # En modo manual: las imágenes sin mes heredan el mes anterior
    # (el mes "continúa" hasta que se asigne otro explícitamente)
    if mode == "manual":
        last = ""
        for i in range(len(per_interval)):
            if per_interval[i]:
                last = per_interval[i]
            elif last:
                per_interval[i] = last

    runs = []
    for i, lab in enumerate(per_interval):
        s, e = intervals[i]
        if runs and runs[-1][2] == lab and abs(runs[-1][1] - s) < 1e-6:
            runs[-1] = (runs[-1][0], e, lab)
        else:
            runs.append((s, e, lab))
    return [r for r in runs if r[2]]


def _year_from_title(title):
    for tok in (title or "").split():
        if tok.isdigit() and len(tok) == 4:
            return tok
    return ""


def _apply_month(frame, runs, run_starts, t, font, text_color, year_tag):
    """Aplica la etiqueta de mes al frame.

    Solo el nombre grande, fijo durante todo el tramo.
    Fade-in de 0.15s al inicio de cada mes, luego queda fijo.
    Sin etiqueta pequeña, sin oscilación.
    """
    k = bisect_right(run_starts, t) - 1
    if k < 0:
        return frame
    start, end, label = runs[k]
    if t > end + 1e-6:
        return frame

    local    = t - start
    fade_in  = min(1.0, local / 0.15)   # 0→1 en 0.15s, luego fijo en 1

    return frames.draw_month_label(
        frame, label,
        font_name=font, color_hex=text_color,
        fade=fade_in, scale=1.0,
    )


# ---------------------------------------------------------------------------
# run_render
# ---------------------------------------------------------------------------

def run_render(
    render_id: str,
    audio_path: str,
    image_paths: list,
    order: list,
    beats: list,
    duration: float,
    drop: float,
    n: int,
    intro_style: str,
    title: str,
    subtitle: str,
    text_color: str,
    font: str,
    transition: str,
    resolution: str,
    preview: bool = False,
    crop_offsets: dict = None,    # {str(carousel_index): [cx, cy]}
    month_labels: dict = None,    # {str(índice_de_imagen): "Enero"}
    tilt_angle: float = 0.0,      # grados de inclinación alternada por imagen
    month_mode: str = "auto",     # "auto" | "manual" | "equal" | "off"
    photo_filter: str = "none",   # "none" | "warm"
):
    """Ejecuta el render en un hilo. Actualiza RENDERS[render_id]."""
    try:
        RENDERS[render_id] = {"status": "rendering", "progress": 0.0, "error": None, "output": None}

        base_w, base_h = config.RESOLUTIONS[resolution or config.DEFAULT_RESOLUTION]
        if preview:
            base_w = max(2, int(round(base_w * config.PREVIEW_SCALE)))
            base_h = max(2, int(round(base_h * config.PREVIEW_SCALE)))
        w, h = base_w, base_h

        # Preview: menos FPS y duración recortada para acelerar mucho el render
        fps          = config.PREVIEW_FPS if preview else config.FPS
        max_duration = min(duration, config.PREVIEW_MAX_SECS) if preview else duration

        beats = sorted(float(b) for b in beats)
        beats = [b for b in beats if -1e-6 <= b <= duration + 1e-6]

        intervals, num_images = compute_timeline(beats, drop, n, max_duration)

        if not image_paths or not order:
            raise ValueError("No hay imágenes para renderizar.")

        ordered_files = [image_paths[idx] for idx in order]
        _offsets      = crop_offsets  or {}
        _labels       = month_labels  or {}
        _tilt         = float(tilt_angle) if tilt_angle else 0.0

        # Intervalo promedio (para saber cuántos frames cargar en VideoSlot cuando
        # el slot se reutiliza más allá de len(intervals))
        avg_interval = (sum(e - s for s, e in intervals) / len(intervals)) if intervals else 1.0

        # Cargar slots
        slots = []
        for ci, path in enumerate(ordered_files):
            # El frontend guarda el encuadre por índice de imagen, no por posición
            cx, cy    = _offsets.get(str(order[ci]), [0.5, 0.5])
            iv_sec    = (intervals[ci][1] - intervals[ci][0]) if ci < len(intervals) else avg_interval
            seek      = _parse_seek(path)
            slots.append(_load_slot(path, seek, iv_sec, w, h, fps, cx, cy))

        # Etiquetas de mes por intervalo del carrusel → "tramos" de mes
        month_runs = build_month_runs(intervals, order, _labels, month_mode)
        run_starts = [r[0] for r in month_runs]
        year_tag   = _year_from_title(title)

        # Estado para el efecto de pila (imagen anterior cuando hay tilt)
        _prev_frame: list = [None]   # mutable para captura en closure

        def get_slot_frame(carousel_i: int, local_t: float) -> Image.Image:
            slot = slots[carousel_i % len(slots)]
            if isinstance(slot, VideoSlot):
                base = slot.get_frame(local_t, fps)
            else:
                base = slot

            # ── Tilt aleatorio por imagen ──────────────────────────────────
            if abs(_tilt) > 0.1:
                import math as _m
                rnd   = _m.sin(carousel_i * 2.399963) * _m.cos(carousel_i * 1.618034)
                angle = rnd * _tilt
                base  = frames.apply_tilt(base, angle)

                # Efecto pila: superponer la imagen anterior semitransparente
                # solo en el inicio del intervalo (primeros 0.15s)
                prev = _prev_frame[0]
                if prev is not None and local_t < 0.15:
                    # La imagen anterior aparece detrás, ligeramente más pequeña
                    fade_out = 1.0 - local_t / 0.15        # 1→0
                    # Escalar levemente la imagen anterior (parece más atrás)
                    small_w = max(1, int(w * 0.92))
                    small_h = max(1, int(h * 0.92))
                    prev_small = prev.resize((small_w, small_h), Image.LANCZOS)
                    # Centrar sobre canvas negro
                    bg = Image.new("RGB", (w, h), (0, 0, 0))
                    lx = (w - small_w) // 2
                    ly = (h - small_h) // 2
                    bg.paste(prev_small, (lx, ly))
                    # Componer: bg (anterior) + base (actual) con fade
                    alpha_prev = int(220 * fade_out)
                    mask  = Image.new("L", (w, h), alpha_prev)
                    base  = Image.composite(bg, base, mask)

            # Etiqueta de mes por tiempo
            label = _labels.get(str(carousel_i), "")
            if label:
                iv_dur    = intervals[carousel_i][1] - intervals[carousel_i][0] if carousel_i < len(intervals) else 1.0
                label_dur = min(0.4, iv_dur * 0.6)
                if local_t < label_dur:
                    fade_in  = min(1.0, local_t / 0.08)
                    fade_out = min(1.0, (label_dur - local_t) / 0.08) if local_t > label_dur - 0.1 else 1.0
                    base = frames.draw_month_label(
                        base, label, font_name=font,
                        color_hex=text_color, fade=fade_in * fade_out,
                    )
            if local_t < 1.0 / fps:
                _prev_frame[0] = base

            return base

        # Intro: primer frame de cada slot
        intro_images = []
        for slot in slots:
            if isinstance(slot, VideoSlot):
                intro_images.append(slot.get_frame(0.0, fps))
            else:
                intro_images.append(slot)

        intro_gen = get_intro(intro_style)
        intro_cfg = {
            "images":     intro_images,
            "title":      title,
            "subtitle":   subtitle,
            "text_color": text_color,
            "font":       font,
            "duration":   drop,
            "w": w, "h": h,
        }

        out_dir  = Path(audio_path).parent
        out_path = out_dir / ("preview.mp4" if preview else "output.mp4")

        cmd = [
            config.FFMPEG_BIN, "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
            "-framerate", str(fps), "-i", "-",
            "-i", str(audio_path),
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", "-movflags", "+faststart",
        ]
        if preview and max_duration < duration:
            cmd += ["-t", str(max_duration)]
        cmd += [str(out_path)]

        total = total_frames(max_duration, fps)
        proc  = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        stop = threading.Event()

        def reader():
            for raw_line in proc.stderr:
                if stop.is_set():
                    break
                line = raw_line.decode(errors="ignore")
                m = re.search(r"frame=\s*(\d+)", line)
                if m:
                    RENDERS[render_id]["progress"] = min(0.99, int(m.group(1)) / total) if total else 0.0

        rthread = threading.Thread(target=reader, daemon=True)
        rthread.start()

        for k in range(total):
            t = k / fps
            if t < drop and drop > 0:
                frame = intro_gen(intro_cfg, t / drop)
                if photo_filter == "warm":
                    frame = frames.apply_warm_filter(frame, k)
            else:
                i       = _interval_index(intervals, t)
                local_t = max(0.0, t - intervals[i][0])
                base    = get_slot_frame(i, local_t)
                frame   = _carousel_frame(base, intervals, i, t, transition)

                if month_runs:
                    frame = _apply_month(frame, month_runs, run_starts, t,
                                         font, text_color, year_tag)

            # Filtro cálido (antes de escribir el frame)
            if photo_filter == "warm":
                frame = frames.apply_warm_filter(frame, k)

            proc.stdin.write(frame.tobytes())
            if k % 15 == 0:
                RENDERS[render_id]["progress"] = min(0.99, k / total) if total else 0.0

        proc.stdin.close()
        proc.wait()
        stop.set()
        rthread.join(timeout=2)

        if proc.returncode != 0:
            err = proc.stderr.read().decode(errors="ignore")[-800:]
            raise RuntimeError(f"ffmpeg falló al renderizar. {err}")

        RENDERS[render_id]["progress"] = 1.0
        RENDERS[render_id]["status"]   = "completed"
        RENDERS[render_id]["output"]   = str(out_path)

    except Exception as e:
        RENDERS[render_id] = {"status": "failed", "progress": 0.0, "error": str(e), "output": None}
