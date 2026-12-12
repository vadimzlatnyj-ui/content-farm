"""Поиск лучших моментов: распознавание речи (faster-whisper) + выбор моментов Claude.
Без ключа Claude моменты выбираются по громкости и всплескам звука."""
import json
import math
import os
import re
import subprocess
import tempfile
import wave

import numpy as np

from . import store

_whisper = None


def extract_wav(video, path):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", video, "-vn", "-ac", "1", "-ar", "16000", path], check=True)


def transcribe(wav_path, cfg, progress=None, total=None):
    """[(start, end, text, words)] — words = [(start, end, word)]. Пусто, если whisper не установлен.
    progress(доля 0..1) вызывается по ходу распознавания (для длинных видео)."""
    global _whisper
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        store.log("Монтаж", "faster-whisper не установлен — без субтитров")
        return []
    m = cfg["montage"]
    lang = m.get("language", "ru")
    lang = None if not lang or lang == "auto" else lang
    last = None
    for attempt in range(3):
        try:
            if _whisper is None:
                _whisper = _load_whisper(m, cpu=attempt > 0, mirror=attempt == 2)
            # звук отдаём готовым массивом (wav 16 кГц моно уже сделан ffmpeg) — без PyAV внутри faster-whisper,
            # у которого новые версии ломают чтение файлов (ошибка «metadata_errors»)
            segs, _ = _whisper.transcribe(_wav_array(wav_path), language=lang, vad_filter=True,
                                          word_timestamps=True)
            out = []
            for s in segs:
                words = [(w.start, w.end, w.word.strip()) for w in (s.words or [])]
                out.append((s.start, s.end, s.text.strip(), words))
                if progress and total:
                    progress(min(1.0, s.end / total))
            if not out:
                store.log("Монтаж", "речь не найдена (в видео нет слов?) — ролик без субтитров")
            return out
        except Exception as e:  # noqa: BLE001
            last = str(e)
            _whisper = None
            low = last.lower()
            if attempt == 0 and any(k in low for k in ("cuda", "cublas", "cudnn", "dll", "gpu", "device")):
                store.log("Монтаж", f"видеокарта для распознавания речи не подошла ({last[:80]}) — пробую на процессоре")
                continue
            if attempt < 2 and any(k in low for k in ("huggingface", "connection", "timed out", "resolve",
                                                      "snapshot", "hub", "ssl", "max retries", "locate")):
                store.log("Монтаж", "модель речи не скачалась — пробую через зеркало hf-mirror.com")
                if attempt == 0:  # сразу к зеркалу
                    try:
                        _whisper = _load_whisper(m, cpu=True, mirror=True)
                        continue
                    except Exception as e2:  # noqa: BLE001
                        last = str(e2)
                        break
                continue
            break
    store.log("Монтаж", f"распознавание речи не сработало ({(last or '')[:160]}) — без субтитров. "
                        "Нужен интернет при первом запуске: модель речи скачивается один раз (~500 МБ)")
    return []


def _wav_array(path):
    """WAV → float32 16 кГц моно для Whisper."""
    with wave.open(path) as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise RuntimeError(f"неожиданный WAV: {sw * 8} бит")
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    if sr != 16000:  # на всякий случай: простая передискретизация
        n = int(len(a) * 16000 / sr)
        a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)
    return a


def _load_whisper(m, cpu=False, mirror=False):
    from faster_whisper import WhisperModel
    name = m.get("whisper_model", "small")
    dev = "cpu" if cpu else m.get("whisper_device", "auto")
    if mirror:
        os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
    store.log("Монтаж", f"Загружаю модель речи {name} ({'процессор' if dev == 'cpu' else dev}"
                        f"{', зеркало' if mirror else ''}; первый раз скачивается)")
    return WhisperModel(name, device=dev, compute_type="float16" if dev == "cuda" else "int8")


