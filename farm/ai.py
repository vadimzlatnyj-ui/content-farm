"""Нейросети для разбора текста (выбор моментов и названий): Claude, Gemini или локальная.

Ключи лежат в .env (ANTHROPIC_API_KEY, GEMINI_API_KEY, LOCAL_API_KEY) — их можно ввести прямо в панели.
Локальная нейросеть — любой сервер с OpenAI-совместимым API: Ollama, LM Studio, llama.cpp, vLLM,
Jan, KoboldCpp. Облачные сервисы с таким же API (OpenRouter, DeepSeek, OpenAI, Groq, Mistral, Together, xAI
или любой свой адрес) — провайдер «cloud»: у каждого сервиса свой ключ в .env.
"""
import os
from urllib.parse import urlparse

import requests

from . import store

PROVIDERS = {
    "claude": {"name": "Claude", "env": "ANTHROPIC_API_KEY", "model_key": "claude_model",
               "default_model": "claude-sonnet-5-5", "get_key": "https://console.anthropic.com/settings/keys"},
    "gemini": {"name": "Gemini", "env": "GEMINI_API_KEY", "model_key": "gemini_model",
               "default_model": "gemini-2.5-flash", "get_key": "https://aistudio.google.com/apikey"},
    "local": {"name": "Локальная нейросеть", "env": "LOCAL_API_KEY", "model_key": "local_model",
              "default_model": "", "get_key": "https://ollama.com/download"},
    "cloud": {"name": "Облачный сервис", "env": "", "model_key": "cloud_model",
              "default_model": "", "get_key": "https://openrouter.ai/keys"},
}
# Облачные сервисы с OpenAI-совместимым API: адрес, переменная ключа в .env, модель по умолчанию, где взять ключ
CLOUD_SERVICES = {
    "openrouter": {"name": "OpenRouter", "url": "https://openrouter.ai/api/v1", "env": "OPENROUTER_API_KEY",
                   "model": "openrouter/auto", "get_key": "https://openrouter.ai/keys",
                   "hint": "Сотни моделей по одному ключу (Claude, GPT, Gemini, DeepSeek, Llama). "
                           "Модели с «:free» в названии — бесплатные."},
    "deepseek": {"name": "DeepSeek", "url": "https://api.deepseek.com/v1", "env": "DEEPSEEK_API_KEY",
                 "model": "deepseek-chat", "get_key": "https://platform.deepseek.com/api_keys",
                 "hint": "Дёшево и хорошо понимает русский."},
    "openai": {"name": "OpenAI (ChatGPT)", "url": "https://api.openai.com/v1", "env": "OPENAI_API_KEY",
               "model": "gpt-4o-mini", "get_key": "https://platform.openai.com/api-keys",
               "hint": "Модели GPT. Нужен оплаченный баланс."},
    "groq": {"name": "Groq", "url": "https://api.groq.com/openai/v1", "env": "GROQ_API_KEY",
             "model": "llama-3.3-70b-versatile", "get_key": "https://console.groq.com/keys",
             "hint": "Очень быстро, есть бесплатный лимит (небольшой — для длинных видео может не хватить)."},
    "mistral": {"name": "Mistral", "url": "https://api.mistral.ai/v1", "env": "MISTRAL_API_KEY",
                "model": "mistral-small-latest", "get_key": "https://console.mistral.ai/api-keys",
                "hint": "Европейский сервис, есть бесплатный тариф."},
    "together": {"name": "Together AI", "url": "https://api.together.xyz/v1", "env": "TOGETHER_API_KEY",
                 "model": "meta-llama/Llama-3.3-70B-Instruct-Turbo", "get_key": "https://api.together.ai/settings/api-keys",
                 "hint": "Открытые модели (Llama, Qwen, DeepSeek)."},
    "xai": {"name": "xAI (Grok)", "url": "https://api.x.ai/v1", "env": "XAI_API_KEY",
            "model": "", "get_key": "https://console.x.ai",
            "hint": "Модели Grok. Модель выбери через «Список моделей»."},
    "custom": {"name": "Свой адрес", "url": "", "env": "CLOUD_API_KEY", "model": "", "get_key": "",
               "hint": "Любой сервис с OpenAI-совместимым API: впиши адрес (…/v1), ключ и модель."},
}
KEY_NAMES = ["ANTHROPIC_API_KEY", "GEMINI_API_KEY", "LOCAL_API_KEY", "BLOTATO_API_KEY"] + \
    [v["env"] for v in CLOUD_SERVICES.values()]
