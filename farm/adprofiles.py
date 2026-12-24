"""Несколько реклам (кампаний): у каждой свои баннеры, мидроллы, настройки и правила показа.

Основная реклама — раздел ad в настройках (id «main»), остальные — список ads_extra.
Правила (targets): all — стримы, видео и сериалы; streams / video / series / gen — вид роликов;
s:<ник> — конкретный стример; n:<слово> — слово в названии сериала, видео или канала.
Точное правило сильнее общего: стример или название → вид роликов → везде.
Подошло несколько одинаково точных — в каждый ролик берётся случайная."""
import os
import random
import re
import shutil
import uuid

from . import store

DEFAULTS = {
    "enabled": False, "mode": "banner", "midroll_at": "auto", "banner_after_30": True, "chroma": "auto",
    "position": "rules", "width": 860, "y": 330, "y_full": 1560, "start": 5, "duration": 5,
    "label": "Реклама · {s} сек", "targets": [], "tags": "", "desc_extra": "",
}
EDITABLE = set(DEFAULTS) | {"name"}
KINDS = {"stream": "streams", "video": "video", "series": "series", "gen": "gen"}


def folder(pid):
    return f"assets/ads/{pid}"


def profiles(cfg):
    a = cfg.get("ad") or {}
    out = [{**DEFAULTS, "targets": ["all"], **a, "id": "main", "name": a.get("name") or "Playerok"}]
    for p in cfg.get("ads_extra") or []:
        d = folder(p["id"])
        out.append({**DEFAULTS, **p, "image": d + "/banners", "midroll": d + "/midrolls"})
    return out


def get(cfg, pid):
    return next((p for p in profiles(cfg) if p["id"] == pid), None)


def with_profile(cfg, p):
    """Настройки, в которых действующая реклама — p."""
    return {**cfg, "ad": p}


def has_files(p):
    from . import ads
    if p.get("mode") == "drop":
        return bool(ads.files(p.get("midroll")))
    return p["id"] == "main" or bool(ads.files(p.get("image")) or
                                     (p.get("mode") in ("midroll", "drop") and ads.files(p.get("midroll"))))


def score(p, kind, channel="", texts=()):
    best = 0
    text = " ".join(str(t or "") for t in texts).lower()
    for t in p.get("targets") or []:
        t = str(t)
        if t.startswith("s:"):
            ok, v = bool(channel) and t[2:].strip().lower() == channel.lower(), 3
        elif t.startswith("n:"):
            w = t[2:].strip().lower()
            ok, v = bool(w) and w in text, 3
        elif t == "all":
            ok, v = kind != "gen", 1  # генератор — только если отмечен отдельно
        else:
            ok, v = t == KINDS.get(kind), 2
        if ok:
            best = max(best, v)
    return best


def matching(cfg, kind, channel="", texts=(), min_score=1):
    """Включённые рекламы, которые лучше всего подходят ролику."""
    sc = [(score(p, kind, channel, texts), p) for p in profiles(cfg) if p.get("enabled") and has_files(p)]
    top = max([s for s, _ in sc] or [0])
    return [p for s, p in sc if s == top] if top >= min_score else []


def candidates(cfg, kind, name="", meta=None, streamer=None, job_ad=None):
    """Из каких реклам выбирать для ролика (пусто — без рекламы).
    job_ad / streamer['ad']: False — без рекламы, True — обязательно, id — эта реклама, None — по правилам.
    cfg — уже с настройками стримера (свой баннер стримера лежит в cfg['ad'])."""
    base = store.config()  # рекламы как в настройках, без подмены баннером стримера
    meta = meta or {}
    s = streamer or {}
    want = job_ad if job_ad is not None else s.get("ad")
    if want is False:
        return []
    if isinstance(want, str) and want:
        p = get(base, want)
        if p:
            return [p] if has_files(p) else []
        want = None  # рекламу удалили — по правилам
    ch = s.get("channel") or (name if kind == "stream" else "")
    texts = (name, meta.get("series"), meta.get("video_title"), meta.get("author"))
    if s.get("banner"):
        own = {**get(cfg, "main"), "id": "own", "name": f"баннер {s['channel']}"}
        exact = [] if want is True else matching(base, kind, ch, texts, 3)
        return exact or ([own] if want is True or cfg["ad"].get("enabled") else [])
    got = matching(base, kind, ch, texts)
    return got or ([get(base, "main")] if want is True else [])


def pick(cands):
    return random.choice(cands) if cands else None


def apply_meta(meta, p):
    """Хэштеги и обязательные строки рекламы — в описание ролика."""
    meta = dict(meta or {})
    if p and p["id"] != "own":
        if p.get("tags"):
            meta["tags_extra"] = (str(meta.get("tags_extra") or "") + " " + str(p["tags"])).strip()
        if p.get("desc_extra"):
            meta["desc_extra"] = (str(meta.get("desc_extra") or "") + "\n" + str(p["desc_extra"])).strip()
    return meta


# ---------- правка из панели ----------
def create(name):
    name = str(name or "").strip()[:60]
    if not name:
        raise ValueError("напиши название рекламы")
    with store._lock:
        cfg = store.config()
        if any(p["name"].lower() == name.lower() for p in profiles(cfg)):
            raise ValueError("реклама с таким названием уже есть")
        p = {**DEFAULTS, "id": uuid.uuid4().hex[:8], "name": name, "enabled": True}
        store.set_override({"ads_extra": [*(cfg.get("ads_extra") or []), p]})
    for d in ("banners", "midrolls"):
        os.makedirs(os.path.join(store.ROOT, folder(p["id"]), d), exist_ok=True)
    store.log("Реклама", f"добавлена реклама «{name}»")
    return p


def update(pid, patch):
    patch = {k: v for k, v in (patch or {}).items() if k in EDITABLE}
    if "name" in patch:
        patch["name"] = str(patch["name"]).strip()[:60]
        if not patch["name"]:
            patch.pop("name")
    if "targets" in patch:
        patch["targets"] = [str(t).strip()[:80] for t in patch["targets"] or [] if str(t).strip()][:100]
    with store._lock:
        if pid == "main":
            store.set_override({"ad": patch})
            return True
        lst = [dict(p) for p in store.config().get("ads_extra") or []]
        p = next((x for x in lst if x["id"] == pid), None)
        if not p:
            return False
        p.update(patch)
        store.set_override({"ads_extra": lst})
    return True


def remove(pid):
    if pid == "main" or not re.fullmatch(r"[0-9a-f]{8}", str(pid)):
        return False
    with store._lock:
        lst = store.config().get("ads_extra") or []
        p = next((x for x in lst if x["id"] == pid), None)
        if not p:
            return False
        store.set_override({"ads_extra": [x for x in lst if x["id"] != pid]})
    shutil.rmtree(os.path.join(store.ROOT, folder(pid)), ignore_errors=True)
    store.log("Реклама", f"удалена реклама «{p['name']}»")
    return True


def normalize_choice(v):
    """Выбор рекламы в задании: '' / None — по правилам, '0' — без рекламы, '1' — обязательно, иначе id."""
    if v is None or v == "":
        return None
    if v in (False, "0", "false", "none"):
        return False
    if v in (True, "1", "true"):
        return True
    return str(v)
