"""Куски, из которых нельзя брать моменты: заставки, титры, реклама и концовки.

1. Сериалы: заставка и финальные титры повторяются из серии в серию. Звук начала (10 мин)
   и конца (6 мин) серии сравнивается с соседними сериями в той же папке и с прошлыми сериями
   этого сериала. Совпавший звук длиной от 12 с — это заставка или титры.
2. Сериалы и видео: тишина без речи в самом начале и в самом конце (титры, заставка канала).
3. Видео: «всем привет, с вами…» в начале и «подписывайтесь, ставьте лайк…» в конце.
4. Видео с YouTube: разметка SponsorBlock (спонсор, самореклама, заставка, концовка), если доступна.
5. Свои отступы из настроек: сколько секунд отрезать с начала и с конца.
"""
import json
import os
import re
import subprocess
import tempfile
import wave

import numpy as np

from . import store

SR = 16000
HOP = 0.2            # шаг отпечатка звука, с
HEAD, TAIL = 600, 360  # сколько секунд начала и конца серии сравнивать
MIN_MATCH = 12.0     # совпадение звука короче — не заставка
VIDEO_EXT = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".ts", ".flv", ".wmv")

INTRO_WORDS = re.compile(r"всем привет|привет,? (друзья|ребята|всем)|с вами|добро пожаловать|на (моём|нашем) канале", re.I)
OUTRO_WORDS = re.compile(r"подпис|лайк|колокольчик|ссылк\w* (в|под) (описани|видео)|до (новых )?встреч|всем пока|"
                         r"увидимся|спасибо за просмотр|продолжение следует|в следующ\w* (видео|серии|выпуске)", re.I)
# частые «галлюцинации» распознавания речи на титрах и музыке
JUNK_TEXT = re.compile(r"субтитр|редактор субтитров|DimaTorzok|корректор|продолжение следует|"
                       r"спасибо за просмотр|подписывайтесь на канал|музыка\W*$", re.I)


def clean_transcript(transcript):
    """Убирает фразы-«галлюцинации» Whisper, которые он пишет на титрах и музыке."""
    return [x for x in transcript if not JUNK_TEXT.search(x[2] or "")]


# ---------- отпечаток звука ----------
def _fingerprint(a):
    """Массив float32 16 кГц → биты (N, 31): как меняется энергия в 32 полосах от кадра к кадру."""
    win, hop = 4096, int(HOP * SR)
    if len(a) < win + hop * 3:
        return np.zeros((0, 31), dtype=bool)
    edges = np.geomspace(250, 4000, 33)
    freqs = np.fft.rfftfreq(win, 1 / SR)
    idx = np.searchsorted(freqs, edges)
    hann = np.hanning(win).astype(np.float32)
    n = (len(a) - win) // hop + 1
    out = np.empty((n, 32), dtype=np.float32)
    for c0 in range(0, n, 400):
        c1 = min(n, c0 + 400)
        fr = np.stack([a[i * hop:i * hop + win] for i in range(c0, c1)]) * hann
        sp = np.abs(np.fft.rfft(fr, axis=1)) ** 2
        cs = np.cumsum(sp, axis=1)
        e = cs[:, idx[1:] - 1] - cs[:, idx[:-1] - 1]
        out[c0:c1] = np.log(e + 1e-6)
    d = np.diff(out, axis=1)          # по частоте
    return np.diff(d, axis=0) > 0     # по времени


def _pack(bits):
    return np.packbits(bits, axis=1)  # (N, 4) uint8


_POP = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


def _matches(fa, fb):
    """Где в fa звучит тот же звук, что где-то в fb. → [(кадр_начала, кадр_конца)] в fa."""
    if len(fa) < 60 or len(fb) < 60:
        return []
    pa, pb = _pack(fa), _pack(fb)
    na, nb = len(pa), len(pb)
    k = 25  # сглаживание 5 с
    need = int(MIN_MATCH / HOP)
    hits = np.zeros(na, dtype=bool)
    for d in range(-(nb - need), na - need):  # fa[i] ↔ fb[i - d]
        i0, i1 = max(0, d), min(na, nb + d)
        if i1 - i0 < need:
            continue
        err = _POP[pa[i0:i1] ^ pb[i0 - d:i1 - d]].sum(axis=1) / 31.0
        if np.count_nonzero(err < 0.3) < need // 2:  # быстрый отсев: на этом сдвиге совпадений нет
            continue
        sm = np.convolve(err, np.ones(k) / k, mode="same")
        good = sm < 0.30  # у чужого звука ~0.5
        if good.sum() < need:
            continue
        # участки подряд не короче need
        x = np.flatnonzero(np.diff(np.r_[0, good.astype(np.int8), 0]))
        for s, e in zip(x[::2], x[1::2]):
            if e - s >= need:
                hits[i0 + s:i0 + e] = True
    x = np.flatnonzero(np.diff(np.r_[0, hits.astype(np.int8), 0]))
    return [(int(s), int(e)) for s, e in zip(x[::2], x[1::2])]


