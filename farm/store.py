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

# встроенные файлы рекламы (мидроллы и баннер Playerok) — один раз копируются в assets
_mark = os.path.join(DATA, "ad_default.done")
if not os.path.exists(_mark) and os.path.isdir(os.path.join(RES, "ad_default")):
    try:
        for _sub in ("ad_midrolls", "ad_banners"):
            _src, _dst = os.path.join(RES, "ad_default", _sub), os.path.join(ROOT, "assets", _sub)
            if not os.path.isdir(_src):
                continue
            os.makedirs(_dst, exist_ok=True)
            for _n in os.listdir(_src):
                if not os.path.exists(os.path.join(_dst, _n)):
                    shutil.copyfile(os.path.join(_src, _n), os.path.join(_dst, _n) + ".part")
                    os.replace(os.path.join(_dst, _n) + ".part", os.path.join(_dst, _n))
        with open(_mark, "w") as _f:
            _f.write("ok")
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


def config():
    with open(os.path.join(ROOT, "config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    if os.path.exists(_overrides_path()):
        with open(_overrides_path(), encoding="utf-8") as f:
            _merge(cfg, json.load(f))
    return cfg


def set_override(patch):
    """Сохраняет правку из панели поверх config.yaml."""
    with _lock:
        cur = {}
        if os.path.exists(_overrides_path()):
            with open(_overrides_path(), encoding="utf-8") as f:
                cur = json.load(f)
        _merge(cur, patch)
        with open(_overrides_path(), "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, indent=2)


# ---------- состояние ----------
_STATE_PATH = os.path.join(DATA, "state.json")
_state = None


def _load():
    global _state
    if _state is None:
        if os.path.exists(_STATE_PATH):
            with open(_STATE_PATH, encoding="utf-8") as f:
                _state = json.load(f)
        else:
            _state = {}
        _state.setdefault("clips", [])
        _state.setdefault("chunks_done", [])
        _state.setdefault("slots_done", [])
        _state.setdefault("recorders", {})
        _state.setdefault("jobs", [])
        _state.setdefault("inbox_seen", [])
    return _state


def save():
    with _lock:
        tmp = _STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_load(), f, ensure_ascii=False, indent=1)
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
                if j.get("cancel") and j.get("status") == "working" and "status" not in kw and "cancel" not in kw:
                    raise Cancelled()  # обработчик сообщает о ходе работы — а задание уже отменили
                j.update(kw)
                save()
                return j
    return None


def get_job(jid):
    with _lock:
        return next((j for j in _load()["jobs"] if j["id"] == jid), None)
