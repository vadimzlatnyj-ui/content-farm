"""Монтаж: берёт готовые куски стрима, находит моменты и собирает шортсы."""
import glob
import math
import os
import random
import re
import subprocess
import threading
import time
import uuid

from . import compose, highlights, store, zalip, zalipgen

_pool_lock = threading.Lock()
work_lock = threading.Lock()  # тяжёлая обработка (распознавание + сборка) — по одному файлу за раз
status = {"montage": "ожидание", "pool": "", "current": "", "question": None}
_answers = {}


def ask_ai_fail(title, reason, progress=None):
    """Показывает в панели вопрос «нейросеть не отвечает — продолжить по звуку?» и ждёт ответа.
    → "loud" (продолжить по звуку) или "retry" (попробовать нейросеть снова).
    Пока ждём, задание можно отменить кнопкой «Отменить»."""
    qid = uuid.uuid4().hex[:8]
    status["question"] = {"id": qid, "title": title, "reason": reason, "file": status.get("current", "")}
    try:
        n = 0
        while True:
            ans = _answers.pop(qid, None)
            if ans in ("loud", "retry"):
                store.log("Монтаж", "продолжаю по звуку" if ans == "loud" else "пробую нейросеть снова")
                return ans
            if progress and n % 5 == 0:
                progress("ждёт ответа: нейросеть не отвечает", 0)  # отменённое задание здесь остановится
            n += 1
            time.sleep(1)
    finally:
        status["question"] = None


def answer_question(qid, ans):
    q = status.get("question")
    if not q or q["id"] != qid:
        return False
    _answers[qid] = ans
    return True


highlights.ask_on_ai_fail = ask_ai_fail


# ---------- залипалки ----------
def pool_items(presets=None):
    """Нарисованные залипалки; presets — только этих видов (по началу имени файла)."""
    items = zalipgen.pool_files(only_allowed=False)
    if presets:
        items = [p for p in items if os.path.basename(p).split("_")[0] in presets]
    return items


def own_items():
    """Свои залипалки: любые видео из assets/my_zalip (геймплей, паркур, слаймы и т.п.)."""
    return [p for p in sorted(glob.glob(os.path.join(store.OWN_ZALIP, "*")))
            if p.lower().endswith((".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"))]


_dur_cache = {}


def video_duration(path):
    if path not in _dur_cache:
        r = subprocess.run(["ffmpeg", "-i", path], capture_output=True, text=True, errors="ignore")
        m = re.search(r"Duration: (\d+):(\d+):(\d+\.?\d*)", r.stderr)
        _dur_cache[path] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
    return _dur_cache[path]


def enabled_presets(cfg):
    return zalipgen.enabled_kinds(cfg)


def rebuild_pool():
    """Удаляет автоматически нарисованные залипалки (кроме отрендеренных вручную) и рисует новые."""
    with _pool_lock:
        for p in zalipgen.pool_files(only_allowed=False):
            if zalipgen.parse_pool_name(p)[1] != "man":
                zalipgen._remove(p)
    ensure_pool()


def ensure_pool(cfg=None):
    """Дорисовывает пул до zalip.pool_size: поровну по разрешённым пресетам и шаблонам."""
    cfg = cfg or store.config()
    z = cfg["zalip"]
    with _pool_lock:
        sources = zalipgen.pool_sources(cfg)
        if z.get("source", "mix") == "own" or not sources:
            status["pool"] = (f"свои: {len(own_items())} шт." if z.get("source", "mix") == "own"
                              else "напряжённые — рисуются под каждый ролик")
            return
        size = int(z.get("pool_size", 8))
        made = 0
        while True:
            have = zalipgen.pool_files(cfg)
            if len(have) >= size:
                break
            counts = {}
            for f in have:
                counts[zalipgen.parse_pool_name(f)] = counts.get(zalipgen.parse_pool_name(f), 0) + 1
            low = min(counts.get((p, t), 0) for p, t, _ in sources)
            preset, tag, tparams = random.choice([s for s in sources if counts.get((s[0], s[1]), 0) == low])
            if tparams is None:
                params = chroma_params(zalip.randomize(preset, palettes=z.get("palettes")), cfg)
            else:
                params = zalip.jitter(preset, tparams) if z.get("vary", True) else dict(tparams)
            status["pool"] = f"рисую залипалку {len(have) + 1}/{size}"
            zalipgen.render_one(preset, params, tag, z.get("pool_seconds", 90))
            made += 1
            store.log("Залипалки", f"готова: {zalip.PRESET_NAMES[preset]}" + (" (шаблон)" if tparams else ""))
        status["pool"] = f"{len(zalipgen.pool_files(cfg))} шт." + (f" + свои {len(own_items())}" if own_items() else "")


