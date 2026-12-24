"""Размер готового ролика: ужимает до montage.max_mb мегабайт (по умолчанию 9).
Если ради размера пришлось бы сильно испортить картинку — ролик остаётся как есть
и уходит в отдельную папку clips/_Больше_9_МБ/."""
import os
import shutil
import subprocess
import tempfile
import threading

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


# ---------- уже готовые ролики ----------
status = {"running": False, "done": 0, "total": 0, "msg": ""}
_run = threading.Lock()


def _path(c):
    return os.path.join(store.ROOT, c["file"])


def big_clips(cfg=None):
    """Готовые ролики больше лимита, которые ещё есть смысл ужимать (вышедшие и удалённые не трогаем)."""
    mb = limit_mb(cfg or store.config())
    res = []
    for c in list(store.state()["clips"]) if mb else []:
        if c.get("status") in ("published", "deleted") or not os.path.isfile(_path(c)):
            continue
        if os.path.getsize(_path(c)) <= mb * 1_000_000:
            continue
        if f"_Больше_{mb:g}_МБ/" in c["file"] and video_kbps(mb, float(c.get("duration") or 0) or 1) < MIN_K:
            continue  # уже отложен как слишком длинный
        res.append(c)
    return res


def _redo(cid, cfg):
    """Один ролик: 'ok' — ужат, 'big' — в папке больших, 'busy' — открыт в другой программе, '' — уже не нужен."""
    from . import describe, pipeline
    c = store.get_clip(cid)
    if not c or c.get("status") in ("published", "deleted") or not os.path.isfile(_path(c)):
        return ""
    old, mb = _path(c), limit_mb(cfg)
    try:
        with open(old, "r+b"):
            pass
        new = finish(old, pipeline.video_duration(old) or float(c.get("duration") or 30), cfg)
    except OSError:
        return "busy"
    size = os.path.getsize(new)
    if new != old:
        txt = describe.txt_path(c)
        store.update_clip(cid, file=os.path.relpath(new, store.ROOT).replace("\\", "/"))
        if os.path.exists(txt):
            shutil.move(txt, os.path.splitext(new)[0] + ".txt")
    store.update_clip(cid, mb=round(size / 1e6, 1))
    return "ok" if size <= mb * 1_000_000 else "big"


def redo_all():
    """Ужать все готовые ролики в фоне. Возвращает, сколько их."""
    cfg = store.config()
    ids = [c["id"] for c in big_clips(cfg)]
    if not _run.acquire(blocking=False):
        raise RuntimeError("уже ужимаю — дождись окончания")
    status.update(running=True, done=0, total=len(ids), msg="")

    def run():
        from . import pipeline
        n = {"ok": 0, "big": 0, "busy": 0, "": 0}
        try:
            for i, cid in enumerate(ids):
                store.wait_if_paused()
                status["msg"] = "жду, пока освободится нарезка" if pipeline.work_lock.locked() else ""
                with pipeline.work_lock:  # вместе с нарезкой не запускаем — не хватит памяти
                    status["msg"] = ""
                    try:
                        n[_redo(cid, cfg)] += 1
                    except Exception as e:  # noqa: BLE001
                        n["busy"] += 1
                        store.log("Монтаж", f"не удалось ужать ролик {cid}: {str(e)[:120]}")
                status["done"] = i + 1
            msg = f"Ужато роликов: {n['ok']}"
            if n["big"]:
                msg += f", в отдельной папке: {n['big']}"
            if n["busy"]:
                msg += f", не получилось (открыты или ошибка): {n['busy']} — нажми ещё раз позже"
            status["msg"] = msg
            store.log("Монтаж", msg)
        finally:
            status["running"] = False
            _run.release()

    threading.Thread(target=run, daemon=True).start()
    return len(ids)
