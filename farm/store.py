"""Настройки (config.yaml + правки из панели) и состояние фермы (data/state.json)."""
import copy
import json
import os
import shutil
import sys
import threading
import time
from collections import deque

import yaml

FROZEN = getattr(sys, "frozen", False)
# RES — откуда брать встроенные файлы (panel.html, config.yaml по умолчанию);
# ROOT — рабочая папка: рядом с ContentFarm.exe или корень проекта.
if FROZEN:
    ROOT = os.path.dirname(os.path.abspath(sys.executable))
    RES = getattr(sys, "_MEIPASS", ROOT)
else:
    RES = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ROOT = os.environ.get("FARM_HOME") or RES  # на сервере (Docker) данные лежат отдельно от кода
    os.makedirs(ROOT, exist_ok=True)
DATA = os.path.join(ROOT, "data")
RECORDS = os.path.join(ROOT, "records")
CLIPS = os.path.join(ROOT, "clips")
POOL = os.path.join(ROOT, "assets", "zalip_pool")
OWN_ZALIP = os.path.join(ROOT, "assets", "my_zalip")
READY = os.path.join(ROOT, "ready_to_upload")
DOWNLOADS = os.path.join(ROOT, "downloads")
INBOX = os.path.join(ROOT, "inbox")
INBOX_VIDEOS = os.path.join(INBOX, "videos")
INBOX_SERIES = os.path.join(INBOX, "series")
for d in (DATA, RECORDS, CLIPS, POOL, OWN_ZALIP, READY, DOWNLOADS, INBOX_VIDEOS, INBOX_SERIES):
    os.makedirs(d, exist_ok=True)

# встроенные файлы рекламы (мидроллы и баннер Playerok) — один раз копируются в assets.
# При смене кампании (новая версия набора) прежние встроенные файлы уходят в assets/ad_archive
AD_SET = "newyear-2026"
AD_RETIRED = {"ad_banners": ["playerok_standard.mp4"],
              "ad_midrolls": ["banner_car_centr.mp4", "banner_pers_centr.mp4", "midroll3.mp4"]}
_mark = os.path.join(DATA, "ad_default.done")
try:
    with open(_mark, encoding="utf-8") as _f:
        _have = _f.read().strip()
except OSError:
    _have = None
if _have != AD_SET and os.path.isdir(os.path.join(RES, "ad_default")):
    try:
        if _have is not None:  # было старое встроенное — убираем в архив (не удаляем)
            _arch = os.path.join(ROOT, "assets", "ad_archive")
            for _sub, _names in AD_RETIRED.items():
                for _n in _names:
                    _p = os.path.join(ROOT, "assets", _sub, _n)
                    if os.path.exists(_p):
                        os.makedirs(_arch, exist_ok=True)
                        os.replace(_p, os.path.join(_arch, _n))
        for _sub in ("ad_midrolls", "ad_banners"):
            _src, _dst = os.path.join(RES, "ad_default", _sub), os.path.join(ROOT, "assets", _sub)
            if not os.path.isdir(_src):
                continue
            os.makedirs(_dst, exist_ok=True)
            for _n in os.listdir(_src):
                if not os.path.exists(os.path.join(_dst, _n)):
                    shutil.copyfile(os.path.join(_src, _n), os.path.join(_dst, _n) + ".part")
                    os.replace(os.path.join(_dst, _n) + ".part", os.path.join(_dst, _n))
        with open(_mark, "w", encoding="utf-8") as _f:
            _f.write(AD_SET)
    except OSError:
        pass

# первый запуск exe: кладём рядом config.yaml и .env из встроенных копий
for _name, _dst in (("config.yaml", "config.yaml"), (".env.example", ".env.example"), (".env.example", ".env")):
    _src, _to = os.path.join(RES, _name), os.path.join(ROOT, _dst)
    if not os.path.exists(_to) and os.path.exists(_src) and _src != _to:
        shutil.copyfile(_src, _to)


def _find_ffmpeg():
    """ffmpeg: рядом с exe, в папке ffmpeg/bin, встроенный в exe или из PATH."""
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for d in (ROOT, os.path.join(ROOT, "ffmpeg"), os.path.join(ROOT, "ffmpeg", "bin"), RES, os.path.join(RES, "bin")):
        if os.path.isfile(os.path.join(d, exe)):
            return os.path.join(d, exe)
    return shutil.which("ffmpeg")


FFMPEG = _find_ffmpeg()
if FFMPEG:  # чтобы все вызовы "ffmpeg" находили именно его
    os.environ["PATH"] = os.path.dirname(FFMPEG) + os.pathsep + os.environ.get("PATH", "")

_lock = threading.RLock()
LOG = deque(maxlen=400)


def log(stage, msg):
    line = f"{time.strftime('%H:%M:%S')} [{stage}] {msg}"
    LOG.append(line)
    print(line, flush=True)


def load_env():
    path = os.path.join(ROOT, ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if ln and not ln.startswith("#") and "=" in ln:
                    k, v = ln.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"'))


def _merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            _merge(a[k], v)
        else:
            a[k] = v
    return a


def _overrides_path():
    return os.path.join(DATA, "overrides.json")


def _read_json(path, default):
    """JSON с диска. Повреждён или пуст (программу закрыли посреди записи) — берём резервную копию .bak,
    а битый файл откладываем в сторону, чтобы программа не падала."""
    for p in (path, path + ".bak"):
        if not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, type(default)):
                if p != path:
                    print(f"[Ферма] {os.path.basename(path)} был повреждён — восстановлен из резервной копии")
                return data
        except (OSError, ValueError):
            pass
        if p == path:
            try:
                os.replace(path, path + ".broken")
            except OSError:
                pass
    return default


