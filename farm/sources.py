"""Нарезка обычных видео и сериалов.

Задание (job) — один видеофайл: отдельное видео или одна серия сериала.
Добавить можно из панели (путь к файлу/папке или ссылка YouTube/VK/Rutube и т.п.)
или просто положить файлы в папки inbox/videos и inbox/series/<Название сериала>/.
"""
import glob
import os
import re
import threading
import time
import uuid

from . import store

VIDEO_EXT = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".m4v", ".flv", ".wmv", ".mpg", ".mpeg")
KIND_NAMES = {"video": "Видео", "series": "Сериал"}


def is_video(path):
    return os.path.isfile(path) and path.lower().endswith(VIDEO_EXT) and ".part" not in os.path.basename(path)


def is_url(s):
    return bool(re.match(r"^https?://", str(s).strip(), re.I))


_EP_PATTERNS = (
    r"[Ss](\d{1,2})[ ._-]*[EeЕе](\d{1,3})",        # S01E02
    r"(\d{1,2})[xXхХ](\d{1,3})",                    # 1x02
    r"[Сс]езон[ ._-]*(\d{1,2}).*?[Сс]ери[яи][ ._-]*(\d{1,3})",
)


def episode_of(path):
    """S01E02 из имени файла (или папки сезона + номер серии), иначе — имя файла без расширения."""
    base = os.path.splitext(os.path.basename(path))[0]
    for p in _EP_PATTERNS:
        m = re.search(p, base)
        if m:
            return f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"
    m = re.search(r"(?:[Сс]ери[яи]|[Ee]p(?:isode)?)[ ._-]*(\d{1,3})", base)
    season = re.search(r"(?:[Сс]езон|[Ss]eason)[ ._-]*(\d{1,2})", os.path.basename(os.path.dirname(path)))
    if m:
        return (f"S{int(season.group(1)):02d}" if season else "") + f"E{int(m.group(1)):02d}"
    return base[:60]