def loudness(wav_path):
    """Громкость по секундам (дБ)."""
    with wave.open(wav_path) as w:
        sr = w.getframerate()
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    n = len(a) // sr
    if n == 0:
        return np.zeros(0)
    a = a[: n * sr].reshape(n, sr)
    return 20 * np.log10(np.sqrt((a ** 2).mean(axis=1)) + 1e-6)


def pick_by_loudness(db, count, lmin, lmax):
    """Окна с самыми громкими всплесками (крики, смех, реакции)."""
    if len(db) < lmin:
        return []
    base = np.convolve(db, np.ones(30) / 30, mode="same")
    score = np.clip(db - base, 0, None)
    moments, used = [], np.zeros(len(db), bool)
    L = int((lmin + lmax) / 2)
    for _ in range(count):
        s = np.convolve(score * ~used, np.ones(8), mode="same")
        peak = int(np.argmax(s))
        if s[peak] <= 0:
            break
        start = max(0, min(len(db) - L, peak - int(L * 0.6)))
        moments.append({"start": float(start), "end": float(start + L)})
        used[max(0, start - 5): start + L + 5] = True
    return moments


def _fmt(t):
    if t >= 3600:
        return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}"
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


KIND_WORDS = {"stream": "стрима", "video": "видео", "series": "сериала"}
DEFAULT_TITLE = {"stream": "Момент со стрима", "video": "Момент из видео", "series": "Момент из сериала"}


def _intro(kind, name, episode):
    if kind == "series":
        ep = f", серия {episode}" if episode else ""
        return (f"Это расшифровка фрагмента сериала «{name}»{ep} с таймкодами (в секундах от начала серии). "
                "Найди самые цепляющие сцены для вертикальных роликов (TikTok, Shorts, Reels): смешные диалоги, "
                "конфликты, драматичные и неожиданные повороты, сильные цитаты, сцены, которые понятны без контекста. "
                "Сцена должна начинаться с завязки и заканчиваться на кульминации или реплике-панчлайне, "
                "не обрывая фразу.")
    if kind == "video":
        return (f"Это расшифровка фрагмента видео «{name}» с таймкодами (в секундах от начала видео). "
                "Найди самые цепляющие моменты для вертикальных роликов (TikTok, Shorts, Reels): смешное, эмоции, "
                "сильные мысли и советы, неожиданные факты, острые фразы, законченные истории. "
                "Момент начинается чуть раньше завязки и заканчивается на панчлайне или выводе.")
    return (f"Это расшифровка куска стрима {name} с таймкодами. Найди самые цепляющие моменты "
            "для коротких вертикальных роликов (TikTok, Shorts): смешное, эмоции, неожиданные повороты, острые фразы. "
            "Момент начинается чуть раньше завязки и заканчивается на панчлайне.")


def _local_limit(cfg):
    """Сколько символов расшифровки влезет в локальную модель за раз (по её контексту, если он известен)."""
    from . import ai
    base = int(cfg["montage"].get("local_max_chars", 12000))
    try:
        ctx = ai.local_info(cfg).get("ctx")
    except Exception:  # noqa: BLE001
        ctx = None
    if ctx:  # ~2 символа на токен (кириллица и цифры таймкодов), запас на инструкцию и ответ
        return max(1500, min(base, int((int(ctx) - 1800) * 2)))
    return base


def _parts(lines, limit):
    """Делит строки расшифровки на куски не длиннее limit символов."""
    parts, cur, size = [], [], 0
    for ln in lines:
        ln = ln[:limit]
        if cur and size + len(ln) + 1 > limit:
            parts.append(cur)
            cur, size = [], 0
        cur.append(ln)
        size += len(ln) + 1
    if cur:
        parts.append(cur)
    return parts


