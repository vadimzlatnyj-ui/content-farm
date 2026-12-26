"""Поиск лучших моментов: распознавание речи (faster-whisper) + выбор моментов Claude.
Без ключа Claude моменты выбираются по громкости и всплескам звука."""
import json
import math
import os
import re
import subprocess
import tempfile
import time
import wave

import numpy as np

from . import store

_whisper = None
_whisper_dev = ""


def reset_whisper():
    global _whisper
    _whisper = None


def extract_wav(video, path, part=None):
    cut = ["-ss", f"{part[0]:.3f}", "-t", f"{part[1] - part[0]:.3f}"] if part else []
    subprocess.run(["ffmpeg", "-y", "-v", "error", *cut, "-i", video, "-vn", "-ac", "1", "-ar", "16000", path], check=True)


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
            # длинный звук — кусками: целиком несколько часов не помещаются в память
            out = []
            for t0, t1 in _audio_pieces(wav_path):
                segs, _ = _whisper.transcribe(_wav_array(wav_path, t0, t1), language=lang, vad_filter=True,
                                              word_timestamps=True)
                for s in segs:
                    words = [(w.start + t0, w.end + t0, w.word.strip()) for w in (s.words or [])]
                    out.append((s.start + t0, s.end + t0, s.text.strip(), words))
                    if progress and total:
                        progress(min(1.0, (s.end + t0) / total))
            if not out:
                store.log("Монтаж", "речь не найдена (в видео нет слов?) — ролик без субтитров")
            if _whisper_dev == "cuda":  # освобождаем видеопамять — она нужна локальной нейросети (LM Studio)
                _whisper = None
                import gc
                gc.collect()
            return out
        except Exception as e:  # noqa: BLE001
            last = str(e)
            _whisper = None
            low = last.lower()
            if store.is_mem_error(e):  # не хватило памяти — освобождаем и пробуем ещё раз, потом пауза
                import gc
                gc.collect()
                if attempt == 0:
                    store.log("Монтаж", "не хватило памяти для распознавания речи — освобождаю и пробую ещё раз")
                    time.sleep(15)
                    continue
                raise store.LowMemory(last)
            if attempt == 0 and any(k in low for k in ("cuda", "cublas", "cudnn", "dll", "gpu", "device")):
                store.log("Монтаж", f"видеокарта для распознавания речи не подошла ({last[:80]}) — пробую на процессоре. "
                                    "Для NVIDIA: «Как нарезать» → «Скачать библиотеки NVIDIA»")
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


PIECE = 1200  # распознаём речь кусками примерно по 20 минут