def _natural(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def videos_in(folder):
    files = [p for p in glob.glob(os.path.join(folder, "**", "*"), recursive=True) if is_video(p)]
    return sorted(files, key=_natural)


def _caption(kind, name, episode, cfg):
    tpl = cfg.get("sources", {}).get(kind, {}).get("caption", "")
    try:
        return tpl.format(name=name, episode=episode).strip()
    except (KeyError, IndexError, ValueError):
        return tpl


def _new_job(kind, name, path=None, url=None, episode=""):
    return {"id": time.strftime("%Y%m%d%H%M%S") + uuid.uuid4().hex[:4], "kind": kind, "name": name,
            "path": path, "url": url, "episode": episode, "status": "queued", "stage": "в очереди",
            "progress": 0, "clips": 0, "error": "", "created": time.strftime("%Y-%m-%d %H:%M")}


def add(kind, target, name="", layout=None, ad=None, meta=None, whole_playlist=True):
    """Добавляет задания. target — файл, папка или ссылка. Возвращает список заданий.
    layout (split/full/crop) и ad (True/False) — для этих заданий; None — как в настройках."""
    if kind not in KIND_NAMES:
        raise ValueError("тип должен быть video или series")
    target = str(target).strip().strip('"')
    if not target:
        raise ValueError("укажи файл, папку или ссылку")
    jobs = []
    if is_url(target):
        j = _new_job(kind, name.strip(), url=target)
        j["whole_playlist"] = bool(whole_playlist)
        j["resolving"] = True  # название, серия, автор — узнаём сразу, в фоне
        j["stage"] = "читаю плейлист…" if whole_playlist and looks_like_playlist(target) else "узнаю название…"
        jobs.append(j)
    elif os.path.isdir(target):
        files = videos_in(target)
        if not files:
            raise ValueError("в папке нет видеофайлов")
        nm = name.strip() or os.path.basename(os.path.normpath(target))
        for f in files:
            if kind == "series":
                jobs.append(_new_job(kind, nm, path=f, episode=episode_of(f)))
            else:
                jobs.append(_new_job(kind, os.path.splitext(os.path.basename(f))[0], path=f))
    elif os.path.isfile(target):
        base = os.path.splitext(os.path.basename(target))[0]
        if kind == "series":
            nm = name.strip() or os.path.basename(os.path.dirname(os.path.abspath(target)))
            jobs.append(_new_job(kind, nm, path=target, episode=episode_of(target)))
        else:
            jobs.append(_new_job(kind, name.strip() or base, path=target))
    else:
        raise ValueError("файл или папка не найдены: " + target)
    for j in jobs:
        if layout in ("split", "full", "crop"):
            j["layout"] = layout
        if ad is not None:
            j["ad"] = ad if isinstance(ad, str) else bool(ad)
        m = {k: str(v).strip() for k, v in (meta or {}).items() if str(v or "").strip()}
        if j.get("url"):
            m.setdefault("source_url", j["url"])
        if m:
            j["meta"] = m
        store.add_job(j)
    what = jobs[0]["name"] or jobs[0].get("url") or ""
    store.log("Задания", f"{KIND_NAMES[kind]}: добавлено {len(jobs)} — {what}")
    for j in jobs:
        if j.get("resolving"):
            threading.Thread(target=resolve, args=(j["id"],), daemon=True).start()
    return jobs


_resolving = set()  # какие ссылки разбираются прямо сейчас (в этом запуске программы)


def resolve(jid):
    """Сразу после добавления ссылки: плейлист → отдельное задание на каждую серию/видео,
    одно видео → его название, автор, сезон и серия (чтобы в списке было не ссылка, а название)."""
    job = store.get_job(jid)
    if not job:
        return
    cfg = store.config()
    _resolving.add(jid)
    try:
        if job.get("whole_playlist", True) and looks_like_playlist(job["url"]):
            res = expand_playlist(job, cfg)
            if res is not None:
                n, title = res
                store.update_job(jid, name=job.get("name") or title, status="done", resolving=False,
                                 stage=f"плейлист: отдельных заданий — {n}", progress=100, clips=0,
                                 is_playlist=True, finished=time.strftime("%Y-%m-%d %H:%M"))
                store.log("Задания", f"плейлист «{title or job['url']}»: добавлено {n} видео")
                return
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True,
                               "noplaylist": True, "extract_flat": False}) as ydl:
            info = ydl.extract_info(job["url"], download=False)
        im = _info_meta(info)
        upd = {"meta": _merge(job.get("meta"), im)}
        title = info.get("title") or ""
        if job["kind"] == "series":
            upd["name"] = job.get("name") or info.get("series") or info.get("playlist_title") or title
            if not job.get("episode") and (im.get("episode") or im.get("season")):
                upd["episode"] = _ep(im, 1)
        else:
            upd["name"] = job.get("name") or title
        store.update_job(jid, **upd)
    except Exception as e:  # noqa: BLE001 — не беда: всё узнается при скачивании
        store.log("Задания", f"не удалось заранее прочитать ссылку ({str(e)[:120]}) — разберусь при скачивании")
    finally:
        _resolving.discard(jid)
        j = store.get_job(jid)
        if j and j.get("resolving"):
            store.update_job(jid, resolving=False, stage="в очереди" if j["status"] == "queued" else j["stage"])


# ---------- папка inbox ----------
def _stable(path):
    return time.time() - os.path.getmtime(path) > 30


def scan_inbox(cfg):
    if not cfg.get("sources", {}).get("watch_inbox", True):
        return 0
    seen = set(store.state()["inbox_seen"])
    found = []
    for f in videos_in(store.INBOX_VIDEOS):
        found.append(("video", f, os.path.splitext(os.path.basename(f))[0], ""))
    for f in videos_in(store.INBOX_SERIES):
        rel = os.path.relpath(f, store.INBOX_SERIES)
        parts = rel.replace("\\", "/").split("/")
        series = parts[0] if len(parts) > 1 else os.path.splitext(parts[0])[0]
        found.append(("series", f, series, episode_of(f)))
    n = 0
    for kind, f, nm, ep in found:
        key = f"{os.path.abspath(f)}|{os.path.getsize(f)}"
        if key in seen or not _stable(f):
            continue
        store.add_job(_new_job(kind, nm, path=f, episode=ep))
        with store._lock:
            store.state()["inbox_seen"].append(key)
            store.state()["inbox_seen"] = store.state()["inbox_seen"][-5000:]
            store.save()
        store.log("Задания", f"из inbox: {KIND_NAMES[kind]} {nm} {ep}".strip())
        n += 1
    return n