_last_zalip = []

# ---------- залипалки-хромакей: фото/видео в стенках ----------
FILL_DIR = "assets/zalip_fill"
_green_cache = {}


def fill_files(cfg=None):
    """Фото и видео для стенок залипалок-хромакеев (папка assets/zalip_fill)."""
    from . import compose
    cfg = cfg or store.config()
    p = cfg["zalip"].get("fill") or FILL_DIR
    p = p if os.path.isabs(p) else os.path.join(store.ROOT, p)
    if os.path.isfile(p):
        return [p]
    if not os.path.isdir(p):
        return []
    ext = compose.FILL_IMAGE_EXT + compose.FILL_VIDEO_EXT
    return sorted(os.path.join(p, n) for n in os.listdir(p) if n.lower().endswith(ext) and not n.startswith("."))


def is_chroma(video):
    """Залипалка-хромакей? Наши помечены в имени файла (_chroma), свои видео проверяем по кадрам."""
    if "_chroma" in os.path.basename(video).lower():
        return True
    try:
        key = (video, os.path.getmtime(video))
    except OSError:
        return False
    if key in _green_cache:
        return _green_cache[key]
    import numpy as np
    dur = video_duration(video) or 10
    hits = 0
    for f in (0.2, 0.5, 0.8):
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur * f:.2f}", "-i", video, "-frames:v", "1",
                            "-vf", "scale=160:144", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
        if len(r.stdout) != 160 * 144 * 3:
            continue
        a = np.frombuffer(r.stdout, np.uint8).reshape(-1, 3).astype(np.int16)
        green = (a[:, 1] > 200) & (a[:, 0] < 60) & (a[:, 2] < 60)
        hits += green.mean() > 0.01  # своё видео с зелёным экраном: хотя бы 1% кадра
    _green_cache[key] = hits >= 2
    return _green_cache[key]


def pick_fill(video, cfg):
    """Фото/видео для стенок, если залипалка — хромакей. Нет своих файлов — мягкий градиент."""
    if not video or not is_chroma(video):
        return None
    fs = fill_files(cfg)
    if fs:
        return random.choice(fs)
    store.log("Залипалки", "залипалка-хромакей, но нет фото/видео для стенок — пока градиент; "
                          "добавь свои в генераторе залипалок")
    return "gradient"


def want_backdrop(video, cfg):
    """Показывать ли под залипалкой размытый ролик: auto — у пресетов, которым это идёт, all — у всех, none."""
    mode = str(cfg["zalip"].get("backdrop", "auto"))
    if mode == "none" or not video or is_chroma(video) or video in own_items():
        return False
    return mode == "all" or "layers" in os.path.basename(video)


def chroma_params(params, cfg):
    """Случайные залипалки становятся хромакеем с вероятностью zalip.fill_chance (если есть фото/видео)."""
    if params.get("palette") != "chroma" and fill_files(cfg) and \
            random.random() < float(cfg["zalip"].get("fill_chance", 0)):
        params = {**params, "palette": "chroma"}
    return params


def drama_zalip(duration, cfg, source):
    """«Почти победа» для любого пресета: напряжение, когда шарик рядом с выходом или шипом
    (замедление, приближение, сердцебиение)."""
    preset, _tag, tparams = source
    z = cfg["zalip"]
    if tparams is None:
        params = chroma_params(zalip.randomize(preset, palettes=z.get("palettes")), cfg)
    else:
        params = zalip.jitter(preset, tparams) if z.get("vary", True) else dict(tparams)
    d = os.path.join(store.DATA, "tmp_zalip")
    os.makedirs(d, exist_ok=True)
    now = time.time()
    for f in glob.glob(os.path.join(d, "*")):  # старые временные залипалки
        try:
            if now - os.path.getmtime(f) > 3 * 3600:
                os.remove(f)
        except OSError:
            pass
    name = os.path.join(d, f"{preset}_{uuid.uuid4().hex[:6]}" + ("_chroma" if params.get("palette") == "chroma" else ""))
    status["current"] = (status.get("current") or "") + " · рисую залипалку"
    zalip.render(name + ".mp4", preset, seconds=duration + 0.2, params=params,
                 seed=random.randint(0, 10 ** 6), wav_path=name + ".wav", drama=True)
    return name + ".mp4", 0.0, name + ".wav", False