def _ask_moments(provider, text, count, lmin, lmax, cfg, name, kind, episode):
    from . import ai
    prompt = (
        _intro(kind, name, episode) + f" Нужно до {count} моментов, каждый длиной от {lmin} до {lmax} секунд. "
        "Если ничего по-настоящему интересного нет — верни меньше или пустой массив. "
        "Для каждого придумай короткое название в живом разговорном стиле, 2–6 слов, без кавычек и хэштегов, "
        "как пишут зрители (пример: «Ограбление в лесу», «Не орите на меня»). "
        "Ещё для каждого: about — описание ролика в 1–2 живых предложениях: что именно происходит в этот момент "
        "(кто что делает или говорит, в чём прикол или драма), интригующе, без спойлера концовки, без хэштегов "
        "и без слов «момент из видео»; и tags — 3–5 хэштегов по теме момента, одним словом каждый, без решётки.\n"
        'Ответь только JSON-массивом: [{"start": секунды, "end": секунды, "title": "...", "about": "...", '
        '"tags": ["...", "..."]}]\n\n' + text
    )
    out_text = ai.ask(provider, prompt, cfg)
    m = re.search(r"\[.*\]", out_text, re.S)
    if not m:
        return None  # модель ответила не по формату — этот кусок выберем по громкости
    out = []
    for it in json.loads(m.group(0)):
        s, e = float(it["start"]), float(it["end"])
        if e - s < lmin:
            e = s + lmin
        if e - s > lmax:
            e = s + lmax
        tags = it.get("tags") or []
        if isinstance(tags, str):
            tags = tags.replace(",", " ").split()
        out.append({"start": s, "end": e, "title": str(it.get("title", "")).strip()[:80],
                    "about": str(it.get("about", "")).strip()[:300],
                    "tags": [str(t).strip().lstrip("#")[:30] for t in tags if str(t).strip()][:6]})
    return out