# ---------- плейлисты и каналы ----------
_CHANNEL_ROOT = re.compile(r"^(https?://(?:www\.|m\.)?youtube\.com/(?:@[^/?#]+|channel/[^/?#]+|c/[^/?#]+|user/[^/?#]+))/?(?:featured)?/?$",
                           re.I)


def looks_like_playlist(url):
    """Плейлист / канал YouTube, плейлист VK Видео или Rutube."""
    u = str(url).lower()
    return bool(
        "list=" in u or "/playlist" in u or _CHANNEL_ROOT.match(str(url))
        or re.search(r"youtube\.com/(@|channel/|c/|user/)[^/]+/(videos|shorts|streams)", u)
        or "rutube.ru/plst/" in u or "rutube.ru/channel/" in u or "/video/playlist" in u or "vkvideo.ru/@" in u)


def normalize_playlist_url(url):
    m = _CHANNEL_ROOT.match(str(url).strip())
    return m.group(1) + "/videos" if m else str(url).strip()  # канал целиком → его вкладка «Видео»


def _entry_url(e):
    u = e.get("url") or e.get("webpage_url") or ""
    if u and not u.startswith("http"):
        ie = (e.get("ie_key") or "").lower()
        if ie.startswith("youtube") or re.match(r"^[\w-]{11}$", u):
            u = f"https://www.youtube.com/watch?v={u}"
        else:
            u = e.get("webpage_url") or ""
    return u


def expand_playlist(job, cfg):
    """Ссылка на плейлист или канал → отдельное задание на каждое видео.
    Возвращает (добавлено, название плейлиста) или None, если ссылка — одно видео."""
    try:
        import yt_dlp
    except ImportError as e:
        raise RuntimeError("yt-dlp не установлен: pip install yt-dlp") from e
    limit = int(cfg.get("sources", {}).get("playlist_max", 30) or 0)
    opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True, "skip_download": True,
            "noplaylist": False}
    url = normalize_playlist_url(job["url"])
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        entries = list(info.get("entries") or []) if info.get("_type") in ("playlist", "multi_video") else []
        # канал без вкладки может вернуть список вкладок (Видео, Shorts, Трансляции) — берём «Видео»
        if entries and all(e.get("_type") == "url" and "/watch" not in str(e.get("url")) and
                           ("tab" in str(e.get("ie_key")).lower() or "playlist" in str(e.get("ie_key")).lower())
                           for e in entries):
            tab = next((e for e in entries if str(e.get("url", "")).rstrip("/").endswith("/videos")), entries[0])
            info = ydl.extract_info(tab["url"], download=False)
            entries = list(info.get("entries") or [])
    if not entries:
        return None
    pl_title = info.get("title") or ""
    pl_author = info.get("channel") or info.get("uploader") or ""
    with store._lock:
        known = set()
        for j in store.state()["jobs"]:
            known.add(j.get("url"))
            known.add((j.get("meta") or {}).get("source_url"))
    user_meta = {k: v for k, v in (job.get("meta") or {}).items() if v and k != "source_url"}
    added = 0
    for i, e in enumerate(entries, 1):
        if limit and added >= limit:
            break
        eu = _entry_url(e)
        title = e.get("title") or ""
        if not eu or eu in known or title in ("[Private video]", "[Deleted video]"):
            continue
        idx = int(e.get("playlist_index") or i)
        if job["kind"] == "series":
            nj = _new_job("series", job.get("name") or pl_title or "Сериал", url=eu, episode=f"E{idx:02d}")
        else:
            nj = _new_job("video", title or job.get("name") or "", url=eu)
        nj.update({k: job[k] for k in ("layout", "ad") if k in job})
        nj["whole_playlist"] = False
        nj["playlist"] = pl_title
        nj["parent"] = job["id"]
        meta = {"video_title": title, "author": e.get("channel") or e.get("uploader") or pl_author, "source_url": eu}
        nj["meta"] = {**{k: v for k, v in meta.items() if v}, **user_meta}
        store.add_job(nj)
        known.add(eu)
        added += 1
    return added, pl_title


