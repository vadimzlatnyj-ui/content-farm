"""Генератор залипалок в панели: живой предпросмотр, миниатюры, шаблоны, рендер в пул.

Шаблон — сохранённые настройки пресета. Пул (assets/zalip_pool) — готовые видео залипалок,
из которых ролики берут нижнюю половину. Имя файла пула: <пресет>_<метка>_<id>.mp4,
метка: rnd — случайные настройки, man — отрендерено вручную, t... — id шаблона.
"""
import glob
import json
import os
import random
import threading
import time
import uuid

from . import store, zalip

_lock = threading.RLock()
TPL_PATH = os.path.join(store.DATA, "zalip_templates.json")
status = {"text": "", "busy": False}


# ---------- шаблоны ----------
def templates():
    with _lock:
        items = store._read_json(TPL_PATH, [])
        return [t for t in items if isinstance(t, dict) and t.get("preset") in zalip.CLASSES]


def _save_templates(items):
    with _lock:
        store._write_json(TPL_PATH, items)


def save_template(name, preset, params, tid=None):
    if preset not in zalip.CLASSES:
        raise ValueError("нет такого пресета")
    items = templates()
    clean = {k: v for k, v in (params or {}).items() if k in zalip.defaults(preset)}
    if tid:
        for t in items:
            if t["id"] == tid:
                t.update(name=name or t["name"], params=clean)
                _save_templates(items)
                return t
    t = {"id": "t" + uuid.uuid4().hex[:7], "name": (name or zalip.PRESET_NAMES[preset])[:60], "preset": preset,
         "params": clean, "enabled": True, "created": time.strftime("%Y-%m-%d %H:%M")}
    items.append(t)
    _save_templates(items)
    return t


def template_action(tid, action):
    items = templates()
    if action == "delete":
        items = [t for t in items if t["id"] != tid]
        for p in glob.glob(os.path.join(store.POOL, f"*_{tid}_*")):
            _remove(p)
    elif action == "toggle":
        for t in items:
            if t["id"] == tid:
                t["enabled"] = not t.get("enabled", True)
    _save_templates(items)


# ---------- пул ----------
def parse_pool_name(path):
    parts = os.path.basename(path)[:-4].split("_")
    tag = parts[1] if len(parts) > 2 else "rnd"
    if tag not in ("rnd", "man") and not (tag.startswith("t") and len(tag) == 8):
        tag = "rnd"  # файлы старой версии: <пресет>_<палитра>_<id>
    return parts[0], tag


def allowed_sources(cfg):
    """Какие источники залипалок сейчас разрешены: [(пресет, метка, параметры шаблона|None)]."""
    z = cfg["zalip"]
    kinds = enabled_kinds(cfg)
    mode = z.get("gen_mode", "both")
    out = []
    if mode in ("both", "random"):
        out += [(p, "rnd", None) for p in kinds]
    if mode in ("both", "templates"):
        out += [(t["preset"], t["id"], t["params"]) for t in templates()
                if t.get("enabled", True) and t["preset"] in zalip.CLASSES]  # удалённые пресеты пропускаем
    return out


def enabled_kinds(cfg):
    """Включённые пресеты."""
    kinds = cfg["zalip"].get("kinds")
    out = [k for k in (kinds or []) if k in zalip.CLASSES]
    # пресеты, которых ещё не было, когда список сохраняли, включены сами (пока их не выключат)
    known = set(cfg["zalip"].get("kinds_known") or OLD_KNOWN)
    out += [k for k in zalip.CLASSES if k not in known and k not in out]
    return out or list(zalip.CLASSES)


OLD_KNOWN = ("rings", "polygons", "grow", "breaker", "multiply", "traps", "spikes", "plinko", "pendulum",
             "paintwar", "strings", "bubbles", "spiro", "hypno", "almost")


def pool_sources(cfg):
    """Что рисовать заранее в пул."""
    return allowed_sources(cfg)


