"""Описание и хэштеги к каждому ролику.

Сезон/серия, стример, название видео, автор оригинала, ссылка — всё, что удалось узнать,
подставляется само. Чего нет — остаётся пропуском «[впиши: …]», его можно заполнить в панели.
Описание сохраняется в .txt рядом с роликом и никуда не выкладывается.
"""
import os
import re

from . import store

# (поле, подпись в панели, для каких видов роликов)
FIELDS = [
    ("series", "Сериал", ("series",)),
    ("season", "Сезон", ("series",)),
    ("episode", "Серия", ("series",)),
    ("streamer", "Стример", ("stream",)),
    ("channel_url", "Канал стримера (ссылка)", ("stream",)),
    ("video_title", "Название видео / стрима", ("stream", "video", "series")),
    ("author", "Автор оригинала (канал)", ("stream", "video", "series")),
    ("source_url", "Ссылка на оригинал", ("stream", "video", "series")),
]
LABELS = {k: lbl for k, lbl, _ in FIELDS}
BLANK = "[впиши: {}]"
OLD_DEFAULT_TITLES = {"Момент со стрима", "Момент из видео", "Момент из сериала", "Момент"}
BLANK_RE = re.compile(r"\[впиши: [^\]]*\]")

DEFAULT_TEMPLATES = {
    "series": "{title}\n\n🎬 Сериал: {series}\n📺 Сезон {season}, серия {episode}\n"
              "©️ Оригинал: {author}\n\n{about}\n\n{hashtags}",
    "video": "{title}\n\n🎥 Видео: {video_title}\n👤 Автор: {author}\n🔗 Оригинал: {source_url}\n\n{about}\n\n{hashtags}",
    "stream": "{title}\n\n🎮 Стример: {streamer}\n📺 Twitch: {channel_url}\n📡 Стрим: {video_title}\n\n{about}\n\n{hashtags}",
    "gen": "{title}\n\n{about}\n\n{hashtags}",
}
DEFAULT_TAGS = {
    "series": "#сериал #моменты #кино #shorts",
    "video": "#shorts #интересное #моменты",
    "stream": "#стрим #twitch #shorts #моменты",
    "gen": "#симуляция #залипалка #математика #shorts",
}


def fields_for(kind):
    return [(k, lbl) for k, lbl, kinds in FIELDS if kind in kinds]


def split_episode(ep):
    """'S01E02' → ('1', '2'); 'E05' → ('', '5'); иначе ('', '')."""
    m = re.match(r"^S(\d+)E(\d+)$", str(ep or ""), re.I)
    if m:
        return str(int(m.group(1))), str(int(m.group(2)))
    m = re.match(r"^E(\d+)$", str(ep or ""), re.I)
    if m:
        return "", str(int(m.group(1)))
    return "", ""


def tag(word):
    """«Игра престолов» → #ИграПрестолов."""
    parts = re.findall(r"\w+", str(word or ""), re.U)
    if not parts:
        return ""
    t = "".join(p[:1].upper() + p[1:] if len(parts) > 1 else p for p in parts)
    return "#" + t[:40] if not t.isdigit() else ""


def hashtags(clip, cfg):
    dc = cfg.get("describe", {}) or {}
    kind = clip.get("kind") or "stream"
    meta = clip.get("meta") or {}
    must = [t if t.startswith("#") else "#" + t for t in str(meta.get("tags_extra") or "").split()]
    out = list(must)  # хэштеги из ТЗ — первыми и все, без них ролик не примут
    for w in (meta.get("series"), meta.get("streamer"), meta.get("author")):
        out.append(tag(w))
    out += ["#" + t.lstrip("#") for t in clip.get("ai_tags") or [] if t]
    base = (dc.get("hashtags") or {}).get(kind, DEFAULT_TAGS.get(kind, ""))
    out += [t if t.startswith("#") else "#" + t for t in str(base).split()]
    seen, res = set(), []
    for t in out:
        t = re.sub(r"[^\w#]", "", t)
        if len(t) > 1 and t.lower() not in seen:
            seen.add(t.lower())
            res.append(t)
    return " ".join(res[: max(len(must), int(dc.get("max_tags", 10) or 10))])


def build(clip, cfg=None):
    """Собирает текст описания по шаблону. Пустые поля → «[впиши: …]»."""
    cfg = cfg or store.config()
    kind = clip.get("kind") or "stream"
    meta = dict(clip.get("meta") or {})
    if kind == "stream" and meta.get("streamer") and not meta.get("channel_url"):
        meta["channel_url"] = f"https://www.twitch.tv/{meta['streamer']}"
    tpl = ((cfg.get("describe", {}) or {}).get("templates") or {}).get(kind) or DEFAULT_TEMPLATES.get(kind, "{title}")
    tpl = tpl.replace("\\n", "\n")
    vals = {k: (str(meta.get(k) or "").strip() or BLANK.format(LABELS[k].lower())) for k in LABELS}
    title = str(clip.get("title") or "").strip()
    vals["title"] = "" if title in OLD_DEFAULT_TITLES else title
    vals["about"] = clip.get("about", "")
    vals["caption"] = clip.get("caption", "")
    vals["hashtags"] = clip.get("hashtags") if clip.get("hashtags") is not None else hashtags(clip, cfg)
    try:
        text = tpl.format(**vals)
    except (KeyError, IndexError, ValueError):
        text = DEFAULT_TEMPLATES.get(kind, "{title}").format(**vals)
    extra = str(meta.get("desc_extra") or "").replace("\\n", "\n").strip()
    if extra:  # обязательные строки из ТЗ (ссылки и т. п.) — перед хэштегами
        h = vals["hashtags"]
        text = text.replace(h, extra + "\n\n" + h, 1) if h and h in text else text + "\n\n" + extra
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def missing(clip):
    return BLANK_RE.findall(clip.get("description") or "")


def for_publish(text):
    """Перед выкладкой убираем строки с незаполненными пропусками."""
    lines = [ln for ln in str(text or "").splitlines() if not BLANK_RE.search(ln)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def txt_path(clip):
    return os.path.join(store.ROOT, os.path.splitext(clip["file"])[0] + ".txt")


def save_txt(clip):
    try:
        with open(txt_path(clip), "w", encoding="utf-8") as f:
            f.write((clip.get("description") or "") + "\n")
    except OSError:
        pass


def old_clip_meta(clip):
    """Для роликов, сделанных до появления описаний."""
    kind = clip.get("kind") or "stream"
    meta = {}
    if kind == "series":
        meta["series"] = clip.get("streamer", "")
        meta["season"], meta["episode"] = split_episode(clip.get("episode"))
    elif kind == "stream":
        meta["streamer"] = clip.get("streamer", "")
        meta["author"] = clip.get("streamer", "")
    else:
        meta["video_title"] = clip.get("streamer", "")
    return meta


def refresh(clip, cfg=None, keep_manual=True):
    """Пересчитывает хэштеги и описание и пишет .txt. Возвращает обновлённые поля."""
    cfg = cfg or store.config()
    if not clip.get("meta"):
        clip["meta"] = old_clip_meta(clip)
    if not clip.get("tags_manual"):
        clip["hashtags"] = hashtags(clip, cfg)
    if not (keep_manual and clip.get("desc_manual")):
        clip["description"] = build(clip, cfg)
    save_txt(clip)
    return {k: clip.get(k) for k in ("meta", "hashtags", "description")}