# ---------- скачивание по ссылке ----------
def _info_meta(e):
    """Автор, название, ссылка, сезон/серия — из данных yt-dlp."""
    m = {
        "video_title": e.get("title") or "",
        "author": e.get("channel") or e.get("uploader") or e.get("creator") or "",
        "source_url": e.get("webpage_url") or e.get("original_url") or "",
    }
    if e.get("series"):
        m["series"] = e["series"]
    if e.get("season_number"):
        m["season"] = str(e["season_number"])
    if e.get("episode_number"):
        m["episode"] = str(e["episode_number"])
    return {k: v for k, v in m.items() if v}


def _merge(job_meta, got):
    """Что ввёл человек — важнее того, что нашлось само."""
    return {**got, **{k: v for k, v in (job_meta or {}).items() if v}}


# если YouTube отвечает 403 — пробуем скачать «другим клиентом» (как с телевизора, с телефона…)
YT_CLIENTS = [None, ["tv", "web_safari"], ["mweb"], ["web_embedded", "tv_simply"], ["android_vr"]]
RETRY_MIN = 20     # через сколько минут повторить задание, если скачать не вышло
RETRY_TIMES = 3


def blocked_error(e):
    t = str(e).lower()
    return any(x in t for x in ("403", "forbidden", "429", "too many requests", "sign in to confirm",
                                 "unable to download video data", "timed out", "connection reset"))


def download(job, cfg):
    """Скачивает видео (или плейлист — для сериала) через yt-dlp. Возвращает [(путь, название, номер)]."""
    try:
        import yt_dlp
    except ImportError as e:
        raise RuntimeError("yt-dlp не установлен: pip install yt-dlp") from e
    h = int(cfg.get("sources", {}).get("download_quality", 1080))
    out_dir = os.path.join(store.DOWNLOADS, job["id"])
    os.makedirs(out_dir, exist_ok=True)

    def hook(d):
        if store.stopped(job["id"]):
            raise store.Cancelled()
        if store.paused():
            store.update_job(job["id"], stage="на паузе")
            store.wait_if_paused(job["id"])
        if d.get("status") == "downloading":
            tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if tot:
                store.update_job(job["id"], stage="скачиваю", progress=round(d.get("downloaded_bytes", 0) * 100 / tot))

    opts = {
        "format": f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": os.path.join(out_dir, "%(playlist_index|)s%(playlist_index& - |)s%(title).80B [%(id)s].%(ext)s"),
        "noplaylist": job["kind"] != "series" or job.get("whole_playlist") is False,
        "quiet": True, "no_warnings": True, "noprogress": True,
        "progress_hooks": [hook],
        "windowsfilenames": True,
        "retries": 10, "fragment_retries": 10,
        "http_chunk_size": 10 * 1024 * 1024,  # кусками — YouTube реже отвечает 403 на длинную закачку
    }
    if store.FFMPEG:
        opts["ffmpeg_location"] = store.FFMPEG
    info = None
    for n, clients in enumerate(YT_CLIENTS):
        o = dict(opts)
        if clients:
            o["extractor_args"] = {"youtube": {"player_client": clients}}
        try:
            with yt_dlp.YoutubeDL(o) as ydl:
                info = ydl.extract_info(job["url"], download=True)
            break
        except store.Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            drm = "drm" in str(e).lower()
            if drm and n == len(YT_CLIENTS) - 1:
                raise RuntimeError("YouTube отдаёт это видео только с защитой от копирования (DRM) — скачать его нельзя. "
                                   "Найди эту серию или сезон у другого канала или добавь свой файл.") from e
            if not (blocked_error(e) or drm) or n == len(YT_CLIENTS) - 1:
                raise
            store.log("Задания", f"YouTube не отдал видео ({str(e)[:80]}) — пробую по-другому ({n + 2} из {len(YT_CLIENTS)})")
            time.sleep(3)
    entries = info.get("entries") if info.get("_type") == "playlist" or "entries" in info else None
    items = [e for e in (entries or [info]) if e]
    out = []
    for i, e in enumerate(items, 1):
        fp = None
        for rd in e.get("requested_downloads") or []:
            fp = rd.get("filepath") or rd.get("_filename")
        fp = fp or e.get("filepath") or e.get("_filename")
        if fp and os.path.exists(fp):
            out.append((fp, e.get("title") or os.path.basename(fp), e.get("playlist_index") or i, _info_meta(e)))
    if not out:  # запасной вариант — всё, что появилось в папке
        out = [(f, os.path.splitext(os.path.basename(f))[0], i, {}) for i, f in enumerate(videos_in(out_dir), 1)]
    if not out:
        raise RuntimeError("не удалось скачать видео")
    series_title = info.get("title") if entries else None
    return out, series_title