def _audio_pieces(path):
    """[(с, по)] — куски звука; режем в самом тихом месте рядом с границей, чтобы не попасть на слово."""
    with wave.open(path) as w:
        sr = w.getframerate()
        dur = w.getnframes() / sr
        cuts, t = [0.0], 0.0
        while dur - t > PIECE * 1.25:
            a = t + PIECE - 20
            w.setpos(int(a * sr))
            x = np.frombuffer(w.readframes(20 * sr), dtype=np.int16).astype(np.float32)
            n = sr * w.getnchannels() // 4  # по четверть секунды
            x = x[:len(x) // n * n].reshape(-1, n)
            t = a + (int(np.argmin((x ** 2).mean(axis=1))) + 0.5) / 4
            cuts.append(t)
    return list(zip(cuts, cuts[1:] + [dur]))


def _wav_array(path, t0=0.0, t1=None):
    """WAV (или его кусок) → float32 16 кГц моно для Whisper."""
    with wave.open(path) as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        a, b = int(t0 * sr), w.getnframes() if t1 is None else min(w.getnframes(), int(t1 * sr))
        w.setpos(a)
        raw = w.readframes(max(0, b - a))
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
    global _whisper_dev
    from . import gpu
    gpu.setup_path()
    from faster_whisper import WhisperModel
    name = m.get("whisper_model", "small")
    dev = "cpu" if cpu else m.get("whisper_device", "auto")
    why = ""
    if cpu:
        why = "видеокарта не подошла"
    elif dev == "cpu":
        why = "в «Как нарезать» выбрано «только процессоре»"
    if dev == "auto":  # видеокарта — только если есть библиотеки NVIDIA, иначе сразу процессор
        if os.name == "nt" and not gpu.installed():
            dev, why = "cpu", ("библиотеки NVIDIA не скачаны — «Как нарезать» → "
                               "«🎮 Видеокарта NVIDIA» → «Скачать библиотеки NVIDIA»")
        elif not _cuda_count():
            dev, why = "cpu", "видеокарта NVIDIA не найдена (обнови драйвер NVIDIA)"
        else:
            dev = "cuda"
    _whisper_dev = dev
    if mirror:
        os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
    store.log("Монтаж", f"Загружаю модель речи {name} ({'процессор' if dev == 'cpu' else 'видеокарта'}"
                        f"{', зеркало' if mirror else ''}; первый раз скачивается)"
                        + (f" — на процессоре, потому что {why}" if dev == "cpu" and why else ""))
    # int8_float16 — вдвое меньше видеопамяти, чем float16 (место остаётся локальной нейросети)
    return WhisperModel(name, device=dev, compute_type="int8_float16" if dev == "cuda" else "int8")


def _cuda_count():
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count()
    except Exception:  # noqa: BLE001
        return 0


def loudness(wav_path):
    """Громкость по секундам (дБ)."""
    out = []
    with wave.open(wav_path) as w:
        sr = w.getframerate()
        while True:  # по 5 минут: длинное видео целиком в память не помещается
            a = np.frombuffer(w.readframes(300 * sr), dtype=np.int16).astype(np.float32) / 32768
            n = len(a) // sr
            if n == 0:
                break
            a = a[: n * sr].reshape(n, sr)
            out.append(20 * np.log10(np.sqrt((a ** 2).mean(axis=1)) + 1e-6))
    return np.concatenate(out) if out else np.zeros(0)


def pick_by_loudness(db, count, lmin, lmax, blocked=None, speech=None):
    """Окна с самыми громкими всплесками (крики, смех, реакции). blocked — секунды, которые брать нельзя."""
    if len(db) < lmin:
        return []
    base = np.convolve(db, np.ones(30) / 30, mode="same")
    score = np.clip(db - base, 0, None)
    if speech is not None and speech[:len(db)].any():  # громко, но без слов (музыка, шум) — хуже
        sp = np.convolve(speech[:len(db)].astype(float), np.ones(7) / 7, mode="same")
        score = score * (0.15 + sp)
    moments, used = [], np.zeros(len(db), bool)
    if blocked is not None:
        used |= blocked[:len(db)]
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
    brief = str(cfg["montage"].get("brief") or "").strip()
    prompt = (
        _intro(kind, name, episode)
        + (f" ТЗ заказчика — соблюдай строго, моменты против ТЗ не бери:\n{brief[:2500]}\n" if brief else "")
        + f" Нужно до {count} моментов, каждый длиной от {lmin} до {lmax} секунд. "
        "Каждый момент обязательно заканчивается законченной мыслью: концом фразы, ответом, реакцией или панчлайном — "
        "не на полуслове и не посреди диалога. "
        f"Если сцена не умещается в {lmax} секунд, верни её целиком (но не длиннее {2 * lmax} секунд): "
        "программа сама разделит её на 2 части в месте, где зрителю захочется узнать продолжение. "
        "Не бери заставку и вступительную песню, титры, «ранее в сериале», анонс следующей серии, рекламу, "
        "приветствия и просьбы подписаться. "
        "Начинай момент сразу с действия, без раскачки и вступлений. "
        "Для каждого укажи hook — секунду (из этих же таймкодов), где звучит самая цепляющая фраза внутри момента: "
        "неожиданное заявление, вопрос, крик, спор, реакция. Фраза должна быть понятна сама по себе и вызывать вопрос "
        "«что случилось?», но не раскрывать развязку; её покажем первой, в самом начале ролика. "
        "Если ничего по-настоящему интересного нет — верни меньше или пустой массив. "
        "Для каждого придумай название, как на популярном канале с нарезками: 3–8 слов, живым разговорным языком, "
        "конкретно, что произошло в этом моменте, чтобы захотелось посмотреть, но без вранья и без спойлера концовки. "
        "Без мата, кавычек, эмодзи и хэштегов, не капсом, с большой буквы. Названия не должны повторяться. "
        + (f"Это стрим: где уместно, назови стримера ({name}) или игру (примеры: «{name} поспорил с чатом и пожалел», "
           "«Один против пятерых на последней секунде»). " if kind == "stream" else
           "Где уместно, назови героя (примеры: «Шеф узнал, кто съел торт», «Не орите на меня»). ")
        + "Нельзя пустые названия вроде «Интересный момент», «Смешной момент», «Момент со стрима», «Шортс». "
        "Ещё для каждого: about — описание ролика в 1–2 живых предложениях: что именно происходит в этот момент "
        "(кто что делает или говорит, в чём прикол или драма), интригующе, без спойлера концовки, без хэштегов "
        "и без слов «момент из видео»; и tags — 3–5 хэштегов по теме момента, одним словом каждый, без решётки.\n"
        'Ответь только JSON-массивом: [{"start": секунды, "end": секунды, "hook": секунды, "title": "...", '
        '"about": "...", "tags": ["...", "..."]}]\n\n' + text
    )
    out_text = ai.ask(provider, prompt, cfg, max_tokens=2000 if provider in ("claude", "gemini") else 6000)
    items = parse_moments_json(out_text)
    if items is None:
        store.log("Монтаж", "нейросеть ответила не по формату — этот кусок выберу по громкости. "
                            f"Начало ответа: {out_text.strip()[:120]!r}")
        return None
    out = []
    for it in items:
        it = {str(k).lower(): v for k, v in it.items()}
        s, e = _sec(_first(it, "start", "начало", "from")), _sec(_first(it, "end", "конец", "to"))
        if s is None or e is None or e <= s:
            continue
        it["title"] = _first(it, "title", "name", "название", "заголовок") or ""
        it["about"] = _first(it, "about", "description", "описание", "desc") or ""
        it["tags"] = _first(it, "tags", "hashtags", "теги", "хэштеги") or []
        if e - s < lmin:
            e = s + lmin
        if e - s > 2 * lmax:  # длинную сцену разделим на 2 части, длиннее — обрежем по концу фразы
            e = s + 2 * lmax
        tags = it.get("tags") or []
        if isinstance(tags, str):
            tags = tags.replace(",", " ").split()
        hk = _sec(_first(it, "hook", "хук", "крючок", "peak"))
        out.append({"start": s, "end": e, "hook": hk if hk is not None and s < hk < e else None,
                    "title": str(it.get("title", "")).strip()[:80],
                    "about": str(it.get("about", "")).strip()[:300],
                    "tags": [str(t).strip().lstrip("#")[:30] for t in tags if str(t).strip()][:6]})
    return out


def _first(d, *keys):
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _sec(v):
    """12.5, "12.5", "01:23", "1:02:03" → секунды."""
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        pass
    parts = str(v).strip().split(":")
    try:
        x = 0.0
        for p in parts:
            x = x * 60 + float(p)
        return x
    except ValueError:
        return None


def _has_start(d):
    return any(str(k).lower() in ("start", "начало", "from") for k in d)


def parse_moments_json(text):
    """Достаёт список моментов из ответа нейросети, даже если он «грязный»:
    размышления <think>…</think> (в том числе незакрытые), ```json```, текст вокруг,
    обрезанный по длине ответ, лишние запятые. None — ничего похожего на моменты нет."""
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    if "</think>" in t:  # открывающий тег потерян — берём то, что после размышлений
        t = t.rsplit("</think>", 1)[1]
    t = re.sub(r"```(?:json)?", "", t)

    def good(v):
        return isinstance(v, list) and all(isinstance(x, dict) for x in v) and \
            (not v or any(_has_start(x) for x in v))

    dec = json.JSONDecoder()
    found = None
    for m in re.finditer(r"\[", t):  # каждый «[» пробуем как начало JSON-массива, берём последний годный
        for chunk in (t[m.start():], re.sub(r",\s*([\]}])", r"\1", t[m.start():])):
            try:
                v, _ = dec.raw_decode(chunk)
            except ValueError:
                continue
            if good(v) and (v or found is None):  # пустой "tags": [] внутри момента — не ответ «моментов нет»
                found = v
            break
    if found is not None:
        return found
    # ответ оборвался посреди массива — спасаем целые объекты {…}
    objs = []
    for m in re.finditer(r"\{[^{}]*\}", t):
        try:
            v = json.loads(re.sub(r",\s*}", "}", m.group(0)))
        except ValueError:
            continue
        if isinstance(v, dict) and _has_start(v):
            objs.append(v)
    return objs or None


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


# ---------- границы моментов: начало и конец по фразам ----------
END_P = (".", "!", "?", "…")


def _words(transcript):
    out = []
    for s, e, t, ws in transcript:
        if ws:
            out += [(a, b, w) for a, b, w in ws if w]
        elif t:
            out.append((s, e, t))
    return sorted(out)


def _bounds(words):
    """Где можно закончить ролик: после каждого слова (никогда на полуслове).
    (конец слова, начало следующего, сила: 2 — конец фразы . ! ? …, +1 — пауза, +1 — длинная пауза, слово)."""
    res = []
    for i, (s, e, w) in enumerate(words):
        nxt = words[i + 1][0] if i + 1 < len(words) else e + 5
        gap = nxt - e
        sc = (2 if w.rstrip("»\"')").endswith(END_P) else 0) + (1 if gap >= 0.7 else 0) + (1 if gap >= 1.5 else 0)
        res.append((e, nxt, sc, w))
    return res


def _pick_end(bounds, s, target, lo, hi):
    """Конец ролика: законченная фраза рядом с target, в пределах [s+lo, s+hi]."""
    good = [b for b in bounds if s + lo <= b[0] <= s + hi]
    if not good:
        return None
    pool = [b for b in good if b[2] >= 2] or [b for b in good if b[2] >= 1] or good
    after = [b for b in pool if b[0] >= target - 1.5]
    return min(after, key=lambda b: b[0]) if after else max(pool, key=lambda b: b[0])


def _end_time(b, dur):
    return min(dur, b[0] + min(0.6, max(0.05, b[1] - b[0] - 0.1)))


def _start_time(bounds, words, s):
    """Начало ролика — начало фразы, в которой стоит s (чуть раньше первого слова)."""
    starts = [words[0][0]] + [b[1] for b in bounds if b[2] >= 1]
    cand = [x for x in starts if s - 6 <= x <= s + 1.0]
    if not cand:
        return s
    x = max(cand)
    prev_end = max([b[0] for b in bounds if b[0] <= x - 0.01] or [0.0])
    return max(prev_end + 0.05, x - 0.25, 0.0)


def shape_moment(mo, words, bounds, lmin, lmax, dur, zones=()):
    """Подгоняет момент под законченные фразы. Длинная сцена → 2 части (первая обрывается на интриге).
    Возвращает список из 0, 1 или 2 моментов."""
    from . import skipzones
    s, natural = mo["start"], mo["end"]
    if skipzones.overlap(s, natural, zones) > 0.5 * max(1.0, natural - s):
        return []  # момент почти целиком в заставке, титрах или рекламе
    for z0, z1 in zones:  # начало попало в заставку/титры — сдвигаем за них
        if z0 <= s < z1:
            s = z1
    # дальше первой запретной зоны ролик не продолжается
    limit = min([z0 for z0, _ in zones if z0 > s] + [dur])
    if not words:
        e = min(natural, s + lmax, limit)
        return [{**mo, "start": s, "end": e}] if e - s >= min(lmin, 5) else []
    s = _start_time(bounds, words, s)
    natural = min(natural, limit)
    room = limit - s
    if room < min(lmin, 5):
        return []
    lo = min(lmin, room)
    if natural - s <= lmax or room < 2 * lmin:
        b = _pick_end(bounds, s, natural, lo, min(lmax, room))
        e = _end_time(b, dur) if b else min(s + lmax, limit)
        return [{**mo, "start": s, "end": min(e, limit)}]
    # две части: первая заканчивается на вопросе / восклицании / паузе ближе к середине сцены
    mid = s + min((natural - s) / 2, lmax)
    c1 = [b for b in bounds if s + lmin <= b[0] <= s + lmax and b[2] >= 1]
    if c1:
        b1 = min(c1, key=lambda b: abs(b[0] - mid) - (4 if b[3].rstrip("»\"')").endswith(("?", "!", "…")) else 0)
                 - (2 if b[2] >= 3 else 0))
        p2 = _start_time(bounds, words, b1[1])
        b2 = _pick_end(bounds, p2, natural, min(lmin, limit - p2), min(lmax, limit - p2)) if limit - p2 >= lmin else None
        if b2:
            e1, e2 = _end_time(b1, dur), _end_time(b2, dur)
            title = (mo.get("title") or "").strip()
            about = (mo.get("about") or "").strip()
            one = {**mo, "start": s, "end": min(e1, p2), "part": 1,
                   "title": f"{title} · часть\u00a01".strip(" ·"),
                   "about": (about + " Продолжение — во 2 части.").strip()}
            two = {**mo, "start": p2, "end": min(e2, limit), "part": 2,
                   "title": f"{title} · часть\u00a02".strip(" ·"),
                   "about": ("Продолжение. " + about).strip()}
            if skipzones.overlap(two["start"], two["end"], zones) < 1:
                return [one, two]
    b = _pick_end(bounds, s, natural, lo, min(lmax, room))
    e = _end_time(b, dur) if b else min(s + lmax, limit)
    return [{**mo, "start": s, "end": min(e, limit)}]


# спросить в панели «нейросеть не отвечает — продолжить по звуку?»; pipeline подставляет сюда функцию,
# которая показывает вопрос и ждёт ответа: (заголовок, причина, progress) → "loud" | "retry"
ask_on_ai_fail = None


def _ai_down(cfg, pname, reason, progress):
    if (cfg["montage"].get("ai_fail") or "ask") != "ask" or ask_on_ai_fail is None:
        return "loud"
    store.log("Монтаж", f"{pname} не отвечает ({reason[:160]}) — жду ответа в панели: продолжить по звуку?")
    return ask_on_ai_fail(f"{pname} не отвечает", reason, progress)


DIALOGUE_GAP = 1.8  # пауза длиннее — разговор закончился (или сменилась сцена)


def _dialogue_moment(mo, transcript, lmin, lmax):
    """Момент по громкости → разговор, в котором был всплеск: начинается с первой реплики
    разговора и идёт до паузы. Короткие разговоры подряд склеиваются, пока влезают в lmax;
    слишком длинный разговор shape_moment потом разделит на 2 части."""
    if not transcript:
        return mo
    blocks = []
    for s, e, _, _ in transcript:
        if blocks and s - blocks[-1][1] < DIALOGUE_GAP:
            blocks[-1][1] = max(blocks[-1][1], e)
        else:
            blocks.append([s, e])
    peak = mo["start"] + 0.6 * (mo["end"] - mo["start"])  # pick_by_loudness ставит всплеск на 60% окна
    i = min(range(len(blocks)), key=lambda k: 0 if blocks[k][0] <= peak <= blocks[k][1]
            else min(abs(blocks[k][0] - peak), abs(blocks[k][1] - peak)))
    if blocks[i][1] < mo["start"] - 5 or blocks[i][0] > mo["end"] + 5:
        return mo  # рядом со всплеском никто не говорит (музыка, экшен) — оставляем как есть
    a, b = i, i
    while blocks[b][1] - blocks[a][0] < lmin:  # слишком коротко — добираем соседние разговоры
        nxt = blocks[b + 1] if b + 1 < len(blocks) else None
        prv = blocks[a - 1] if a > 0 else None
        if nxt and nxt[1] - blocks[a][0] <= lmax and (not prv or nxt[0] - blocks[b][1] <= blocks[a][0] - prv[1]):
            b += 1
        elif prv and blocks[b][1] - prv[0] <= lmax:
            a -= 1
        else:
            break
    return {**mo, "start": max(0.0, blocks[a][0] - 0.3), "end": blocks[b][1] + 0.5}


def add_teaser(mo, db, words, sec=2.0):
    """Хук: самый цепляющий миг момента (от нейросети или по всплеску громкости) показываем первым,
    почти целая фраза, затем плавный переход — и момент с начала. Если начало и так самое яркое — тизер не нужен."""
    s, e = mo["start"], mo["end"]
    if e - s < 12 or sec <= 0:
        return
    base = np.convolve(db, np.ones(30) / 30, mode="same")
    score = np.clip(db - base, 0, None) + 0.15 * np.clip(db - np.median(db), 0, None)
    lo, hi = int(s + 3), int(e - 1)
    if hi <= lo:
        return
    h = mo.get("hook")
    if h is None or not (s + 3 <= h <= e - 0.5):
        seg = score[lo:hi]
        if not len(seg):
            return
        h = lo + int(np.argmax(seg)) + 0.5
    head = float(np.max(score[int(s):int(s) + 3])) if int(s) + 3 <= len(score) else 0.0
    peak = float(np.max(score[max(0, int(h) - 1):int(h) + 2]))
    if mo.get("hook") is None and (peak < 3 or head >= 0.85 * peak):
        return  # начало и так цепляет (или ярких всплесков нет)
    ph = _hook_phrase(words or [], h, s, e)
    if ph:
        mo["teaser"] = [round(x, 2) for x in ph]
        return
    t0, t1 = max(s + 2.5, h - sec * 0.8), min(e, h + sec * 0.4)  # речи рядом нет — сам миг
    for ws, we, _w in words or []:  # не режем слова пополам
        if ws < t0 < we:
            t0 = ws
        if ws < t1 < we:
            t1 = we
    if t1 - t0 >= 1.0:
        mo["teaser"] = [round(t0, 2), round(t1, 2)]


HOOK_MIN, HOOK_MAX = 1.6, 5.0  # длина фразы-завлекалки, секунд


def _hook_phrase(words, h, s, e):
    """Фраза для начала ролика: с первого слова фразы и почти до конца — обрывается перед последним словом,
    чтобы смысл был понятен, а развязка осталась. Режем только в промежутках между словами."""
    ws = [w for w in words if w[0] >= s + 2.0 and w[1] <= e + 0.05]
    if not ws:
        return None
    i = min(range(len(ws)), key=lambda k: 0 if ws[k][0] <= h <= ws[k][1] else min(abs(ws[k][0] - h), abs(ws[k][1] - h)))
    if min(abs(ws[i][0] - h), abs(ws[i][1] - h)) > 1.5 and not ws[i][0] <= h <= ws[i][1]:
        return None

    def ends(k):  # после слова k заканчивается фраза
        return k + 1 >= len(ws) or ws[k][2].rstrip("»\"')").endswith(END_P) or ws[k + 1][0] - ws[k][1] >= 0.7
    a = i
    while a > 0 and not ends(a - 1):
        a -= 1
    b = i
    while not ends(b):
        b += 1
    # фраза короткая — добавляем соседнюю, чтобы было о чём речь
    while ws[b][1] - ws[a][0] < HOOK_MIN and b + 1 < len(ws) and ws[b + 1][0] - ws[b][1] < 1.2:
        b += 1
        while not ends(b):
            b += 1
    while ws[b][1] - ws[a][0] < HOOK_MIN and a > 0 and ws[a][0] - ws[a - 1][1] < 1.2:
        a -= 1
        while a > 0 and not ends(a - 1):
            a -= 1
    # слишком длинная — начинаем с паузы или запятой поближе к яркому месту
    if ws[b][1] - ws[a][0] > HOOK_MAX:
        lim = [k for k in range(a, i + 1) if ws[i][1] - ws[k][0] <= HOOK_MAX - 1.0]
        soft = [k for k in lim if k == a or ws[k - 1][2].endswith((",", "-", "—", ":", ";"))
                or ws[k][0] - ws[k - 1][1] >= 0.25]
        a = soft[0] if soft else lim[0] if lim else i
        while b > i and ws[b][1] - ws[a][0] > HOOK_MAX:
            b -= 1
        cut = b  # конец и так раньше конца фразы — интрига есть
    else:
        cut = b
        if b - a >= 4:  # фраза из 5+ слов: последнее слово (или два коротких) — уже в самом ролике
            cut = b - 1
            if len(ws[b][2].strip(".,!?…")) <= 3 and b - a >= 6:
                cut = b - 2
            if ws[cut][1] - ws[a][0] < HOOK_MIN - 0.2:
                cut = b
            last = next((k for k in range(cut - 1, a - 1, -1) if ends(k)), None)
            if last is not None and cut - last < 2:  # от новой фразы попало одно слово — без него
                cut = last if ws[last][1] - ws[a][0] >= 0.9 else b
    t0 = ws[a][0] - 0.08
    if a > 0:
        t0 = max(t0, (ws[a - 1][1] + ws[a][0]) / 2)
    t1 = ws[cut][1] + 0.1
    if cut + 1 < len(ws):
        t1 = min(t1, (ws[cut][1] + max(ws[cut][1], ws[cut + 1][0])) / 2 + 0.02)
    return (t0, t1) if t1 - t0 >= 1.0 else None


def find_moments(video, cfg, name, kind="stream", count=None, window=None, max_total=0, episode="",
                 progress=None, source_url="", span=None, part_n=(0, 1)):
    """Возвращает (moments, transcript, duration).
    span=(с, по) — искать только в этой части длинного видео (part_n — номер и сколько всего);
    время в ответе — всё равно от начала видео.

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
    extract_wav(video, wav, span)
    db = loudness(wav)
    dur = float(len(db))
    from . import ai
    provider = ai.provider_of(cfg)
    need_text = m.get("subtitles", True) or provider is not None
    from . import skipzones
    transcript = transcribe(wav, cfg, (lambda f: progress("распознаю речь", f)) if progress else None,
                            dur) if need_text else []
    transcript = skipzones.clean_transcript(transcript)
    if progress:
        progress("ищу заставку и титры", 0)
    if span:
        zones = skipzones.find_part(video, wav, dur, kind, cfg, span, part_n, source_url)
    else:
        zones = skipzones.find(video, wav, transcript, dur, kind, cfg, name, episode, source_url)
    blocked = np.zeros(len(db), bool)
    speech = np.zeros(len(db), bool)
    for s0, s1, _, _ in transcript:
        speech[int(s0):int(math.ceil(s1))] = True
    for z0, z1 in zones:
        blocked[int(z0):int(math.ceil(z1))] = True
    # фразы из заставки, титров и рекламы нейросеть не увидит — выбрать их она не сможет
    usable = [x for x in transcript if skipzones.overlap(x[0], x[1], zones) < 0.5 * (x[1] - x[0])]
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
    pname = ai.PROVIDERS[provider]["name"] if provider else ""

    def why_not_ready():
        return "не указан адрес сервера" if provider == "local" else "нет ключа"

    if provider is None:
        store.log("Монтаж", "нейросеть не выбрана («Без нейросети») — моменты по громкости и разговорам")
    elif not use_ai and transcript:
        while not use_ai:
            if _ai_down(cfg, pname, why_not_ready(), progress) != "retry":
                break
            cfg = store.config()  # может, ключ или адрес уже вписали
            use_ai = ai.ready(provider, cfg)
        if not use_ai:
            store.log("Монтаж", f"{pname}: {why_not_ready()} — моменты выбираю по громкости. "
                                "Проверь «🔑 Ключи и нейросеть»")
    if provider is not None and not transcript:
        store.log("Монтаж", "речь не распознана — нейросети нечего читать, моменты по громкости")
    n_ai, n_loud, no_title = 0, 0, 0
    for wi, (w0, w1) in enumerate(windows):
        if progress:
            progress("ищу моменты", wi / max(1, len(windows)))
        part = [x for x in usable if x[0] >= w0 and x[0] < w1]
        found = None
        while use_ai:
            try:
                found = pick_with_ai(provider, part, count, lmin, lmax, cfg, name, kind, episode)
                if found is not None:
                    n_ai += 1
                    no_title += sum(1 for mo in found if not mo.get("title"))
                break
            except Exception as e:  # noqa: BLE001
                if _ai_down(cfg, pname, str(e)[:200], progress) == "retry":
                    cfg = store.config()
                    continue
                store.log("Монтаж", f"{pname} недоступен ({str(e)[:160]}) — выбираю по громкости")
                use_ai = False  # не дёргаем API на каждом окне, если он не работает
        if found is None:
            n_loud += 1
            found = [{"start": mo["start"] + w0, "end": mo["end"] + w0}
                     for mo in pick_by_loudness(db[int(w0):int(w1)], count, lmin, lmax, blocked[int(w0):int(w1)],
                                                    speech[int(w0):int(w1)])]
            # без нейросети: ролик = разговор целиком (от начала реплик до паузы), а не окно вокруг всплеска
            found = [_dialogue_moment(mo, usable, lmin, lmax) for mo in found]
            for mo in found:
                mo["title"] = _title_from_text(transcript, mo, kind)
        for mo in found:
            if not mo.get("title"):
                mo["title"] = _title_from_text(transcript, mo, kind)
            if not mo.get("about"):
                mo["about"] = about_from_text(transcript, mo)
        moments.extend(found)
    if use_ai or n_ai:
        msg = f"{pname}: выбирала моменты в {n_ai} из {len(windows)} кусков видео"
        if n_loud:
            msg += f", в {n_loud} — по громкости (в куске нет речи или нейросеть ответила не по формату)"
        if no_title:
            msg += f"; без названия от нейросети: {no_title} (подписаны первыми словами)"
        store.log("Монтаж", msg)
    moments = [mo for mo in moments if mo["start"] < dur]
    if max_total and len(moments) > max_total:
        # равномерно по всему видео, а не только из начала
        step = len(moments) / max_total
        moments = [moments[int(i * step)] for i in range(max_total)]
    # концы по законченным фразам; длинные сцены — в 2 части; ничего из заставки и титров
    words = _words(transcript)
    bounds = _bounds(words)
    shaped = []
    for mo in sorted(moments, key=lambda x: x["start"]):
        group = shape_moment(mo, words, bounds, lmin, lmax, dur, zones)
        if not group or any(p["end"] - p["start"] < min(lmin, 5) or
                            skipzones.overlap(p["start"], p["end"], zones) > 1.0 for p in group):
            continue
        if shaped and group[0]["start"] < shaped[-1]["end"] - 1.0:
            continue  # пересекается с предыдущим роликом
        shaped += group
    moments = shaped
    if m.get("hook", True):
        for mo in moments:
            add_teaser(mo, db, words, float(m.get("hook_sec", 2.0) or 2.0))
    try:
        os.remove(wav)
        os.rmdir(tmp)
    except OSError:
        pass
    if span:  # из времени части — во время всего видео
        o = span[0]
        for mo in moments:
            for k in ("start", "end", "hook"):
                if mo.get(k) is not None:
                    mo[k] += o
            if mo.get("teaser"):
                mo["teaser"] = [x + o for x in mo["teaser"]]
        transcript = [(s + o, e + o, t, [(a + o, b + o, w) for a, b, w in ws]) for s, e, t, ws in transcript]
    return moments, transcript, dur