LOCAL_DEFAULT_URL = "http://localhost:1234/v1"  # LM Studio
LOCAL_PRESETS = [("LM Studio", "http://localhost:1234/v1"), ("Ollama", "http://localhost:11434/v1"),
                 ("llama.cpp", "http://localhost:8080/v1")]
LMS_HINT_START = ("В LM Studio открой вкладку Developer (слева) и включи сервер "
                  "(переключатель Status: Running или Start Server), или выполни в терминале: lms server start")


def cloud_service(cfg=None):
    cfg = cfg or store.config()
    sv = cfg["montage"].get("cloud_service") or "openrouter"
    return sv if sv in CLOUD_SERVICES else "openrouter"


def key(provider, cfg=None):
    if provider == "cloud":
        return os.environ.get(CLOUD_SERVICES[cloud_service(cfg)]["env"], "").strip()
    return os.environ.get(PROVIDERS[provider]["env"], "").strip()


def _norm_url(u):
    u = str(u or "").strip().rstrip("/")
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "http://" + u
    for tail in ("/chat/completions", "/models"):
        if u.endswith(tail):
            u = u[: -len(tail)]
    if urlparse(u).path in ("", "/"):
        u += "/v1"
    return u


def cloud_url(cfg=None):
    cfg = cfg or store.config()
    sv = cloud_service(cfg)
    if sv == "custom":
        return _norm_url(cfg["montage"].get("cloud_url"))
    return CLOUD_SERVICES[sv]["url"]


def local_url(cfg=None):
    """Адрес OpenAI-совместимого сервера. «localhost:11434» → «http://localhost:11434/v1»."""
    cfg = cfg or store.config()
    return _norm_url(cfg["montage"].get("local_url") or LOCAL_DEFAULT_URL)


def ready(provider, cfg=None):
    """Можно ли обращаться к нейросети: есть ключ (для локальной — указан адрес)."""
    if provider == "local":
        return bool(local_url(cfg))
    if provider == "cloud":
        return bool(key("cloud", cfg)) and bool(cloud_url(cfg))
    return bool(key(provider, cfg))


