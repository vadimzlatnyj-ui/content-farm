"""Размер готового ролика: ужимает до montage.max_mb мегабайт (по умолчанию 9).
Если ради размера пришлось бы сильно испортить картинку — ролик остаётся как есть
и уходит в отдельную папку clips/_Больше_9_МБ/."""
import os
import shutil
import subprocess
import tempfile

from . import store

AUDIO_K = 96
FULL_K = 1500  # от такого битрейта видео (кбит/с) остаёмся в 1080×1920
MIN_K = 650    # меньше — даже 720×1280 рассыпается на квадраты


def limit_mb(cfg):
    try:
        return max(0.0, float(cfg["montage"].get("max_mb", 9) or 0))
    except (TypeError, ValueError):
        return 9.0


def video_kbps(mb, duration):
    # МБ считаем по 1 000 000 байт: так ролик проходит при любом способе подсчёта; 3 % — запас на контейнер
    return mb * 8000 * 0.97 / max(0.1, duration) - AUDIO_K


def _two_pass(src, out, kbps, ffmpeg):
    vf = [] if kbps >= FULL_K else ["-vf", "scale=720:1280:flags=lanczos"]
    with tempfile.TemporaryDirectory() as tmp:
        base = [ffmpeg, "-y", "-v", "error", "-i", os.path.abspath(src)]
        enc = [*vf, "-c:v", "libx264", "-preset", "fast", "-b:v", f"{int(kbps)}k", "-maxrate", f"{int(kbps * 2)}k",
               "-bufsize", f"{int(kbps * 4)}k", "-pix_fmt", "yuv420p", "-threads", "4", "-passlogfile", "pass"]
        for tail in (["-pass", "1", "-an", "-f", "null", "-"],
                     ["-pass", "2", "-c:a", "aac", "-b:a", f"{AUDIO_K}k", "-movflags", "+faststart",
                      os.path.abspath(out)]):
            r = subprocess.run(base + enc + tail, cwd=tmp, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            if r.returncode != 0:
                raise RuntimeError((r.stderr or "ffmpeg")[-200:])


def shrink(path, mb, duration, ffmpeg="ffmpeg"):
    """True — файл не больше mb мегабайт (при необходимости перекодирован на месте)."""
    lim = mb * 1_000_000
    if os.path.getsize(path) <= lim:
        return True
    kbps = video_kbps(mb, duration)
    tmp = path[:-4] + ".fit.mp4"
    try:
        for _ in range(2):  # вторая попытка — если первая чуть промахнулась
            if kbps < MIN_K:
                return False
            _two_pass(path, tmp, kbps, ffmpeg)
            size = os.path.getsize(tmp)
            if size <= lim:
                os.replace(tmp, path)
                return True
            kbps *= lim / size * 0.96
        return False
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def finish(path, duration, cfg):
    """Ужимает ролик или переносит в папку больших. Возвращает итоговый путь."""
    mb = limit_mb(cfg)
    if not mb:
        return path
    try:
        if shrink(path, mb, duration):
            return path
        why = "слишком длинный, чтобы ужать без порчи картинки"
    except Exception as e:  # noqa: BLE001
        why = f"не получилось ужать ({str(e)[:120]})"
    group = os.path.relpath(os.path.dirname(path), store.CLIPS)
    big = os.path.join(store.CLIPS, f"_Больше_{mb:g}_МБ", group)
    os.makedirs(big, exist_ok=True)
    new = shutil.move(path, os.path.join(big, os.path.basename(path)))
    store.log("Монтаж", f"{os.path.basename(path)}: больше {mb:g} МБ, {why} — в папке {os.path.relpath(big, store.ROOT)}")
    return new