def _read_wav(path, t0=0.0, t1=None):
    """Кусок WAV 16 кГц моно 16 бит → float32 (весь файл в память не читаем)."""
    with wave.open(path) as w:
        n = w.getnframes()
        a = min(n, int(t0 * w.getframerate()))
        b = n if t1 is None else min(n, int(t1 * w.getframerate()))
        w.setpos(a)
        raw = w.readframes(max(0, b - a))
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _audio_part(video, start=None, length=None, from_end=None):
    """Кусок звука из файла (через ffmpeg) → float32 16 кГц."""
    tmp = tempfile.mkdtemp(prefix="sz_")
    wav = os.path.join(tmp, "a.wav")
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if from_end:
        cmd += ["-sseof", f"-{from_end}"]
    elif start:
        cmd += ["-ss", str(start)]
    cmd += ["-i", video]
    if length:
        cmd += ["-t", str(length)]
    cmd += ["-vn", "-ac", "1", "-ar", str(SR), wav]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        return _read_wav(wav)
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            os.remove(wav)
            os.rmdir(tmp)
        except OSError:
            pass


def _fp_store(series):
    key = re.sub(r"[^\w-]+", "_", str(series or "series"), flags=re.U).strip("_")[:60] or "series"
    return os.path.join(store.DATA, "fingerprints", key + ".npz")


def _load_prints(path):
    try:
        z = np.load(path, allow_pickle=False)
        meta = json.loads(str(z["meta"]))
        return {k: (z[f"h{i}"], z[f"t{i}"]) for i, k in enumerate(meta)}
    except Exception:  # noqa: BLE001
        return {}


def _save_prints(path, prints):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    items = list(prints.items())[-6:]
    arrs = {}
    for i, (_, (h, t)) in enumerate(items):
        arrs[f"h{i}"], arrs[f"t{i}"] = h, t
    tmp = path + ".tmp.npz"
    np.savez_compressed(tmp, meta=json.dumps([k for k, _ in items]), **arrs)
    os.replace(tmp, path)


def _siblings(video, limit=3):
    """Соседние серии в той же папке (ближайшие по имени)."""
    d = os.path.dirname(os.path.abspath(video))
    try:
        files = sorted(f for f in os.listdir(d) if f.lower().endswith(VIDEO_EXT))
    except OSError:
        return []
    me = os.path.basename(video)
    if me not in files:
        return []
    i = files.index(me)
    near = sorted((abs(j - i), f) for j, f in enumerate(files) if j != i)
    return [os.path.join(d, f) for _, f in near[:limit]]


def repeated_ranges(video, wav, dur, series, episode=""):
    """Заставка и титры сериала: звук, который повторяется в других сериях. → [(t0, t1)]."""
    head = _fingerprint(_read_wav(wav, 0, min(dur, HEAD)))
    t_tail0 = max(0.0, dur - TAIL)
    tail = _fingerprint(_read_wav(wav, t_tail0))
    path = _fp_store(series)
    prints = _load_prints(path)
    me = str(episode or os.path.basename(video))
    others = [v for k, v in prints.items() if k != me]
    if len(others) < 2:  # своих отпечатков мало — берём соседние файлы в папке
        for sib in _siblings(video):
            if len(others) >= 3:
                break
            h = _audio_part(sib, length=HEAD)
            t = _audio_part(sib, from_end=TAIL)
            if h is not None and t is not None:
                others.append((_fingerprint(h), _fingerprint(t)))
    out = []
    for oh, ot in others:
        for s, e in _matches(head, oh) + _matches(head, ot):
            out.append((s * HOP, e * HOP + 0.4))
        for s, e in _matches(tail, ot) + _matches(tail, oh):
            out.append((t_tail0 + s * HOP, t_tail0 + e * HOP + 0.4))
    prints.pop(me, None)
    prints[me] = (head, tail)
    try:
        _save_prints(path, prints)
    except OSError:
        pass
    return out


_part_fp = {}  # отпечаток соседней части — чтобы не считать дважды


