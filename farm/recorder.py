"""Запись Twitch-стримов: streamlink -> ffmpeg режет поток на куски по N минут."""
import os
import shutil
import subprocess
import threading
import time

from . import store

_procs = {}


def free_gb(path=store.ROOT):
    return shutil.disk_usage(path).free / 1e9


def parse_streamer(text):
    """Ник или ссылка -> {"channel", "url"?}. Twitch: twitch.tv/ник (любой вид ссылки).
    Другие площадки (Kick, YouTube Live и т.п.) — сохраняется ссылка, запись через streamlink."""
    import re
    from urllib.parse import urlparse
    t = str(text).strip().strip("/")
    if not t:
        raise ValueError("вставь ссылку на канал или ник")
    if not re.match(r"^https?://", t, re.I) and "." in t.split("/")[0]:
        t = "https://" + t
    if re.match(r"^https?://", t, re.I):
        u = urlparse(t)
        host = u.netloc.lower().removeprefix("www.").removeprefix("m.")
        parts = [x for x in u.path.split("/") if x]
        if host.endswith("twitch.tv"):
            if not parts or parts[0] in ("videos", "directory", "search", "settings"):
                raise ValueError("в ссылке нет канала: нужна ссылка вида twitch.tv/ник")
            return {"channel": parts[0].lower()}
        name = re.sub(r"[^\w.-]", "", (parts[0] if parts else host).lstrip("@"))[:40] or "stream"
        return {"channel": name, "url": t}
    if not re.match(r"^[A-Za-z0-9_]{2,40}$", t):
        raise ValueError("не похоже на ник Twitch — вставь ссылку на канал")
    return {"channel": t.lower()}


def stream_url(s):
    return s.get("url") or f"https://twitch.tv/{s['channel']}"


def _open_stream(url, quality, info=None):
    """Открывает поток через streamlink (библиотекой — работает и внутри exe).
    Возвращает файловый объект или None, если стример не в эфире."""
    from streamlink import Streamlink
    info = info if info is not None else {}
    session = Streamlink()
    _quiet_segments()
    # медленный интернет: качаем кусочки параллельно, пробуем дольше и держим запас от прямого эфира
    for k, v in (("stream-segment-threads", 3), ("stream-segment-attempts", 6), ("stream-segment-timeout", 15.0),
                 ("hls-live-edge", 6)):
        try:
            session.set_option(k, v)
        except Exception:  # noqa: BLE001  (в другой версии streamlink опции может не быть)
            pass
    try:  # streamlink 6+: опции плагина (без рекламных вставок)
        from streamlink.options import Options
        _name, plugin_cls, resolved = session.resolve_url(url)
        opts = Options()
        opts.set("disable-ads", True)
        plugin = plugin_cls(session, resolved, opts)
    except (ImportError, TypeError):  # старый streamlink
        plugin = None
    streams = plugin.streams() if plugin else session.streams(url)
    if not streams:
        return None
    try:  # название стрима и автор — для описания роликов
        if plugin:
            info["title"] = plugin.get_title() or ""
            info["author"] = plugin.get_author() or ""
    except Exception:  # noqa: BLE001
        pass
    for q in str(quality or "best").split(","):
        q = q.strip()
        if q in streams:
            return streams[q].open()
    return streams["best"].open() if "best" in streams else None


_lost = {"n": 0, "t": 0.0, "on": False}


def _quiet_segments():
    """Вместо длинных ссылок streamlink — короткая строка в логе, не чаще раза в 5 минут."""
    import logging
    if _lost["on"]:
        return
    _lost["on"] = True

    class _Seg(logging.Filter):
        def filter(self, rec):
            if not rec.getMessage().startswith("Failed to fetch segment"):
                return True
            _lost["n"] += 1
            if time.time() - _lost["t"] > 300:
                store.log("Запись", f"не успел скачать кусочков эфира: {_lost['n']} (по ~2 с, медленный интернет) — "
                                    "запись продолжается")
                _lost.update(n=0, t=time.time())
            return False

    logging.getLogger("streamlink.stream.hls.hls").addFilter(_Seg())
    logging.getLogger("streamlink.stream.hls").addFilter(_Seg())


def record_once(channel, cfg, url=None):
    """Пытается записать стрим. Возвращает True, если стрим шёл."""
    rc = cfg["record"]
    out_dir = os.path.join(store.RECORDS, channel)
    os.makedirs(out_dir, exist_ok=True)
    pattern = os.path.join(out_dir, f"{channel}_%Y%m%d_%H%M%S.ts")
    st = store.state()["recorders"].setdefault(channel, {})
    st.update(status="проверяет эфир")
    info = {}
    src = _open_stream(url or f"https://twitch.tv/{channel}", rc.get("quality", "best"), info)
    if src is None:
        return False
    st.update(title=info.get("title", ""), author=info.get("author", ""))
    ff = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy",
         "-f", "segment", "-segment_time", str(int(rc.get("chunk_minutes", 10)) * 60),
         "-reset_timestamps", "1", "-strftime", "1", pattern],
        stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    _procs[channel] = (src, ff)
    started = time.time()
    st.update(status="запись", since=time.strftime("%H:%M"))
    store.log("Запись", f"{channel}: стрим идёт, записываю")
    try:
        while True:
            data = src.read(256 * 1024)
            if not data:
                break
            ff.stdin.write(data)
    except Exception as e:  # noqa: BLE001  (стрим оборвался или запись остановили)
        if channel in _procs:
            store.log("Запись", f"{channel}: поток прервался ({str(e)[:80]})")
    finally:
        for closer in (src.close, ff.stdin.close):
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass
        ff.wait()
        _procs.pop(channel, None)
    store.log("Запись", f"{channel}: стрим закончился, записано {int((time.time() - started) / 60)} мин")
    return True


def loop(channel):
    store.log("Запись", f"{channel}: слежу за стримом")
    while True:
        cfg = store.config()
        s = next((x for x in cfg.get("streamers", []) if x["channel"] == channel), None)
        st = store.state()["recorders"].setdefault(channel, {})
        if not s:
            st.update(status="удалён")
            return
        if not cfg["record"].get("enabled", True) or not s.get("enabled", True):
            st.update(status="выключено")
            time.sleep(10)
            continue
        if free_gb() < cfg["cleanup"].get("min_free_gb", 10):
            st.update(status="мало места на диске")
            store.log("Запись", "Мало места на диске, запись на паузе")
            time.sleep(120)
            continue
        st.update(status="ждёт стрим", checked=time.strftime("%H:%M"))
        try:
            record_once(channel, cfg, stream_url(s))
        except Exception as e:  # noqa: BLE001
            store.log("Запись", f"{channel}: ошибка {e}")
        st.update(status="ждёт стрим", checked=time.strftime("%H:%M"))
        time.sleep(cfg["record"].get("check_every_sec", 60))


_threads = {}


def start_all():
    for s in store.config().get("streamers", []):
        ch = s["channel"]
        if ch not in _threads or not _threads[ch].is_alive():
            t = threading.Thread(target=loop, args=(ch,), daemon=True)
            t.start()
            _threads[ch] = t


def stop(channel):
    p = _procs.pop(channel, None)
    if p:
        src, ff = p
        try:
            src.close()
        finally:
            ff.terminate()