def pool_files(cfg=None, only_allowed=True):
    files = sorted(glob.glob(os.path.join(store.POOL, "*.mp4")))
    files = [f for f in files if ".part" not in f]
    if not only_allowed:
        return files
    cfg = cfg or store.config()
    ok = {(p, tag) for p, tag, _ in allowed_sources(cfg)}
    kinds = set(enabled_kinds(cfg))
    res = []
    for f in files:
        p, tag = parse_pool_name(f)
        if (p, tag) in ok or (tag == "man" and p in kinds):
            res.append(f)
    return res


def _remove(p):
    for f in (p, p[:-4] + ".wav"):
        try:
            os.remove(f)
        except OSError:
            pass


def delete_pool_file(name):
    p = os.path.join(store.POOL, os.path.basename(name))
    if os.path.exists(p):
        _remove(p)


def clear_pool():
    for p in glob.glob(os.path.join(store.POOL, "*.mp4")):
        _remove(p)


def render_one(preset, params, tag, seconds, progress=None):
    name = f"{preset}_{tag}_{uuid.uuid4().hex[:6]}"
    if params.get("palette") == "chroma":
        name += "_chroma"  # метка: при сборке в зелёные стенки подставится фото/видео
    out = os.path.join(store.POOL, name + ".mp4")
    zalip.render(out + ".part.mp4", preset, seconds=seconds, params=params, seed=random.randint(0, 10 ** 6),
                 wav_path=os.path.join(store.POOL, name + ".wav"), progress=progress)
    os.replace(out + ".part.mp4", out)
    return out


def render_batch(preset, params, count, seconds, tag="man", vary=True):
    """Рендер по кнопке из генератора (в фоне)."""
    from . import pipeline

    def run():
        status["busy"] = True
        try:
            with pipeline._pool_lock:
                for i in range(count):
                    pr = zalip.jitter(preset, params, amount=0.1) if (vary and count > 1 and i) else params

                    def prog(f, i=i):
                        status["text"] = f"рендер {i + 1}/{count}: {int(f * 100)}%"
                    render_one(preset, pr, tag, seconds, prog)
                    store.log("Залипалки", f"отрендерена: {zalip.PRESET_NAMES[preset]} ({i + 1}/{count})")
            status["text"] = f"готово: {count} шт."
        except Exception as e:  # noqa: BLE001
            status["text"] = f"ошибка: {e}"
            store.log("Залипалки", f"ошибка рендера: {e}")
        finally:
            status["busy"] = False

    if status["busy"]:
        raise RuntimeError("уже идёт рендер, подожди")
    threading.Thread(target=run, daemon=True).start()


# ---------- живой предпросмотр ----------
PW, PH = 432, 384  # предпросмотр (пропорции нижней половины 1080x960)
_sessions = {}


def preview_start(preset, params, sid=None):
    import cairo
    with _lock:
        now = time.time()
        for k in [k for k, v in _sessions.items() if now - v["used"] > 120]:
            _sessions.pop(k, None)
        sim = zalip.make(preset, PW, PH, params, seed=random.randint(0, 10 ** 6))
        if sim.p.get("drama"):  # предпросмотр «Почти победы»: сценарий на 30 секунд по кругу
            sim.preview = True
            sim.enable_drama(30, fps=60, sub=1)
        surf = cairo.ImageSurface(cairo.FORMAT_RGB24, PW, PH)
        sid = sid or uuid.uuid4().hex[:10]
        _sessions[sid] = {"sim": sim, "surf": surf, "ctx": cairo.Context(surf), "last": now, "used": now,
                          "lock": threading.Lock()}
        return sid


def preview_frame(sid):
    s = _sessions.get(sid)
    if not s:
        return None
    with s["lock"]:
        now = time.time()
        dt = min(0.1, now - s["last"])
        s["last"] = s["used"] = now
        n = max(1, int(dt * 120))
        for _ in range(n):
            s["sim"].step(dt / n)
        if s["sim"].p.get("palette") == "chroma":
            return chroma_png(s, PW, PH)
        return zalip.frame_png(s["sim"], s["surf"], s["ctx"])