def _local_session(url):
    s = requests.Session()
    host = (urlparse(url).hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.startswith(("192.168.", "10.")) or host.endswith(".local"):
        s.trust_env = False  # локальный сервер — без системного прокси/VPN
    return s


def _oa_url(provider, cfg):
    return local_url(cfg) if provider == "local" else cloud_url(cfg)


def local_server_name(url):
    port = urlparse(url).port
    return {1234: "LM Studio", 11434: "Ollama", 8080: "llama.cpp"}.get(port, "локальный сервер")


def detect_local(exclude=""):
    """Ищет запущенный локальный сервер (LM Studio, Ollama, llama.cpp). Адрес или None."""
    for _name, u in LOCAL_PRESETS:
        if u == exclude:
            continue
        try:
            r = _local_session(u).get(u + "/models", timeout=2)
            if r.status_code < 500:
                return u
        except requests.RequestException:
            continue
    return None


def _switch_local(cfg, url):
    """Сервер по старому адресу не отвечает — пробуем найти другой и переключиться на него."""
    found = detect_local(exclude=url)
    if not found:
        return None
    store.set_override({"montage": {"local_url": found, "local_model": ""}})
    cfg["montage"]["local_url"], cfg["montage"]["local_model"] = found, ""
    store.log("Нейросеть", f"{local_server_name(url)} по адресу {url} не отвечает — нашёл "
                          f"{local_server_name(found)} ({found}), переключился на него")
    return found


def _no_conn(url):
    name = local_server_name(url)
    if name == "LM Studio":
        return f"нет связи с LM Studio ({url}). {LMS_HINT_START}"
    if name == "Ollama":
        return f"нет связи с Ollama ({url}) — запусти Ollama (значок в трее) или выбери LM Studio"
    return f"нет связи с {url} — запущен ли сервер нейросети?"


def lmstudio_models(cfg=None, url=None):
    """Модели LM Studio: [{id, loaded, ctx (контекст загруженной модели), max_ctx, name}].
    None — это не LM Studio (или старая версия без своего API)."""
    cfg = cfg or store.config()
    url = url or local_url(cfg)
    root = url[:-3] if url.endswith("/v1") else url.rstrip("/")
    sess, hdr = _local_session(url), _oa_headers("local", cfg)
    try:
        r = sess.get(root + "/api/v1/models", headers=hdr, timeout=5)
        if r.status_code == 200 and isinstance(r.json().get("models"), list):
            out = []
            for m in r.json()["models"]:
                if m.get("type") != "llm" or not m.get("key"):
                    continue
                inst = m.get("loaded_instances") or []
                out.append({"id": inst[0].get("id") or m["key"] if inst else m["key"], "loaded": bool(inst),
                            "ctx": (inst[0].get("config") or {}).get("context_length") if inst else None,
                            "max_ctx": m.get("max_context_length"), "name": m.get("display_name") or m["key"]})
            return sorted(out, key=lambda x: not x["loaded"])
    except (requests.RequestException, ValueError, AttributeError, TypeError):
        pass
    try:
        r = sess.get(root + "/api/v0/models", headers=hdr, timeout=5)
        if r.status_code == 200 and isinstance(r.json().get("data"), list):
            out = [{"id": m["id"], "loaded": m.get("state") == "loaded", "ctx": None,
                    "max_ctx": m.get("max_context_length"), "name": m["id"]}
                   for m in r.json()["data"] if m.get("type") in ("llm", "vlm") and m.get("id")]
            return sorted(out, key=lambda x: not x["loaded"])
    except (requests.RequestException, ValueError, AttributeError, TypeError):
        pass
    return None


def local_info(cfg=None):
    """Что за сервер, какая модель и сколько у неё контекста (токенов; None — неизвестно)."""
    cfg = cfg or store.config()
    url = local_url(cfg)
    lm = lmstudio_models(cfg, url)
    info = {"server": "LM Studio" if lm is not None else local_server_name(url), "url": url, "model": "",
            "ctx": None, "loaded": None}
    if lm:
        want = model("local", cfg)
        pick = next((x for x in lm if want and want in (x["id"], x["name"])), None) or lm[0]
        info.update(model=pick["id"], ctx=pick["ctx"], loaded=pick["loaded"])
    return info


def _oa_headers(provider, cfg):
    k = key(provider, cfg)
    h = {"content-type": "application/json"}
    if k:
        h["authorization"] = f"Bearer {k}"
    if provider == "cloud" and cloud_service(cfg) == "openrouter":
        h["x-title"] = "ContentFarm"
    return h


def _oa_model(provider, cfg):
    m = model(provider, cfg)
    if m:
        return m
    if provider == "local":
        lm = lmstudio_models(cfg)
        if lm is not None:
            if not lm:
                raise RuntimeError("в LM Studio нет скачанных моделей: открой поиск моделей (значок лупы слева) и "
                                   "скачай, например, Qwen3 8B или Gemma 3 12B")
            return lm[0]["id"]  # загруженная — первой; если ничего не загружено, LM Studio загрузит сама
    ms = list_models(provider, cfg)
    if not ms:
        raise RuntimeError("на сервере нет ни одной модели" + (" (в LM Studio скачай модель через поиск, "
                                                               "в Ollama: ollama pull qwen2.5:7b)"
                                                               if provider == "local" else ""))
    return ms[0]


def _local_model(cfg):  # совместимость
    return _oa_model("local", cfg)


def resolved_model(provider, cfg=None):
    cfg = cfg or store.config()
    return _oa_model(provider, cfg) if provider in ("local", "cloud") else model(provider, cfg)


def model(provider, cfg=None):
    cfg = cfg or store.config()
    p = PROVIDERS[provider]
    if provider == "cloud":
        return cfg["montage"].get("cloud_model") or CLOUD_SERVICES[cloud_service(cfg)]["model"]
    return cfg["montage"].get(p["model_key"]) or p["default_model"]


def provider_of(cfg):
    """Какая нейросеть выбрана в настройках; None — без нейросети (по громкости)."""
    ai = cfg["montage"].get("ai", "claude")
    return ai if ai in PROVIDERS else None


_gemini_way = {}  # какой способ передать ключ сработал (новые ключи «AQ.» и старые «AIza»)


def gemini_call(method, url, k, **kw):
    """Ключ Gemini: старый формат «AIza…» и новый «AQ.…» (auth key из AI Studio).
    Пробуем заголовок x-goog-api-key, затем ?key=, затем Authorization: Bearer — запоминаем, что сработало."""
    k = k.strip()
    ways = ["header", "query", "bearer"]
    if k in _gemini_way:
        ways.remove(_gemini_way[k])
        ways.insert(0, _gemini_way[k])
    r = None
    for w in ways:
        h = {"content-type": "application/json"}
        u = url
        if w == "header":
            h["x-goog-api-key"] = k
        elif w == "query":
            u = url + ("&" if "?" in url else "?") + "key=" + k
        else:
            h["Authorization"] = "Bearer " + k
        r = getattr(requests, method)(u, headers=h, **kw)
        if r.status_code not in (400, 401, 403) or "location" in r.text.lower():
            _gemini_way[k] = w
            return r
        t = r.text.lower()
        if not any(x in t for x in ("api key", "api_key", "access_token", "unauthenticated", "credential",
                                    "authentication", "permission")):
            return r  # ошибка не про ключ — дальше перебирать бессмысленно
    return r

def ask(provider, prompt, cfg=None, max_tokens=2000, timeout=120):
    """Запрос к нейросети в отдельном потоке: локальная модель может думать минутами,
    а отмена задания при этом должна срабатывать сразу."""
    import threading
    res = {}

    def run():
        try:
            res["ok"] = _ask(provider, prompt, cfg, max_tokens, timeout)
        except BaseException as e:  # noqa: BLE001
            res["err"] = e
    th = threading.Thread(target=run, daemon=True, name="ai")
    th.start()
    while th.is_alive():
        th.join(0.3)
    if "err" in res:
        raise res["err"]
    return res["ok"]


def _ask(provider, prompt, cfg=None, max_tokens=2000, timeout=120):
    if provider in ("local", "cloud"):
        cfg = cfg or store.config()
        url = _oa_url(provider, cfg)
        if not url:
            raise RuntimeError("не указан адрес сервиса")
        if provider == "cloud" and not key("cloud", cfg):
            raise RuntimeError(f"нет ключа {CLOUD_SERVICES[cloud_service(cfg)]['name']}")
        if provider == "local":
            try:
                _local_session(url).get(url + "/models", headers=_oa_headers(provider, cfg), timeout=5)
            except requests.ConnectionError as e:
                url = _switch_local(cfg, url)
                if not url:
                    raise RuntimeError(_no_conn(_oa_url(provider, cfg))) from e
        m = _oa_model(provider, cfg)
        try:
            r = _local_session(url).post(
                url + "/chat/completions", headers=_oa_headers(provider, cfg),
                json={"model": m, "max_tokens": max_tokens, "temperature": 0.6, "stream": False,
                      "messages": [{"role": "user", "content": prompt}]},
                timeout=max(timeout, 900 if provider == "local" else 180))  # локальные модели думают долго
        except requests.ConnectionError as e:
            raise RuntimeError(_no_conn(url) if provider == "local" else f"нет связи с {url} — проверь интернет / VPN") from e
        _check(r)
        ch = (r.json().get("choices") or [{}])[0]
        text = (ch.get("message") or {}).get("content") or ch.get("text") or ""
        import re as _re
        return _re.sub(r"<think>.*?</think>", "", text, flags=_re.S)  # «размышления» reasoning-моделей
    k = key(provider)
    if not k:
        raise RuntimeError(f"нет ключа {PROVIDERS[provider]['name']}")
    m = model(provider, cfg)
    if provider == "claude":
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": k, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": m, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]},
            timeout=timeout)
        _check(r)
        return "".join(b.get("text", "") for b in r.json().get("content", []))
    r = gemini_call("post", f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent", k,
                    json={"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                          "generationConfig": {"maxOutputTokens": max_tokens * 4}},
                    timeout=timeout)
    _check(r)
    out = []
    for c in r.json().get("candidates", [])[:1]:
        for part in c.get("content", {}).get("parts", []):
            if not part.get("thought"):
                out.append(part.get("text", ""))
    return "".join(out)


CONTEXT_WORDS = ("context", "n_ctx", "overflow", "too long", "too many tokens", "exceeds")


def is_context_error(e):
    low = str(e).lower()
    return any(w in low for w in CONTEXT_WORDS) and "нет связи" not in low


def _check(r):
    if r.status_code >= 400:
        try:
            j = r.json()
            err = j.get("error")
            msg = (err.get("message") if isinstance(err, dict) else err) or str(j)[:200]
        except ValueError:
            msg = r.text[:200]
        hint = explain(r.status_code, msg, r.url)
        raise RuntimeError(f"HTTP {r.status_code}: {msg}" + (f"\n→ {hint}" if hint else ""))


_HINTS = [
    ("location is not supported", "Gemini не работает из твоей страны. Нужен VPN (страна, где Gemini доступен) "
                                  "или выбери Claude / «Без нейросети»."),
    ("access_token_type_unsupported", "Google не принял ключ «AQ.» этим способом. Создай ключ заново на "
     "aistudio.google.com/apikey (лучше в новом проекте) и вставь целиком; если не поможет — используй Gemini "
     "через OpenRouter («OpenRouter и др.»)."),
    ("api key not valid", "Ключ Gemini неверный. Скопируй его заново на aistudio.google.com/apikey целиком, без пробелов."),
    ("api_key_invalid", "Ключ Gemini неверный. Скопируй его заново на aistudio.google.com/apikey целиком, без пробелов."),
    ("insufficient", "На балансе сервиса нет денег. Пополни его или выбери бесплатную модель "
                     "(у OpenRouter — модели с «:free» в названии)."),
    ("no auth credentials", "Ключ не передан или неверный. Вставь ключ сервиса заново."),
    ("incorrect api key", "Ключ неверный. Скопируй его заново со страницы сервиса."),
    ("unsupported_country", "Сервис не работает из твоей страны. Нужен VPN или другой сервис (например, OpenRouter)."),
    ("credit balance is too low", "На счёте Anthropic нет денег. Пополни баланс: console.anthropic.com → Billing."),
    ("invalid x-api-key", "Ключ Claude неверный. Создай новый на console.anthropic.com/settings/keys и вставь целиком."),
    ("authentication", "Ключ не подходит. Проверь, что вставил его целиком и в правильный блок (Claude или Gemini)."),
    ("not found, try pulling", "Модель не скачана. В Ollama выполни: ollama pull <название модели>."),
    ("no models loaded", "В LM Studio не загружена модель. Вкладка Developer → вверху «Select a model to load» → "
                         "выбери модель. Или включи в настройках сервера «Just-in-Time Model Loading»."),
    ("failed to load", "LM Studio не смог загрузить модель — скорее всего, не хватает памяти. Возьми модель поменьше "
                       "(4B–8B) или уменьши Context Length при загрузке."),
    ("context", "Текст не влез в память модели. Ферма сама режет текст на части, но лучше увеличить контекст: "
                "в LM Studio при загрузке модели поставь Context Length 8192 или больше; "
                "в Ollama — переменная OLLAMA_CONTEXT_LENGTH=8192."),
    ("overflow", "Текст не влез в память модели. В LM Studio при загрузке модели поставь Context Length 8192 или больше."),
    ("model", "Такой модели нет. Нажми «Список моделей» и выбери модель из списка."),
    ("quota", "Закончился бесплатный лимит запросов. Подожди (лимит обновляется) или подключи оплату."),
    ("rate", "Слишком много запросов подряд. Подожди минуту и попробуй снова."),
    ("request not allowed", "Сервис недоступен из твоей страны. Нужен VPN или другая нейросеть."),
    ("permission", "У ключа нет доступа. Проверь ключ или включи API в своём аккаунте."),
]


def explain(code, msg, url=""):
    """Понятная подсказка по ошибке API."""
    low = str(msg).lower()
    for needle, hint in _HINTS:
        if needle in low:
            return hint
    if code == 400 and "googleapis" in str(url):
        return ("Gemini отклонил запрос. Частые причины: ключ вставлен не полностью, неверная модель "
                "или Gemini недоступен в твоей стране (нужен VPN).")
    if code == 400:
        return "Запрос отклонён. Частые причины: неверная модель (нажми «Список моделей») или нет денег на балансе."
    if code in (401, 403) and any(h in str(url) for h in ("localhost", "127.0.0.1")):
        return ("Сервер просит ключ: в LM Studio включена авторизация. Создай токен (Developer → Server Settings → "
                "Manage Tokens) и вставь его в поле «Ключ» в блоке «Локальная нейросеть».")
    if code in (401, 403):
        return "Ключ не принят или сервис недоступен из твоей страны (нужен VPN)."
    if code == 404:
        return "Модель не найдена. Нажми «Список моделей» и выбери из списка."
    if code == 402:
        return "Нужна оплата: на балансе сервиса нет денег (или выбери бесплатную модель)."
    if code == 429:
        return "Лимит запросов. Подожди минуту или проверь оплату."
    return ""


def list_models(provider, cfg=None):
    """Список доступных моделей для выбора в панели."""
    if provider in ("local", "cloud"):
        cfg = cfg or store.config()
        url = _oa_url(provider, cfg)
        if not url:
            raise RuntimeError("сначала впиши адрес сервиса")
        if provider == "cloud" and not key("cloud", cfg):
            raise RuntimeError("сначала вставь ключ")
        try:
            r = _local_session(url).get(url + "/models", headers=_oa_headers(provider, cfg), timeout=30)
        except requests.ConnectionError as e:
            new = _switch_local(cfg, url) if provider == "local" else None
            if not new:
                raise RuntimeError(_no_conn(url) if provider == "local" else f"нет связи с {url}") from e
            return list_models(provider, cfg)
        _check(r)
        if provider == "local":
            lm = lmstudio_models(cfg, url)
            if lm is not None:  # LM Studio: только языковые модели, загруженные — первыми
                return [x["id"] for x in lm]
        ids = [m.get("id") for m in r.json().get("data", []) if m.get("id")]
        skip = ("embed", "whisper", "tts", "dall-e", "moderation", "image", "audio", "transcribe", "realtime")
        good = [i for i in ids if not any(w in i.lower() for w in skip)]
        return sorted(good or ids, key=lambda x: (":free" not in x, x)) if provider == "cloud" else (good or ids)
    k = key(provider)
    if not k:
        raise RuntimeError("сначала вставь ключ")
    if provider == "claude":
        r = requests.get("https://api.anthropic.com/v1/models?limit=100",
                         headers={"x-api-key": k, "anthropic-version": "2023-06-01"}, timeout=30)
        _check(r)
        return [m["id"] for m in r.json().get("data", [])]
    r = gemini_call("get", "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200", k, timeout=30)
    _check(r)
    out = []
    for m in r.json().get("models", []):
        if "generateContent" in m.get("supportedGenerationMethods", []):
            out.append(m["name"].split("/", 1)[-1])
    return out


def test(provider, cfg=None):
    """Проверка ключа: короткий запрос. Возвращает ответ модели."""
    text = ask(provider, "Ответь одним словом: работает", cfg, max_tokens=20 if provider != "local" else 200,
               timeout=60)
    return text.strip()[:60] or "ответ пустой, но ключ принят"


# ---------- .env ----------
def save_key(name, value):
    """Записывает ключ в .env рядом с программой и сразу применяет."""
    if name not in KEY_NAMES:
        raise ValueError("неизвестный ключ")
    write_env(name, value)


def write_env(name, value):
    """Записывает переменную в .env рядом с программой и сразу применяет."""
    value = str(value).strip().strip('"').strip().replace("\n", "")
    path = os.path.join(store.ROOT, ".env")
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    found = False
    for i, ln in enumerate(lines):
        if ln.split("=", 1)[0].strip() == name:
            lines[i] = f"{name}={value}"
            found = True
    if not found:
        lines.append(f"{name}={value}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    if value:
        os.environ[name] = value
    else:
        os.environ.pop(name, None)


def masked():
    out = {}
    for n in KEY_NAMES:
        v = os.environ.get(n, "")
        out[n] = ("••••" + v[-4:]) if len(v) > 8 else ("есть" if v else "")
    return out
