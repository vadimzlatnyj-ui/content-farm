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


def _encode(src, out, kbps, ffmpeg):
    """Два прохода; не вышло — один проход с жёстким потолком (размер чуть менее точный)."""
    vf = [] if kbps >= FULL_K else ["-vf", "scale=720:1280:flags=lanczos"]
    with tempfile.TemporaryDirectory() as tmp:
        base = [ffmpeg, "-y", "-v", "error", "-i", os.path.abspath(src), "-map", "0:v:0"]
        enc = [*vf, "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p", "-threads", "4"]
        end = ["-map", "0:a:0?", "-c:a", "aac", "-b:a", f"{AUDIO_K}k", "-movflags", "+faststart", os.path.abspath(out)]

        def rate(k, peak):
            return ["-b:v", f"{int(k)}k", "-maxrate", f"{int(k * peak)}k", "-bufsize", f"{int(k * peak * 2)}k"]

        def go(args):
            r = subprocess.run(base + enc + args, cwd=tmp, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            if r.returncode != 0:
                raise RuntimeError(" ".join((r.stderr or "ffmpeg").split())[:200])
        try:
            # файл статистики задаём самому x264: имя из -passlogfile у разных версий ffmpeg не совпадает
            go([*rate(kbps, 2), "-x264-params", "pass=1:stats=x264pass.log", "-an", "-f", "null", "-"])
            go([*rate(kbps, 2), "-x264-params", "pass=2:stats=x264pass.log", *end])
        except RuntimeError as e:
            store.log("Монтаж", f"сжатие в два прохода не вышло ({str(e)[:100]}) — сжимаю в один")
            go([*rate(kbps * 0.94, 1.1), *end])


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
            _encode(path, tmp, kbps, ffmpeg)
            size = os.path.getsize(tmp)
            if size <= lim:
                os.replace(tmp, path)
                return True
            kbps *= lim / size * 0.96
        return False
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _group(path):
    """Папка ролика внутри clips — без «_Больше_N_МБ»."""
    parts = os.path.relpath(os.path.dirname(path), store.CLIPS).replace("\\", "/").split("/")
    return os.path.join(*[p for p in parts if not p.startswith("_Больше_")] or ["."])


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
    group = _group(path)
    big = os.path.join(store.CLIPS, f"_Больше_{mb:g}_МБ", group)
    os.makedirs(big, exist_ok=True)
    new = os.path.join(big, os.path.basename(path))
    if os.path.abspath(new) != os.path.abspath(path):
        from . import clipname
        new = clipname.free(new)
        shutil.move(path, new)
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
        size = os.path.getsize(new)
        if size <= mb * 1_000_000 and "_Больше_" in c["file"]:  # ужался — возвращаем в обычную папку
            home = os.path.join(store.CLIPS, _group(new))
            os.makedirs(home, exist_ok=True)
            from . import clipname
            new = shutil.move(new, clipname.free(os.path.join(home, os.path.basename(new))))
    except OSError:
        return "busy"
    if new != old:
        txt = describe.txt_path(c)
        store.update_clip(cid, file=os.path.relpath(new, store.ROOT).replace("\\", "/"))
        if os.path.exists(txt):
            shutil.move(txt, os.path.splitext(new)[0] + ".txt")
    store.update_clip(cid, mb=round(size / 1e6, 1))
    return "ok" if size <= mb * 1_000_000 else "big"


def redo_all(only_folder=False):
    """Ужать готовые ролики в фоне. Возвращает, сколько их. only_folder — только те, что зря лежат
    в «_Больше_N_МБ»: их можно было ужать, но в прошлый раз сжатие сорвалось."""
    cfg = store.config()
    ids = [c["id"] for c in big_clips(cfg) if not only_folder or "_Больше_" in c["file"]]
    if only_folder and not ids:
        return 0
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