# ---------- хромакей: фото/видео в стенках ----------
def _media_frame(path, w, h, t=1.0):
    """Кадр фото/видео, заполняющий w×h (с обрезкой), как numpy RGB."""
    import subprocess
    import numpy as np
    vf = ["-frames:v", "1", "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}",
          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    tries = [["-i", path]]
    if not path.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
        tries.insert(0, ["-ss", f"{t:.2f}", "-i", path])  # у видео — кадр через секунду (если оно длиннее)
    for src in tries:
        r = subprocess.run(["ffmpeg", "-v", "error", *src, *vf], capture_output=True)
        if len(r.stdout) == w * h * 3:
            return np.frombuffer(r.stdout, np.uint8).reshape(h, w, 3)
    return None


def _gradient(w, h):
    import numpy as np
    x = np.linspace(0, 1, w)[None, :, None]
    y = np.linspace(0, 1, h)[:, None, None]
    a, b, c = np.array([255, 77, 141]), np.array([77, 195, 255]), np.array([255, 210, 77])
    return (a * (1 - x) * (1 - y) + b * x + c * y * (1 - x)).clip(0, 255).astype(np.uint8)


def chroma_png(s, w, h):
    """Кадр предпросмотра: зелёные стенки заменены первым фото/видео из папки для стенок."""
    import cairo
    import numpy as np
    from . import pipeline
    if "fill" not in s:
        fs = pipeline.fill_files()
        s["fill"] = (_media_frame(fs[0], w, h) if fs else None)
        if s["fill"] is None:
            s["fill"] = _gradient(w, h)
    s["sim"].draw(s["ctx"])
    s["surf"].flush()
    st = s["surf"].get_stride()
    px = np.ndarray((h, st // 4, 4), np.uint8, s["surf"].get_data())[:, :w]  # BGRx
    bgr = px[..., :3].astype(np.int16)
    b, g, r = bgr[..., 0], bgr[..., 1], bgr[..., 2]
    m = np.maximum(r, b)
    a = (np.clip((g - m - 16) * 1.07, 0, 255) / 255.0)[..., None]  # как при сборке ролика (compose.fill_filter)
    rgb = np.stack([r, np.minimum(g, m), b], -1)  # без зелёного
    out = (rgb + s["fill"] * a).clip(0, 255).astype(np.uint8)
    buf = np.zeros((h, st // 4, 4), np.uint8)
    buf[:, :w, 0], buf[:, :w, 1], buf[:, :w, 2] = out[..., 2], out[..., 1], out[..., 0]
    surf = cairo.ImageSurface.create_for_data(memoryview(buf).cast("B"), cairo.FORMAT_RGB24, w, h, st)
    import io
    bio = io.BytesIO()
    surf.write_to_png(bio)
    return bio.getvalue()


def fill_thumb(path):
    import io
    import cairo
    import numpy as np
    w, h = 160, 120
    fr = _media_frame(path, w, h)
    if fr is None:
        return None
    st = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_RGB24, w)
    buf = np.zeros((h, st // 4, 4), np.uint8)
    buf[:, :w, 0], buf[:, :w, 1], buf[:, :w, 2] = fr[..., 2], fr[..., 1], fr[..., 0]
    surf = cairo.ImageSurface.create_for_data(memoryview(buf).cast("B"), cairo.FORMAT_RGB24, w, h, st)
    bio = io.BytesIO()
    surf.write_to_png(bio)
    return bio.getvalue()


_thumbs = {}


def thumb(preset):
    """Миниатюра пресета: кадр через пару секунд симуляции (кэшируется)."""
    if preset not in _thumbs:
        import cairo
        sim = zalip.make(preset, 270, 240, None, seed=3)
        for _ in range(int(1.2 * 60)):
            sim.step(1 / 60)
        surf = cairo.ImageSurface(cairo.FORMAT_RGB24, 270, 240)
        _thumbs[preset] = zalip.frame_png(sim, surf, cairo.Context(surf))
    return _thumbs[preset]
