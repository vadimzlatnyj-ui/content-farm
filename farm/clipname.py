"""Имена файлов роликов — по названию момента: «t2x2 проспорил донат.mp4» вместо short_2026….mp4."""
import os
import re
import shutil

from . import store

RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def clean(title, fallback="Момент"):
    """Название → имя файла: без знаков, запрещённых в Windows и ломающих ссылки."""
    t = re.sub(r'["“”„]', "", str(title or ""))
    t = re.sub(r"\s*[:|/\\]\s*", " - ", t)
    t = re.sub(r"[<>*?#%&+;=`^~{}\[\]\x00-\x1f\u200b-\u200f\u2028-\u202e]", "", t)
    t = "".join(ch for ch in t if ord(ch) < 0x10000 and not 0x2600 <= ord(ch) <= 0x27BF and ord(ch) != 0xFE0F)  # эмодзи
    t = re.sub(r"\s+", " ", t).strip(" .-_")
    if len(t) > 80:
        t = t[:80].rsplit(" ", 1)[0].strip(" .-_,")
    if not t or t.lower() in RESERVED:
        t = clean(fallback, "Момент") if t != fallback and fallback else "Момент"
    return t


def fallback(kind, name=""):
    name = str(name or "").split(" | ")[0].strip()
    return {"stream": f"Момент со стрима {name}", "series": f"{name} - момент"}.get(kind, f"{name} - момент").strip(" -")


def free(path, own=None):
    """Свободное имя: занято — «Название (2).mp4». own — текущий файл этого же ролика."""
    base, ext = os.path.splitext(path)
    n, p = 2, path
    while (os.path.exists(p) or os.path.exists(os.path.splitext(p)[0] + ".txt")) and \
            not (own and os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(own))):
        p = f"{base} ({n}){ext}"
        n += 1
    return p


def path_for(folder, title, kind, name):
    return free(os.path.join(folder, clean(title, fallback(kind, name)) + ".mp4"))


def rename(clip):
    """Переименовать готовый файл по названию ролика (вместе с описанием). True — имя верное или изменено."""
    old = os.path.join(store.ROOT, clip["file"])
    if clip.get("status") == "deleted" or not os.path.isfile(old):
        return False
    want = clean(clip.get("title"), fallback(clip.get("kind"), clip.get("streamer")))
    if re.fullmatch(re.escape(want) + r"( \(\d+\))?", os.path.splitext(os.path.basename(old))[0]):
        return True
    new = free(os.path.join(os.path.dirname(old), want + ".mp4"), own=old)
    try:
        os.rename(old, new)
    except OSError:  # ролик сейчас открыт в плеере — переименуем при следующем запуске
        return False
    otxt, ntxt = os.path.splitext(old)[0] + ".txt", os.path.splitext(new)[0] + ".txt"
    store.update_clip(clip["id"], file=os.path.relpath(new, store.ROOT).replace("\\", "/"))
    if os.path.exists(otxt):
        try:
            shutil.move(otxt, ntxt)
        except OSError:
            pass
    return True


def rename_old():
    """Ролики со старыми именами short_… — по их названиям."""
    n = 0
    for c in list(store.state()["clips"]):
        if os.path.basename(c.get("file") or "").startswith("short_") and c.get("status") != "deleted":
            n += bool(rename(c))
    if n:
        store.log("Монтаж", f"файлы переименованы по названиям моментов: {n}")
    return n