# ---------- выполнение ----------
def _ep(im, idx):
    if im.get("season") and im.get("episode"):
        return f"S{int(im['season']):02d}E{int(im['episode']):02d}"
    return f"E{int(im.get('episode') or idx):02d}"


_now = {"jid": None, "tid": None}  # какое задание сейчас в работе и в каком потоке


def recover():
    """При запуске: прерванные задания — снова в очередь, недоотменённые — отменены."""
    with store._lock:
        for j in store.state()["jobs"]:
            if j["status"] in ("queued", "working") and (j.get("cancel") or j.get("stop")):
                j.update(status="cancelled", stage="отменено", stop=True)
            elif j["status"] == "working":
                j.update(status="queued", stage="в очереди (было прервано)", progress=0)
            j.pop("cancel", None)
        store.save()


def cancel(jid):
    """Отменяет сразу: в списке — тут же «отменено», а то, что успело начаться, останавливается."""
    with store._lock:
        j = store.get_job(jid)
        if not j or j["status"] not in ("queued", "working"):
            return False
        j.update(status="cancelled", stage="отменено", stop=True, finished=time.strftime("%Y-%m-%d %H:%M"))
        if not j.get("started") and _now["jid"] != jid:  # ещё не начиналось — просто убираем из списка
            store.state()["jobs"] = [x for x in store.state()["jobs"] if x["id"] != jid]
        store.save()
    store.log("Задания", f"отменено: «{j.get('name') or j.get('url')}» {j.get('episode') or ''}".rstrip())
    tid = _now["tid"] if _now["jid"] == jid else None
    if tid:
        import ctypes
        from . import winproc
        # будим обработчик, даже если он ждёт ответа нейросети или ffmpeg
        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), ctypes.py_object(store.Cancelled))
        winproc.kill_children(tid)
    return True


def run_job(job, cfg):
    _now.update(tid=threading.get_ident(), jid=job["id"])
    try:
        _run_job(job, cfg)
    except store.Cancelled:
        pass
    finally:
        _now.update(jid=None, tid=None)
        from . import pipeline
        pipeline.status.update(current="", question=None)