def pick_with_ai(provider, transcript, count, lmin, lmax, cfg, name, kind="stream", episode=""):
    from . import ai
    if not ai.ready(provider, cfg) or not transcript:
        return None
    lines = [f"[{s:.0f}-{e:.0f}] {t}" for s, e, t, _ in transcript]
    if provider != "local":
        limit = int(cfg["montage"].get("cloud_max_chars", 40000)) if provider == "cloud" else 60000
        got = _ask_moments(provider, "\n".join(lines)[:limit], count, lmin, lmax, cfg, name, kind, episode)
        return None if got is None else got[:count]
    # локальная модель: текст режем на части под её контекст; не влезло — режем мельче
    limit = _local_limit(cfg)
    for attempt in range(3):
        parts = _parts(lines, limit)
        per = max(1, math.ceil(count / len(parts)))
        try:
            out, answered = [], False
            for i, part in enumerate(parts):
                if len(parts) > 1:
                    store.log("Монтаж", f"локальная нейросеть: часть {i + 1} из {len(parts)}")
                got = _ask_moments(provider, "\n".join(part), per, lmin, lmax, cfg, name, kind, episode)
                if got is not None:
                    answered = True
                    out += got
            if not answered:
                return None
            return sorted(out, key=lambda x: x["start"])[:count] if len(parts) == 1 else _spread(out, count)
        except RuntimeError as e:
            if attempt == 2 or not ai.is_context_error(e):
                raise
            limit = max(1000, limit // 2)
            store.log("Монтаж", f"текст не влез в контекст модели — режу на куски по {limit} символов")
    return None


def _spread(moments, count):
    """Из моментов нескольких частей берём count штук, равномерно по видео."""
    moments = sorted(moments, key=lambda x: x["start"])
    if len(moments) <= count:
        return moments
    step = len(moments) / count
    return [moments[int(i * step)] for i in range(count)]


def subtitle_lines(transcript, start, end, max_words=4):
    """Короткие строки субтитров (по 3–4 слова) внутри окна [start, end]."""
    out = []
    for s, e, text, words in transcript:
        if e < start or s > end:
            continue
        if not words:
            out.append((max(0, s - start), min(end, e) - start, text))
            continue
        ws = [w for w in words if w[0] >= start - 0.1 and w[1] <= end + 0.1]
        for i in range(0, len(ws), max_words):
            grp = ws[i:i + max_words]
            out.append((grp[0][0] - start, grp[-1][1] - start, " ".join(w[2] for w in grp)))
    return out


def _moment_text(transcript, mo):
    return " ".join(t for s, e, t, _ in transcript if e > mo["start"] and s < mo["end"]).strip()


def _title_from_text(transcript, mo, kind):
    """Без нейросети: первые слова сказанного. Без речи — без надписи (никаких «Момент из видео»)."""
    words = _moment_text(transcript, mo).split()
    return " ".join(words[:5]).strip(" ,.!?…-") if words else ""


def about_from_text(transcript, mo, limit=160):
    """Без нейросети описание — цитата того, что говорят в моменте."""
    txt = _moment_text(transcript, mo)
    if not txt:
        return ""
    if len(txt) > limit:
        txt = txt[:limit].rsplit(" ", 1)[0].rstrip(" ,.!?…-") + "…"
    return f"«{txt}»"


def find_moments(video, cfg, name, kind="stream", count=None, window=None, max_total=0, episode="",
                 progress=None):
    """Возвращает (moments, transcript, duration).

    Стрим: один кусок, count моментов. Видео и сериалы: файл делится на окна по window секунд,
    в каждом ищется до count моментов, всего не больше max_total (0 — без ограничения).
    progress(этап, доля) — для отображения в панели."""
    m = cfg["montage"]
    count = int(count or m["clips_per_chunk"])
    lmin, lmax = m["clip_min"], m["clip_max"]
    tmp = tempfile.mkdtemp(prefix="hl_")
    wav = os.path.join(tmp, "a.wav")
    if progress:
        progress("извлекаю звук", 0)
    extract_wav(video, wav)
    db = loudness(wav)
    dur = float(len(db))
    from . import ai
    provider = ai.provider_of(cfg)
    need_text = m.get("subtitles", True) or provider is not None
    transcript = transcribe(wav, cfg, (lambda f: progress("распознаю речь", f)) if progress else None,
                            dur) if need_text else []
    window = float(window or dur or 1)
    windows = []
    t = 0.0
    while t < dur:
        w1 = min(dur, t + window)
        if w1 - t >= lmin or not windows:  # слишком короткий хвост присоединяем к предыдущему окну
            windows.append([t, w1])
        else:
            windows[-1][1] = w1
        t += window
    moments = []
    use_ai = provider is not None and ai.ready(provider, cfg)
    for wi, (w0, w1) in enumerate(windows):
        if progress:
            progress("ищу моменты", wi / max(1, len(windows)))
        part = [x for x in transcript if x[0] >= w0 and x[0] < w1]
        found = None
        if use_ai:
            pname = ai.PROVIDERS[provider]["name"]
            try:
                found = pick_with_ai(provider, part, count, lmin, lmax, cfg, name, kind, episode)
                if found is not None and len(windows) == 1:
                    store.log("Монтаж", f"{pname}: выбрано моментов — {len(found)}")
            except Exception as e:  # noqa: BLE001
                store.log("Монтаж", f"{pname} недоступен ({str(e)[:160]}) — выбираю по громкости")
                use_ai = False  # не дёргаем API на каждом окне, если он не работает
        if found is None:
            found = [{"start": mo["start"] + w0, "end": mo["end"] + w0}
                     for mo in pick_by_loudness(db[int(w0):int(w1)], count, lmin, lmax)]
            for mo in found:
                mo["title"] = _title_from_text(transcript, mo, kind)
        for mo in found:
            if not mo.get("title"):
                mo["title"] = _title_from_text(transcript, mo, kind)
            if not mo.get("about"):
                mo["about"] = about_from_text(transcript, mo)
        moments.extend(found)
    moments = [mo for mo in moments if mo["start"] < dur]
    for mo in moments:
        mo["end"] = min(mo["end"], dur)
    moments = [mo for mo in moments if mo["end"] - mo["start"] >= min(lmin, 5)]
    if max_total and len(moments) > max_total:
        # равномерно по всему видео, а не только из начала
        step = len(moments) / max_total
        moments = [moments[int(i * step)] for i in range(max_total)]
    try:
        os.remove(wav)
        os.rmdir(tmp)
    except OSError:
        pass
    return moments, transcript, dur