def find_part(video, wav, dur, kind, cfg, part, part_n, source_url=""):
    """Заставки и титры внутри одной части длинного видео (сезон одним файлом): звук, который
    повторяется и в соседней части. → [(t0, t1)] от начала части."""
    sk = (cfg.get("montage", {}) or {}).get("skip", {}) or {}
    if not sk.get("enabled", True):
        return []
    p0, p1 = part
    i, n = part_n
    out = []
    a, z = float(sk.get(f"{kind}_start", 0) or 0), float(sk.get(f"{kind}_end", 0) or 0)
    if i == 0 and a > 0:
        out.append((0, a, "отступ с начала"))
    if i == n - 1 and z > 0:
        out.append((dur - z, dur, "отступ с конца"))
    if source_url and sk.get("sponsorblock", True):
        out += [(x - p0, y - p0, "SponsorBlock") for x, y in sponsorblock(source_url) if y > p0 and x < p1]
    if sk.get("repeats", True) and n > 1:
        try:
            me = _fingerprint(_read_wav(wav))
            near = _part_fp.get((video, i - 1))
            if near is None:
                j = i + 1 if i + 1 < n else i - 1
                other = _audio_part(video, start=p0 + (j - i) * (p1 - p0) if j > i else max(0.0, p0 - 1800),
                                    length=min(1800, p1 - p0))
                near = _fingerprint(other) if other is not None else np.zeros((0, 31), dtype=bool)
            out += [(s * HOP, e * HOP + 0.4, "заставка/титры") for s, e in _matches(me, near)]
            _part_fp.clear()
            _part_fp[(video, i)] = me
        except store.Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            store.log("Монтаж", f"поиск заставки не сработал ({str(e)[:80]})")
    zones = merge([(x, y) for x, y, _ in out], dur)
    if zones:
        store.log("Монтаж", f"часть {i + 1}: пропускаю " + ", ".join(f"{_fmt(p0 + x)}–{_fmt(p0 + y)}" for x, y in zones[:6])
                  + f" ({', '.join(sorted({r for _, _, r in out}))})")
    return zones


# ---------- SponsorBlock ----------
def _youtube_id(url):
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/)([\w-]{11})", str(url or ""))
    return m.group(1) if m else None


def sponsorblock(url):
    vid = _youtube_id(url)
    if not vid:
        return []
    try:
        import requests
        r = requests.get("https://sponsor.ajay.app/api/skipSegments", timeout=6, params={
            "videoID": vid, "categories": json.dumps(["sponsor", "selfpromo", "intro", "outro",
                                                      "interaction", "preview"])})
        if r.status_code != 200:
            return []
        return [(float(x["segment"][0]), float(x["segment"][1])) for x in r.json()]
    except Exception:  # noqa: BLE001
        return []


# ---------- всё вместе ----------
def merge(ranges, dur):
    rs = sorted((max(0.0, a), min(dur, b)) for a, b in ranges if b > a)
    out = []
    for a, b in rs:
        if out and a <= out[-1][1] + 2:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out if b - a > 0.5]


def find(video, wav, transcript, dur, kind, cfg, name="", episode="", source_url=""):
    """[(t0, t1, причина)] — откуда нельзя брать моменты."""
    sk = (cfg.get("montage", {}) or {}).get("skip", {}) or {}
    if not sk.get("enabled", True) or kind == "stream":
        return []
    out = []
    a = float(sk.get(f"{kind}_start", 0) or 0)
    z = float(sk.get(f"{kind}_end", 0) or 0)
    if a > 0:
        out.append((0, a, "отступ с начала"))
    if z > 0:
        out.append((dur - z, dur, "отступ с конца"))
    if transcript:
        first, last = transcript[0][0], transcript[-1][1]
        if first > 15:
            out.append((0, first - 0.5, "начало без речи"))
        if dur - last > 10:
            out.append((last + 1.0, dur, "конец без речи"))
    if kind == "video" and transcript:
        for s, e, t, _ in transcript:
            if s < min(60, dur * 0.12) and INTRO_WORDS.search(t):
                out.append((0, e + 0.2, "приветствие"))
        for s, e, t, _ in transcript:
            if s > dur * 0.85 and OUTRO_WORDS.search(t):
                out.append((s - 0.3, dur, "прощание"))
                break
    if kind == "video" and sk.get("sponsorblock", True) and source_url:
        out += [(x, y, "SponsorBlock") for x, y in sponsorblock(source_url)]
    if kind in ("series", "video") and sk.get("repeats", True) and wav:
        # видео из плейлиста или одной папки (серии с YouTube, выпуски одного канала) тоже часто
        # начинаются одной заставкой — сравниваем с соседними файлами
        key = name if kind == "series" else "video_" + os.path.basename(os.path.dirname(os.path.abspath(video)))
        try:
            out += [(x, y, "заставка/титры") for x, y in repeated_ranges(video, wav, dur, key, episode)]
        except Exception as e:  # noqa: BLE001
            store.log("Монтаж", f"поиск заставки не сработал ({str(e)[:80]})")
    zones = merge([(x, y) for x, y, _ in out], dur)
    if zones:
        why = sorted({r for _, _, r in out})
        store.log("Монтаж", "пропускаю: " + ", ".join(f"{_fmt(x)}–{_fmt(y)}" for x, y in zones[:6])
                  + f" ({', '.join(why)})")
    return zones


def _fmt(t):
    return f"{int(t // 60)}:{int(t % 60):02d}"


def overlap(a, b, zones):
    return sum(max(0.0, min(b, z1) - max(a, z0)) for z0, z1 in zones)