def _run_job(job, cfg):
    from . import pipeline
    jid = job["id"]
    store.update_job(jid, status="working", stage="начинаю", progress=0, error="", started=True)
    try:
        if job.get("url") and not job.get("path") and job.get("whole_playlist", True) \
                and looks_like_playlist(job["url"]):
            store.update_job(jid, stage="читаю плейлист", progress=0)
            res = expand_playlist(job, cfg)
            if res is not None:
                n, title = res
                store.update_job(jid, name=job.get("name") or title, status="done", stage=f"плейлист «{title}»: добавлено видео — {n}"
                                 if title else f"плейлист: добавлено видео — {n}", progress=100, clips=0,
                                 is_playlist=True, finished=time.strftime("%Y-%m-%d %H:%M"))
                store.log("Задания", f"плейлист {title or job['url']}: добавлено {n} видео")
                pipeline.status["current"] = ""
                return
        if job.get("url") and not job.get("path"):
            store.update_job(jid, stage="скачиваю", progress=0)
            files, playlist_title = download(job, cfg)
            if job["kind"] == "series" and len(files) > 1:
                # плейлист = сериал: первое видео — в это задание, остальные — новыми заданиями
                nm = job["name"] or playlist_title or "Сериал"
                um = {k: v for k, v in (job.get("meta") or {}).items() if k != "source_url"}
                for fp, title, idx, im in files[1:]:
                    nj = _new_job("series", nm, path=fp, episode=_ep(im, idx))
                    nj.update({k: job[k] for k in ("layout", "ad") if k in job})
                    nj["meta"] = _merge(um, im)
                    store.add_job(nj)
                job = store.update_job(jid, name=nm, path=files[0][0], episode=_ep(files[0][3], files[0][2]),
                                       meta=_merge(um, files[0][3]))
            else:
                fp, title, _, im = files[0]
                job = store.update_job(jid, name=job["name"] or title, path=fp,
                                       episode=job.get("episode") or (episode_of(fp) if job["kind"] == "series" else ""),
                                       meta=_merge(job.get("meta"), im))
        if not job.get("path") or not os.path.exists(job["path"]):
            raise RuntimeError("файл не найден: " + str(job.get("path")))
        n = pipeline.process_file(job["path"], job["kind"], job["name"], cfg=cfg, episode=job.get("episode", ""),
                                  caption=_caption(job["kind"], job["name"], job.get("episode", ""), cfg), job_id=jid,
                                  layout=job.get("layout"), ad=job.get("ad"), meta=job.get("meta"))
        store.update_job(jid, status="done", stage="готово", progress=100, clips=n,
                         finished=time.strftime("%Y-%m-%d %H:%M"))
    except store.LowMemory as e:
        store.update_job(jid, status="queued", stage="ждёт память — нажми «Продолжить»", progress=0)
        store.low_memory_pause(e)
    except store.Cancelled:
        return
    except Exception as e:  # noqa: BLE001
        if store.stopped(jid):
            return
        tries = int(job.get("tries") or 0)
        if job.get("url") and not job.get("path") and blocked_error(e) and tries < RETRY_TIMES:
            # временная блокировка скачивания — задание само повторится позже, остальные идут дальше
            store.update_job(jid, status="queued", tries=tries + 1, retry_at=time.time() + RETRY_MIN * 60,
                             stage=f"не скачалось — повтор в {time.strftime('%H:%M', time.localtime(time.time() + RETRY_MIN * 60))}",
                             error=str(e)[:300])
            store.log("Задания", f"не скачалось «{job.get('name') or job.get('url')}» {job.get('episode') or ''}: "
                                 f"повторю через {RETRY_MIN} мин (попытка {tries + 1} из {RETRY_TIMES})")
        else:
            store.update_job(jid, status="error", stage="ошибка", error=str(e)[:300])
            store.log("Задания", f"ошибка «{job.get('name') or job.get('url')}»: {str(e)[:200]}")
    pipeline.status["current"] = ""


def run_next(cfg):
    """Берёт следующее задание из очереди. True — если что-то обработали."""
    from . import pipeline
    try:
        scan_inbox(cfg)
    except Exception as e:  # noqa: BLE001
        store.log("Задания", f"ошибка чтения inbox: {e}")
    if not cfg["montage"].get("enabled", True):
        return False
    with store._lock:
        # после перезапуска «в работе» = прерванное — запускаем заново
        now = time.time()
        queue = [j for j in store.state()["jobs"] if j["status"] in ("queued", "working") and j["id"] not in _resolving
                 and float(j.get("retry_at") or 0) <= now]
    if not queue:
        return False
    job = queue[0]
    pipeline.status["montage"] = f"нарезает: {KIND_NAMES.get(job['kind'], '')} {job.get('name') or ''}".strip()
    run_job(job, cfg)
    return True