def pick_zalip(duration, cfg):
    """(видео, с какой секунды, wav отскоков или None, зациклить?) — случайная залипалка,
    по возможности не та, что была в последних роликах."""
    src = cfg["zalip"].get("source", "mix")
    # «Почти победа» — правило для всех нарисованных залипалок, а не доля роликов
    srcs = zalipgen.allowed_sources(cfg) if src != "own" and cfg["zalip"].get("drama", True) else []
    drama = [x for x in srcs if getattr(zalip.CLASSES.get(x[0]), "DRAMA", False)]
    if drama and (src == "generated" or random.random() < len(drama) / (len(srcs) + len(own_items()))):
        return drama_zalip(duration, cfg, random.choice(drama))
    items = [] if src == "own" else zalipgen.pool_files(cfg)
    own = own_items() if src in ("mix", "own") else []
    if not items and not own:
        ensure_pool(cfg)
        items = zalipgen.pool_files(cfg) or pool_items()
    if not items and not own:
        raise RuntimeError("нет залипалок: включи хотя бы один вид или положи свои видео в assets\\my_zalip")
    allv = items + own
    fresh = [v for v in allv if v not in _last_zalip] or allv
    v = random.choice(fresh)
    _last_zalip.append(v)
    del _last_zalip[:-max(1, len(allv) // 2)]
    if v in own:
        total = video_duration(v)
        start = random.uniform(0, max(0, total - duration - 0.5)) if total > duration + 1 else 0.0
        return v, start, None, total < duration + 0.5
    total = video_duration(v) or float(cfg["zalip"].get("pool_seconds", 90))
    if total < duration + 0.5:  # короткая залипалка — зацикливаем, звук отскоков не накладываем
        return v, 0.0, None, True
    start = random.uniform(0, max(0, total - duration - 0.5))
    wav = v[:-4] + ".wav"
    return v, start, wav if os.path.exists(wav) else None, False


# ---------- монтаж ----------
def ad_settings(cfg, force=False):
    a = cfg.get("ad", {})
    if not a.get("enabled") and not force:
        return None
    from . import ads
    out = dict(a)
    for k, default in (("image", "assets/ad_banners"), ("midroll", "assets/ad_midrolls")):
        v = a.get(k)
        if a.get("id", "main") in ("main", "own") and not ads.resolve(v) and ads.resolve(default):  # старый путь из config.yaml не найден — берём встроенные
            v = default
        if v and not os.path.isabs(v):
            out[k] = os.path.join(store.ROOT, v)
    return out


def make_short(out, top_video, start, duration, title, subs, cfg, layout="split", ad=None, zalip_src=None,
               bleeps=None, kind=None, peak=None):
    """ad: True/False — реклама в этом ролике; None — как в настройках.
    Реклама ставится по регламенту (ads.plan): баннер, мидролл со стоп-кадром или свой интервал."""
    from . import ads
    ad_cfg = ad_settings(cfg) if ad is None else (ad_settings(cfg, force=True) if ad else None)
    if ad_cfg:  # из папки с несколькими баннерами / мидроллами берём по одному на ролик
        ad_cfg = {**ad_cfg, "image": ads.pick(ad_cfg.get("image")), "midroll": ads.pick(ad_cfg.get("midroll"))}
    pl = ads.plan(duration, ad_cfg, peak, subs)
    if ad_cfg and pl["banner"] and not ad_cfg.get("image") and ad_cfg.get("id", "main") not in ("main", "own"):
        pl["banner"] = None  # у своей рекламы нет баннера — заглушку не ставим
    if not cfg["montage"].get("title_on_video", False):
        title = ""  # название остаётся в описании, но не пишется поверх видео
    ad_c = None
    if pl["banner"]:
        ad_c = {**ad_cfg, "_from": pl["banner"]["from"], "_to": pl["banner"]["to"]}
    mid = pl["midroll"]
    target = out[:-4] + ".base.mp4" if mid else out
    fit = "crop"
    if kind == "stream" and cfg["montage"].get("stream_fit", "whole") == "whole":
        fit = "whole"  # стрим: кадр целиком — лицо стримера (вебка в углу) не обрезается
        if layout == "crop":
            layout = "full"
    if layout in ("full", "crop"):
        compose.compose(target, None, top_video, top_start=start, duration=duration, title=title,
                        subtitles=subs, ad=ad_c, family=cfg.get("font", "Montserrat"), layout=layout, bleeps=bleeps)
    else:
        zv, zs, zw, loop = zalip_src or pick_zalip(duration, cfg)
        vol = float(cfg["zalip"].get("ping_volume", 0.15))
        compose.compose(target, zv, top_video, top_start=start, duration=duration, title=title,
                        subtitles=subs, ad=ad_c, bottom_start=zs, bottom_loop=loop,
                        pings_wav=zw if vol > 0 else None, ping_volume=vol, family=cfg.get("font", "Montserrat"),
                        bottom_fill=pick_fill(zv, cfg), bleeps=bleeps, top_fit=fit,
                        backdrop=bool(top_video) and want_backdrop(zv, cfg))
    if mid:
        try:
            pts = pl.get("drops") or [mid["at"]]
            cur = target
            for i, at in enumerate(reversed(pts)):  # с конца — чтобы секунды остальных вставок не съехали
                nxt = out if i == len(pts) - 1 else f"{target[:-4]}.{i}.mp4"
                try:
                    ads.insert_midroll(cur, nxt, at, mid["file"], ad_cfg, layout_full=layout in ("full", "crop"))
                finally:
                    if cur != target and os.path.exists(cur):
                        os.remove(cur)
                cur = nxt
        finally:
            if os.path.exists(target):
                os.remove(target)
    return out


def safe_name(name):
    bad = '<>:"/\\|?*'
    out = "".join("_" if c in bad or ord(c) < 32 else c for c in str(name)).strip(" .")
    return out[:60] or "video"


def process_chunk(path, streamer, cfg=None):
    """Кусок записанного стрима (или любой файл из командной строки)."""
    cfg = cfg or store.config()
    s_cfg = next((s for s in cfg.get("streamers", []) if s["channel"] == streamer), {})
    from . import recorder
    rec = store.state().get("recorders", {}).get(streamer, {})
    meta = {"streamer": streamer, "author": rec.get("author") or streamer, "source_url": recorder.stream_url(s_cfg) if s_cfg else "",
            "video_title": rec.get("title", "")}
    return process_file(path, "stream", streamer, cfg=cfg, caption=s_cfg.get("caption", ""), meta=meta)


def process_file(path, kind, name, cfg=None, episode="", caption="", job_id=None, layout=None, ad=None, meta=None):
    """Находит моменты в файле и собирает шортсы. kind: stream / video / series.
    layout / ad — настройки только для этого задания (None — как в общих настройках)."""
    with work_lock:
        return _process_file(path, kind, name, cfg or store.config(), episode, caption, job_id, layout, ad, meta)


def base_meta(kind, name, episode, path):
    """Что известно о ролике без интернета: сериал, сезон/серия, название видео."""
    from . import describe
    meta = {}
    if kind == "series":
        meta["series"] = name
        meta["season"], meta["episode"] = describe.split_episode(episode)
    elif kind == "stream":
        meta["streamer"] = name
    else:
        meta["video_title"] = name or os.path.splitext(os.path.basename(path))[0]
    return meta


def streamer_for(cfg, name, meta=None):
    """Стример из списка, к которому относится ролик: по нику, ссылке на канал или автору VOD/клипа."""
    meta = meta or {}
    url = str(meta.get("source_url") or "").lower()
    who = {str(name or "").lower().strip(), str(meta.get("author") or "").lower().strip(),
           str(meta.get("streamer") or "").lower().strip()}
    for s in cfg.get("streamers", []) or []:
        ch = str(s.get("channel") or "").lower()
        if ch and (ch in who or f"twitch.tv/{ch}" in url):
            return s
    return None


def apply_streamer(cfg, s):
    """ТЗ стримера: своя подсказка нейросети, длина роликов, свой баннер."""
    import copy
    cfg = copy.deepcopy(cfg)
    m = cfg["montage"]
    if s.get("brief"):
        m["brief"] = s["brief"]
    for k in ("clip_min", "clip_max"):
        try:
            if s.get(k):
                m[k] = int(s[k])
        except (TypeError, ValueError):
            pass
    if m["clip_max"] < m["clip_min"] + 5:
        m["clip_max"] = m["clip_min"] + 5
    if s.get("bleep") in (True, False):
        m["bleep"] = s["bleep"]
    if s.get("subtitles") is True:
        m["subtitles"] = True
    if s.get("banner"):  # свой баннер стримера — стандартный, на весь ролик
        cfg["ad"] = {**cfg.get("ad", {}), "image": s["banner"], "mode": "banner",
                     "chroma": "none" if str(s["banner"]).lower().endswith((".png", ".webp", ".gif")) else "auto"}
        if s.get("banner_width"):
            cfg["ad"]["width"] = int(s["banner_width"])
        # по умолчанию — сверху, на размытом фоне: так баннер не закрывает сам момент
        cfg["ad"]["position"] = s.get("banner_pos") or "top"
    return cfg


def _process_file(path, kind, name, cfg, episode, caption, job_id, layout_override=None, ad=None, meta=None):
    from . import describe
    meta = {**base_meta(kind, name, episode, path), **{k: v for k, v in (meta or {}).items() if v}}
    s = streamer_for(cfg, name, meta) if kind in ("stream", "video") else None
    if s:
        from . import recorder
        cfg = apply_streamer(cfg, s)
        if not layout_override and s.get("layout"):
            layout_override = s["layout"]
        caption = caption or s.get("caption", "")
        meta["streamer"] = s["channel"]
        meta["channel_url"] = recorder.stream_url(s)
        if s.get("hashtags"):
            meta["tags_extra"] = s["hashtags"]
        if s.get("desc_extra"):
            meta["desc_extra"] = s["desc_extra"]
        if s.get("brief"):
            store.log("Монтаж", f"{name}: режу по ТЗ стримера {s['channel']}")
    fname = os.path.basename(path)
    status["current"] = fname
    store.log("Монтаж", f"{name}: разбираю {fname}")
    if kind == "stream":
        layout = cfg["montage"].get("layout", "split")
        kw = {}
    else:
        sc = cfg.get("sources", {}).get(kind, {})
        layout = sc.get("layout", "full" if kind == "series" else "split")
        kw = {"count": sc.get("clips_per_10min", 2), "window": 600, "max_total": int(sc.get("max_clips", 0) or 0),
              "episode": episode}

    def progress(stage, frac):
        if store.paused():
            status["current"] = f"{fname}: на паузе"
            store.wait_if_paused(job_id)
        status["current"] = f"{fname}: {stage} {int(frac * 100)}%"
        if job_id:
            store.update_job(job_id, stage=stage, progress=round(frac * 100))

    if layout_override:
        layout = layout_override
    from . import adprofiles
    cands = adprofiles.candidates(cfg, "stream" if s else kind, name, meta, s, ad)
    if cands:
        store.log("Монтаж", f"{name}: реклама — " + ", ".join(p["name"] for p in cands))
    job_kind = kind
    if s and kind == "video":  # VOD или клип стримера — это стрим: описание со стримером и ссылкой на канал
        kind = "stream"
    made = 0
    group = safe_name(name)
    parts = long_parts(path) if job_kind != "stream" else [None]
    first, have = 0, []
    if len(parts) > 1:  # сезон или марафон одним файлом: режем по частям, ролики появляются по ходу
        was = (store.get_job(job_id) or {}).get("part_done") if job_id else None
        first = was if was is not None and was < len(parts) else 0
        if was is not None:  # часть прервали на середине — её готовые ролики второй раз не делаем
            have = [float(c.get("start") or 0) for c in store.state()["clips"] if c.get("source") == fname]
        store.log("Монтаж", f"{name}: длинное видео ({parts[-1][1] / 3600:.1f} ч) — режу частями по полчаса, их {len(parts)}"
                  + (f"; продолжаю с {first + 1}-й" if first else ""))
        if kw.get("max_total"):  # ограничение «с одного видео» считаем на каждые 2 часа
            kw["max_total"] = max(1, math.ceil(kw["max_total"] / 4))
    base_progress = progress
    for pi in range(first, len(parts)):
        part = parts[pi]
        if part:
            def progress(stage, frac, pi=pi):
                base_progress(f"часть {pi + 1} из {len(parts)}: {stage}", (pi + min(1.0, frac)) / len(parts))
            if job_id:
                store.update_job(job_id, part_done=pi)
        moments, transcript, dur = highlights.find_moments(path, cfg, name, kind, progress=progress, span=part,
                                                           part_n=(pi, len(parts)),
                                                           source_url=meta.get("source_url", ""), **kw)
        if have and pi == first:
            moments = [mo for mo in moments if all(abs(mo["start"] - h) > 10 for h in have)]
        for k, mo in enumerate(moments):
            progress("собираю ролики", k / max(1, len(moments)))
            cid = time.strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
            out_dir = os.path.join(store.CLIPS, group)
            os.makedirs(out_dir, exist_ok=True)
            from . import clipname
            out = clipname.path_for(out_dir, mo.get("title"), kind, name)
            d = mo["end"] - mo["start"]
            want_subs = cfg["montage"].get("subtitles", True)
            bleep_on = cfg["montage"].get("bleep")
            from . import bleep

            def subs_for(a, b, shift=0.0):
                ss = highlights.subtitle_lines(transcript, a, b) if want_subs else []
                if ss and bleep_on:
                    ss = bleep.mask_subs(ss)
                bb = bleep.intervals(transcript, a, b) if bleep_on else []
                return [(x + shift, y + shift, t) for x, y, t in ss], [(x + shift, y + shift) for x, y in bb]

            src, s0, total = path, mo["start"], d
            subs, bl = subs_for(mo["start"], mo["end"])
            tz = mo.get("teaser")
            peak = tz[0] - mo["start"] if tz else (mo["hook"] - mo["start"] if mo.get("hook") else None)
            tmp_hook = None
            if tz:  # хук: самый цепляющий миг — первым, потом момент с начала
                tmp_hook = out[:-4] + ".hook.mp4"
                try:
                    tl = compose.precut_teaser(path, tmp_hook, tz, mo["start"], d)
                    hs, hb = subs_for(tz[0], tz[1])
                    ms, mb = subs_for(mo["start"], mo["end"], tl)
                    subs, bl = hs + ms, hb + mb
                    src, s0, total = tmp_hook, 0.0, tl + d
                    peak += tl
                except store.LowMemory:
                    raise
                except Exception as e:  # noqa: BLE001
                    store.log("Монтаж", f"хук не получился ({str(e)[:80]}) — ролик без него")
                    tmp_hook = None
            subs = subs if want_subs else None
            prof = adprofiles.pick(cands)
            try:
                try:
                    make_short(out, src, s0, total, mo.get("title", ""), subs,
                               adprofiles.with_profile(cfg, prof) if prof else cfg, layout, bool(prof), bleeps=bl or None,
                               kind=kind, peak=peak)
                finally:
                    if tmp_hook and os.path.exists(tmp_hook):
                        os.remove(tmp_hook)
            except (store.LowMemory, store.Cancelled):
                try:
                    if os.path.exists(out):
                        os.remove(out)
                except OSError:
                    pass
                raise  # весь файл повторим после паузы — не делаем 0 роликов
            except Exception as e:  # noqa: BLE001
                store.log("Монтаж", f"ошибка сборки: {e}")
                if os.path.exists(out):
                    os.remove(out)
                continue
            from . import fitsize
            out = fitsize.finish(out, video_duration(out) or total, cfg)
            clip = {
                "id": cid, "streamer": name, "kind": kind, "episode": episode,
                "file": os.path.relpath(out, store.ROOT).replace("\\", "/"),
                "title": mo.get("title") or "", "caption": caption,
                "duration": round(video_duration(out) or d, 1), "source": fname, "start": round(mo["start"], 1),
                "mb": round(os.path.getsize(out) / 1e6, 1),
                "created": time.strftime("%Y-%m-%d %H:%M"),
                "status": "queued" if cfg["publish"].get("enabled") else "ready",
                "ad_name": prof["name"] if prof else "",
                "meta": adprofiles.apply_meta(meta, prof), "about": mo.get("about", ""), "ai_tags": mo.get("tags", []),
            }
            describe.refresh(clip, cfg)
            store.add_clip(clip)
            made += 1
    if job_id and len(parts) > 1:
        store.update_job(job_id, part_done=None)
    store.log("Монтаж", f"{name}: из {fname} собрано роликов: {made}")
    status["current"] = ""
    return made


PART = 1800       # длинные видео режем частями по полчаса
LONG = 2 * 3600   # длиннее — «длинное»


def long_parts(path):
    """[(с, по)] для видео длиннее двух часов, иначе [None] — целиком."""
    d = video_duration(path) or 0
    if d < LONG:
        return [None]
    n = max(1, round(d / PART))
    return [(d * i / n, d * (i + 1) / n) for i in range(n)]


def chunk_ready(path):
    return time.time() - os.path.getmtime(path) > 40


def montage_loop():
    ensure_pool()
    while True:
        try:
            _montage_step()
        except store.Cancelled:  # отмена пришла в последний миг задания — просто идём дальше
            status["current"] = ""
        except Exception as e:  # noqa: BLE001 — обработка не должна останавливаться насовсем
            store.log("Монтаж", f"сбой обработки ({str(e)[:200]}) — продолжаю через 10 секунд")
            time.sleep(10)


_turn = {"job": True}  # куски стримов и задания из списка — по очереди


def _montage_step():
    cfg = store.config()
    if store.paused():
        status["montage"] = "на паузе"
        time.sleep(2)
        return
    if not cfg["montage"].get("enabled", True):
        status["montage"] = "выключено"
        time.sleep(10)
        return
    status["montage"] = "ищет новые куски"
    done = set(store.state()["chunks_done"])
    todo = []
    for s in cfg.get("streamers", []):
        for p in sorted(glob.glob(os.path.join(store.RECORDS, s["channel"], "*.ts"))):
            if os.path.basename(p) not in done and chunk_ready(p):
                todo.append((p, s["channel"]))
    from . import sources
    if not todo or _turn["job"]:  # много записей эфиров не должно навсегда задерживать видео и сериалы
        _turn["job"] = False
        if sources.run_next(cfg):
            return
    if not todo:
        status["montage"] = "ждёт запись или видео"
        time.sleep(10)
        return
    _turn["job"] = True
    p, ch = todo[0]
    status["montage"] = "монтирует"
    try:
        process_chunk(p, ch, cfg)
    except store.LowMemory as e:
        store.low_memory_pause(e)  # кусок не отмечаем — нарежется после «Продолжить»
        return
    except Exception as e:  # noqa: BLE001
        store.log("Монтаж", f"не получилось обработать {os.path.basename(p)}: {e}")
    with store._lock:
        store.state()["chunks_done"].append(os.path.basename(p))
        store.state()["chunks_done"] = store.state()["chunks_done"][-5000:]
        store.save()


# ---------- очистка ----------
def cleanup(dry=False):
    cfg = store.config()
    c = cfg["cleanup"]
    now = time.time()
    done = set(store.state()["chunks_done"])
    removed = []
    for p in glob.glob(os.path.join(store.RECORDS, "*", "*.ts")):
        if os.path.basename(p) in done and now - os.path.getmtime(p) > c.get("keep_records_hours", 12) * 3600:
            removed.append(p)
    days = c.get("delete_published_after_days", 3)
    for cl in store.state()["clips"]:
        if cl["status"] in ("published", "deleted") and cl.get("published_ts", now) < now - days * 86400:
            fp = os.path.join(store.ROOT, cl["file"])
            if os.path.exists(fp):
                removed.append(fp)
    for cl in store.state()["clips"]:  # удалённые в панели, но тогда открытые в плеере
        removed += [p for p in cl.get("pending_delete") or [] if os.path.exists(p) and p not in removed]
    if not dry:
        for p in removed:
            try:
                os.remove(p)
            except OSError:
                pass
        if removed:
            store.log("Очистка", f"удалено файлов: {len(removed)}")
    return removed


def cleanup_loop():
    while True:
        try:
            cleanup()
        except Exception as e:  # noqa: BLE001
            store.log("Очистка", f"ошибка: {e}")
        time.sleep(1800)