def _write_json(path, data, indent=1):
    """Запись без риска: сначала во временный файл, потом подмена; прошлая версия остаётся как .bak."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(path):
        try:
            shutil.copyfile(path, path + ".bak")
        except OSError:
            pass
    os.replace(tmp, path)


def config():
    with open(os.path.join(ROOT, "config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    with _lock:
        _merge(cfg, _read_json(_overrides_path(), {}))
    return cfg


def set_override(patch):
    """Сохраняет правку из панели поверх config.yaml."""
    with _lock:
        cur = _read_json(_overrides_path(), {})
        _merge(cur, patch)
        _write_json(_overrides_path(), cur, indent=2)


# ---------- состояние ----------
_STATE_PATH = os.path.join(DATA, "state.json")
_state = None


def _load():
    global _state
    if _state is None:
        _state = _read_json(_STATE_PATH, {})
        _state.setdefault("clips", [])
        _state.setdefault("chunks_done", [])
        _state.setdefault("slots_done", [])
        _state.setdefault("recorders", {})
        _state.setdefault("jobs", [])
        _state.setdefault("inbox_seen", [])
    return _state


_bak_t = [0.0]


def save():
    with _lock:
        tmp = _STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_load(), f, ensure_ascii=False, indent=1)
        if os.path.exists(_STATE_PATH) and time.time() - _bak_t[0] > 60:  # резервная копия — раз в минуту
            try:
                shutil.copyfile(_STATE_PATH, _STATE_PATH + ".bak")
                _bak_t[0] = time.time()
            except OSError:
                pass
        os.replace(tmp, _STATE_PATH)


def state():
    with _lock:
        return _load()


def snapshot():
    with _lock:
        return copy.deepcopy(_load())


def add_clip(clip):
    with _lock:
        _load()["clips"].append(clip)
        save()


def update_clip(cid, **kw):
    with _lock:
        for c in _load()["clips"]:
            if c["id"] == cid:
                c.update(kw)
                save()
                return c
    return None


def get_clip(cid):
    with _lock:
        return next((c for c in _load()["clips"] if c["id"] == cid), None)


# ---------- нехватка оперативной памяти ----------
class LowMemory(Exception):
    """Компьютеру не хватило оперативной памяти — задание не теряем, ферма встаёт на паузу."""


MEM_WORDS = ("malloc", "bad allocation", "out of memory", "memoryerror", "cannot allocate", "not enough memory",
             "errno 12", "std::bad_alloc", "unable to allocate", "insufficient memory")


def is_mem_error(e):
    t = (str(e) + " " + type(e).__name__).lower()
    return isinstance(e, MemoryError) or any(w in t for w in MEM_WORDS)


def mem_free_gb():
    """Свободная оперативная память, ГБ (None — не знаем)."""
    try:
        if sys.platform == "win32":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                            ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ext", ctypes.c_ulonglong)]
            m = MS()
            m.l = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return round(m.avail / 2 ** 30, 1)
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return round(int(line.split()[1]) / 2 ** 20, 1)
    except Exception:  # noqa: BLE001
        pass
    return None


def low_memory_pause(e):
    free = mem_free_gb()
    why = ("не хватило оперативной памяти" + (f" (свободно {free} ГБ)" if free is not None else "") +
           ". Закрой лишние программы или выгрузи модель в LM Studio (Eject), затем нажми «▶ Продолжить»")
    with _lock:
        _load()["pause_reason"] = why
        save()
    if not paused():
        set_paused(True)
    log("Ферма", why[0].upper() + why[1:] + f" — ({str(e)[:80]})")


# ---------- пауза всей фермы ----------
def paused():
    with _lock:
        return bool(_load().get("paused"))


def set_paused(v):
    with _lock:
        _load()["paused"] = bool(v)
        if not v:
            _load()["pause_reason"] = ""
        save()
    log("Ферма", "пауза — скачивание и нарезка остановлены" if v else "продолжаю работу")


def wait_if_paused(job_id=None):
    """Ждёт, пока сняли паузу. Отмена задания во время паузы — тоже срабатывает."""
    while paused():
        if job_id and stopped(job_id):
            raise Cancelled()
        time.sleep(1)


# ---------- задания: видео и сериалы ----------
class Cancelled(BaseException):
    """Задание отменили из панели. BaseException — чтобы не перехватывалось обычными except Exception."""


def add_job(job):
    with _lock:
        _load()["jobs"].append(job)
        save()


def update_job(jid, **kw):
    with _lock:
        for j in _load()["jobs"]:
            if j["id"] == jid:
                if j.get("stop") and "stop" not in kw:
                    if "status" in kw:
                        return j  # задание уже отменили: итог обработчика не важен
                    raise Cancelled()  # обработчик сообщает о ходе работы — а задание уже отменили
                j.update(kw)
                save()
                return j
    return None


def stopped(jid):
    """Задание отменили или убрали из списка."""
    j = get_job(jid)
    return j is None or bool(j.get("stop"))


def get_job(jid):
    with _lock:
        return next((j for j in _load()["jobs"] if j["id"] == jid), None)
