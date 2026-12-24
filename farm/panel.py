"""Веб-панель управления фермой: http://localhost:8000"""
import asyncio
import glob
import os
import re
import threading

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import adprofiles, ai, compose, describe, gpu, pipeline, remote, publisher, recorder, sources, store, updater, zalip, zalipgen

app = FastAPI(title="Контент-ферма")
app.mount("/clips", StaticFiles(directory=store.CLIPS), name="clips")
app.mount("/pool", StaticFiles(directory=store.POOL), name="pool")
HERE = os.path.dirname(os.path.abspath(__file__))

OPEN_PATHS = ("/login", "/api/login", "/manifest.webmanifest", "/icon.svg")


@app.middleware("http")
async def guard(request: Request, call_next):
    """С этого компьютера — без пароля. С телефона / из интернета — только по паролю."""
    if remote.is_local(request):
        return await call_next(request)
    path = request.url.path
    if not remote.allowed():
        msg = ("Доступ с других устройств выключен. На компьютере с фермой открой панель → «📱 Телефон и интернет»,"
               " задай пароль и включи доступ.")
        if path.startswith("/api/"):
            return JSONResponse({"detail": msg}, status_code=403)
        return HTMLResponse(_page("Доступ закрыт", f"<p>{msg}</p>"), status_code=403)
    if path in OPEN_PATHS or remote.authed(request):
        return await call_next(request)
    if path.startswith("/api/") or path.startswith(("/clips/", "/pool/")):
        return JSONResponse({"detail": "нужен вход по паролю"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


def _page(title, body):
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} — Контент-ферма</title>
<style>body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0e0c16;color:#eee;margin:0;
display:grid;place-items:center;min-height:100vh}}.b{{background:#1b1828;border:1px solid #2e2a40;border-radius:18px;
padding:28px;width:min(360px,88vw)}}h1{{font-size:20px;margin:0 0 14px}}input,button{{font:inherit;width:100%;
box-sizing:border-box;padding:12px 14px;border-radius:12px;border:1px solid #3a3550;background:#0e0c16;color:#eee}}
button{{margin-top:10px;background:#5ef2c2;color:#0e0c16;font-weight:700;border:0;cursor:pointer}}
.e{{color:#ff7a7a;min-height:1.3em;margin-top:8px;font-size:14px}}p{{color:#bbb;line-height:1.45}}</style></head>
<body><div class="b"><h1>{title}</h1>{body}</div></body></html>"""


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return _page("Вход в контент-ферму", """<form id="f"><input type="password" id="p" placeholder="Пароль"
autocomplete="current-password" autofocus aria-label="Пароль"><button>Войти</button><div class="e" id="e"></div></form>
<script>f.onsubmit=async e=>{e.preventDefault();const r=await fetch('/api/login',{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify({password:p.value})});
if(r.ok)location.href='/';else{const j=await r.json().catch(()=>({}));document.getElementById('e').textContent=
j.detail||'Неверный пароль';p.select()}}</script>""")


@app.post("/api/login")
def api_login(request: Request, data: dict = Body(...)):
    try:
        ok = remote.login(request, data.get("password", ""))
    except PermissionError as e:
        raise HTTPException(429, str(e)) from e
    if not ok:
        raise HTTPException(401, "неверный пароль")
    store.log("Вход", f"вход в панель с {remote.client_ip(request)}")
    r = JSONResponse({"ok": True})
    r.set_cookie(remote.COOKIE, remote.token(), max_age=30 * 24 * 3600, httponly=True, samesite="lax",
                 secure=remote.is_https(request))
    return r


@app.post("/api/logout")
def api_logout():
    r = JSONResponse({"ok": True})
    r.delete_cookie(remote.COOKIE)
    return r


@app.get("/manifest.webmanifest")
def manifest():
    return JSONResponse({"name": "Контент-ферма", "short_name": "Ферма", "start_url": "/", "display": "standalone",
                         "background_color": "#0e0c16", "theme_color": "#0e0c16",
                         "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]})


@app.get("/icon.svg")
def icon():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" rx="22" '
           'fill="#0e0c16"/><circle cx="50" cy="50" r="30" fill="none" stroke="#5ef2c2" stroke-width="8" '
           'stroke-dasharray="150 40"/><circle cx="50" cy="50" r="8" fill="#fff"/></svg>')
    return Response(svg, media_type="image/svg+xml")


# ---------- телефон и интернет ----------
@app.get("/api/remote")
def api_remote(request: Request):
    st = remote.status()
    st["local"] = remote.is_local(request)
    st["panel_port"] = int(store.config().get("panel_port", 8000))
    return st


@app.post("/api/remote")
def api_remote_set(request: Request, data: dict = Body(...)):
    if "password" in data:
        if remote.server_mode():
            raise HTTPException(400, "на сервере пароль меняется в файле .env рядом с docker-compose.yml")
        pw = str(data.get("password") or "").strip()
        if pw and len(pw) < 6:
            raise HTTPException(400, "пароль — минимум 6 символов")
        if not pw and not remote.is_local(request):
            raise HTTPException(400, "убрать пароль можно только с компьютера фермы")
        remote.set_password(pw)
        store.log("Телефон", "пароль панели " + ("задан" if pw else "удалён"))
    if "enabled" in data:
        on = bool(data["enabled"])
        if on and not remote.password():
            raise HTTPException(400, "сначала задай пароль")
        store.set_override({"remote": {"enabled": on}})
        if on:
            remote.start_lan(app)
        else:
            remote.stop_lan()
    if "tunnel" in data:
        try:
            if data["tunnel"]:
                remote.start_tunnel(int(store.config().get("panel_port", 8000)))
            else:
                remote.stop_tunnel()
        except RuntimeError as e:
            raise HTTPException(400, str(e)) from e
    return api_remote(request)


@app.get("/api/qr")
def api_qr(text: str):
    if not text.startswith(("http://", "https://")) or len(text) > 300:
        raise HTTPException(400)
    return Response(remote.qr_svg(text), media_type="image/svg+xml")


@app.post("/api/upload")
async def api_upload(request: Request, kind: str = "video", name: str = "", layout: str = "", ad: str = "",
                     author: str = "", season: str = ""):
    """Загрузка видео с телефона (или с другого компьютера): файл сразу становится заданием."""
    import re as _re
    from urllib.parse import unquote
    if kind not in ("video", "series"):
        raise HTTPException(400, "kind: video или series")
    fname = unquote(request.headers.get("x-filename", "video.mp4"))
    base, ext = os.path.splitext(os.path.basename(fname))
    if ext.lower() not in sources.VIDEO_EXT:
        raise HTTPException(400, "нужен видеофайл (MP4, MOV, MKV, WEBM…)")
    if recorder.free_gb() < 1:
        raise HTTPException(507, "на диске меньше 1 ГБ свободного места")
    safe = _re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .")[:80] or "video"
    d = os.path.join(store.DOWNLOADS, "uploads")
    os.makedirs(d, exist_ok=True)
    import time as _t
    path = os.path.join(d, f"{_t.strftime('%Y%m%d_%H%M%S')}_{safe}{ext.lower()}")
    size = 0
    try:
        with open(path + ".part", "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                f.write(chunk)
    except Exception:
        if os.path.exists(path + ".part"):
            os.remove(path + ".part")
        raise
    if not size:
        os.remove(path + ".part")
        raise HTTPException(400, "файл пустой")
    os.replace(path + ".part", path)
    meta = {"author": author, "season": season}
    try:
        jobs = sources.add(kind, path, name or (base if kind == "video" else "") or base, layout=layout or None,
                           ad=adprofiles.normalize_choice(ad), meta=meta)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    store.log("Задания", f"загружено с {remote.client_ip(request)}: {fname} ({size // (1 << 20)} МБ)")
    return {"ok": True, "n": len(jobs), "mb": round(size / (1 << 20), 1)}


@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(HERE, "panel.html"), encoding="utf-8") as f:
        return f.read()


@app.get("/api/app")
def api_app(request: Request):
    from . import window
    return {"app": "content-farm"} | ({"window": window.state["kind"], "visible": window.state["visible"]}
                                      if remote.is_local(request) else {})


@app.post("/api/app/show")
def api_app_show(request: Request):
    from . import window
    if not remote.is_local(request):
        raise HTTPException(403)
    window.show()
    return {"ok": True}


@app.get("/api/status")
def api_status():
    cfg = store.config()
    _fill_descriptions()
    st = store.snapshot()
    clips = st["clips"][-300:][::-1]
    counts = {}
    for c in st["clips"]:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    return {
        "config": {**{k: cfg.get(k) for k in ("streamers", "record", "montage", "ad", "publish", "cleanup", "zalip",
                                              "sources", "describe")},
                   "montage": {"max_mb": 9, **(cfg.get("montage") or {})},
                   "ads": [{k: v for k, v in p.items() if k not in ("image", "midroll")}
                           | {"has_files": adprofiles.has_files(p)} for p in adprofiles.profiles(cfg)],
                   "font": cfg.get("font") or "Montserrat", "keep_awake": cfg.get("keep_awake", True),
                   "resume_after_reboot": cfg.get("resume_after_reboot", True),
                   "tray": {"enabled": True, **(cfg.get("tray") or {})}},
        "paused": bool(st.get("paused")),
        "pause_reason": st.get("pause_reason") or "",
        "mem_free_gb": store.mem_free_gb(),
        "jobs": st["jobs"][-150:][::-1],
        "inbox": store.INBOX,
        "ffmpeg": bool(store.FFMPEG),
        "recorders": st["recorders"],
        "montage": pipeline.status,
        "publish": publisher.status,
        "free_gb": round(recorder.free_gb(), 1),
        "counts": counts,
        "clips": clips,
        "log": list(store.LOG)[-80:],
        "keys": {"claude": bool(ai.key("claude")), "gemini": bool(ai.key("gemini")), "local": ai.ready("local", cfg), "cloud": ai.ready("cloud", cfg),
                 "blotato": bool(os.environ.get("BLOTATO_API_KEY"))},
        "ai": ai.provider_of(cfg),
        "desc_fields": {k: describe.fields_for(k) for k in ("stream", "video", "series")},
    }


def _fill_descriptions():
    """Ролики, сделанные старой версией, получают описание при первом показе."""
    with store._lock:
        todo = [c for c in store.state()["clips"][-300:] if c.get("status") != "deleted" and (
            "description" not in c or (not c.get("desc_manual") and
                                       str(c.get("description", "")).split("\n", 1)[0] in describe.OLD_DEFAULT_TITLES))]
        if not todo:
            return
        cfg = store.config()
        for c in todo:
            describe.refresh(c, cfg)
        store.save()


@app.post("/api/settings")
def api_settings(patch: dict = Body(...)):
    allowed = {"record", "montage", "ad", "publish", "cleanup", "zalip", "streamers", "sources", "describe", "font", "keep_awake", "resume_after_reboot", "tray"}
    patch = {k: v for k, v in patch.items() if k in allowed}
    store.set_override(patch)
    if "streamers" in patch:
        recorder.start_all()
    return {"ok": True}


@app.get("/api/gpu")
def api_gpu():
    return gpu.info()


@app.post("/api/gpu/{action}")
def api_gpu_action(action: str):
    if action == "install":
        gpu.install()
    elif action == "remove":
        gpu.remove()
    else:
        raise HTTPException(404)
    return gpu.info()


@app.post("/api/pause")
def api_pause(data: dict = Body(...)):
    store.set_paused(bool(data.get("paused")))
    return {"paused": store.paused()}


@app.post("/api/question")
def api_question(data: dict = Body(...)):
    ans = data.get("answer")
    if ans not in ("loud", "retry") or not pipeline.answer_question(str(data.get("id")), ans):
        raise HTTPException(400, "вопрос уже закрыт")
    return {"ok": True}


@app.post("/api/clip/{cid}/{action}")
def api_clip(cid: str, action: str, data: dict = Body(default={})):
    c = store.get_clip(cid)
    if not c:
        raise HTTPException(404)
    if action == "publish":
        threading.Thread(target=publisher.publish, args=(c,), daemon=True).start()
    elif action == "queue":
        store.update_clip(cid, status="queued", error="")
    elif action == "hold":
        store.update_clip(cid, status="hold")
    elif action == "title":
        with store._lock:
            c["title"] = str(data.get("title", ""))[:100]
            describe.refresh(c)
            store.save()
        from . import clipname
        clipname.rename(c)
    elif action == "meta":  # поля описания: сезон, серия, автор…
        with store._lock:
            meta = dict(c.get("meta") or {})
            for k, v in (data.get("meta") or {}).items():
                if k in describe.LABELS:
                    meta[k] = str(v or "").strip()[:200]
            c["meta"] = meta
            if "about" in data:
                c["about"] = str(data.get("about") or "").strip()[:500]
            c["desc_manual"] = False
            describe.refresh(c)
            store.save()
    elif action == "hashtags":
        with store._lock:
            c["hashtags"] = " ".join(t if t.startswith("#") else "#" + t for t in str(data.get("hashtags", "")).split())
            c["tags_manual"] = True
            describe.refresh(c)
            store.save()
    elif action == "desc":  # текст описания, исправленный вручную
        with store._lock:
            c["description"] = str(data.get("description", ""))[:5000]
            c["desc_manual"] = True
            describe.save_txt(c)
            store.save()
    elif action == "redesc":  # собрать заново из полей
        with store._lock:
            c["desc_manual"] = False
            c["tags_manual"] = False
            describe.refresh(c)
            store.save()
    elif action == "delete":
        fp = os.path.join(store.ROOT, c["file"])
        busy = []
        for p in (fp, describe.txt_path(c)):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:  # Windows не удаляет открытый файл (ролик играет в плеере или в панели)
                busy.append(p)
        store.update_clip(cid, status="deleted", pending_delete=busy)
        if busy:
            store.log("Панель", f"{os.path.basename(busy[0])} сейчас открыт — удалю, когда освободится")
    else:
        raise HTTPException(400)
    return {"ok": True, "clip": {k: c.get(k) for k in ("meta", "about", "hashtags", "description", "title")}}


@app.post("/api/queue_all")
def api_queue_all():
    n = 0
    for c in store.state()["clips"]:
        if c["status"] == "ready":
            c["status"] = "queued"
            n += 1
    store.save()
    return {"ok": True, "n": n}


@app.post("/api/cleanup")
def api_cleanup(dry: bool = False):
    return {"files": [os.path.relpath(p, store.ROOT) for p in pipeline.cleanup(dry=dry)]}


@app.get("/api/blotato_accounts")
def api_accounts():
    try:
        return {"items": publisher.accounts()}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


# ---------- ключи и нейросети ----------
@app.get("/api/keys")
def api_keys():
    cfg = store.config()
    return {"masked": ai.masked(), "ai": cfg["montage"].get("ai", "claude"),
            "models": {p: ai.model(p, cfg) for p in ai.PROVIDERS}, "local_url": ai.local_url(cfg),
            "cloud": {"service": ai.cloud_service(cfg), "url": ai.cloud_url(cfg),
                      "services": {k: {kk: v[kk] for kk in ("name", "url", "env", "model", "get_key", "hint")}
                                   for k, v in ai.CLOUD_SERVICES.items()}},
            "links": {p: v["get_key"] for p, v in ai.PROVIDERS.items()}}


@app.post("/api/keys")
def api_keys_save(data: dict = Body(...)):
    try:
        ai.save_key(data.get("name", ""), str(data.get("value", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    store.log("Ключи", f"{data.get('name')}: {'сохранён' if data.get('value') else 'удалён'}")
    return {"ok": True, "masked": ai.masked()}


@app.post("/api/keys/test/{provider}")
def api_keys_test(provider: str):
    if provider not in ai.PROVIDERS:
        raise HTTPException(404)
    try:
        ans = ai.test(provider)
        res = {"ok": True, "answer": ans, "model": ai.resolved_model(provider)}
        if provider == "local":
            info = ai.local_info()
            res.update(server=info["server"], ctx=info["ctx"], url=info["url"])
            if info["ctx"] and info["ctx"] < 8000:
                res["warn"] = (f"Контекст модели {info['ctx']} токенов — текст будет нарезаться на части, "
                               "это медленнее. В LM Studio при загрузке модели поставь Context Length 8192 или больше.")
        return res
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}


@app.get("/api/keys/models/{provider}")
def api_keys_models(provider: str):
    if provider not in ai.PROVIDERS:
        raise HTTPException(404)
    try:
        return {"ok": True, "models": ai.list_models(provider)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}


# ---------- стримеры ----------
@app.post("/api/streamer_add")
def api_streamer_add(data: dict = Body(...)):
    try:
        s = recorder.parse_streamer(data.get("input", ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    cfg = store.config()
    lst = list(cfg.get("streamers") or [])
    if any(x["channel"] == s["channel"] for x in lst):
        raise HTTPException(400, f"«{s['channel']}» уже в списке")
    s.update(enabled=True, caption=("twitch: " + s["channel"]) if "url" not in s else s["url"])
    lst.append(s)
    store.set_override({"streamers": lst})
    recorder.start_all()
    return {"ok": True, "streamer": s}


@app.post("/api/streamer_banner")
async def api_streamer_banner(request: Request, channel: str):
    """Свой баннер стримера (PNG/WEBP/GIF/JPG или видео). Тело — сам файл."""
    from . import ads
    cfg = store.config()
    lst = list(cfg.get("streamers") or [])
    s = next((x for x in lst if x["channel"] == channel), None)
    if not s:
        raise HTTPException(404, "нет такого стримера")
    name = request.headers.get("x-filename", "banner.png").lower()
    ext = os.path.splitext(name)[1]
    if ext not in ads.BANNER_EXT:
        raise HTTPException(400, "нужна картинка (PNG, WEBP, GIF, JPG) или видео")
    data = await request.body()
    if not data or len(data) > 200 * 1024 * 1024:
        raise HTTPException(400, "пустой или слишком большой файл")
    d = os.path.join(store.ROOT, "assets", "streamer_banners")
    os.makedirs(d, exist_ok=True)
    safe = re.sub(r"[^\w-]", "_", channel)
    for old in glob.glob(os.path.join(d, safe + ".*")):
        try:
            os.remove(old)
        except OSError:
            pass
    path = os.path.join(d, safe + ext)
    with open(path, "wb") as f:
        f.write(data)
    s["banner"] = os.path.relpath(path, store.ROOT).replace("\\", "/")
    store.set_override({"streamers": lst})
    return {"ok": True, "banner": s["banner"]}


@app.get("/api/streamer_preview")
def api_streamer_preview(channel: str):
    """Кадр 9:16 с баннером стримера — как будет в ролике."""
    import subprocess
    import tempfile
    from . import ads
    cfg = store.config()
    st = next((x for x in cfg.get("streamers") or [] if x["channel"] == channel), None)
    if not st or not st.get("banner"):
        raise HTTPException(404, "у стримера нет своего баннера")
    c2 = pipeline.apply_streamer(cfg, st)
    ad = dict(pipeline.ad_settings(c2, force=True))
    ad["image"] = ads.pick(ad.get("image"))
    layout = st.get("layout") or cfg["montage"].get("layout", "split")
    full = layout != "split"
    tmp = tempfile.mkdtemp(prefix="stp_")
    out, png = os.path.join(tmp, "p.mp4"), os.path.join(tmp, "p.png")
    top = _test_top(tmp, 1) if full else None
    bottom = None if full else _test_bottom(cfg, tmp, 1)[0]
    compose.compose(out, bottom, top, duration=1, title="", subtitles=[(0, 1, "тут субтитры")],
                    ad={**ad, "_from": 0, "_to": 1}, family=cfg.get("font", "Montserrat"),
                    layout=layout if full else "split")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", out, "-frames:v", "1",
                    "-vf", "scale=540:-1", png], check=True)
    with open(png, "rb") as f:
        return Response(f.read(), media_type="image/png", headers={"Cache-Control": "no-store"})


# ---------- реклама ----------
AD_FILES = {"banner": ("image", "assets/ad_banners"), "midroll": ("midroll", "assets/ad_midrolls")}


def _ad_cfg(pid):
    """Настройки, где действующая реклама — выбранная в панели."""
    cfg = store.config()
    p = adprofiles.get(cfg, pid or "main")
    if not p:
        raise HTTPException(404, "нет такой рекламы")
    return adprofiles.with_profile(cfg, p)


@app.post("/api/ads")
def api_ads_create(data: dict = Body(...)):
    try:
        return {"ok": True, "id": adprofiles.create(data.get("name"))["id"]}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/ads/{pid}")
def api_ads_update(pid: str, patch: dict = Body(...)):
    if not adprofiles.update(pid, patch):
        raise HTTPException(404, "нет такой рекламы")
    return {"ok": True}


@app.post("/api/ads/{pid}/delete")
def api_ads_delete(pid: str):
    if not adprofiles.remove(pid):
        raise HTTPException(400, "эту рекламу удалить нельзя")
    return {"ok": True}


@app.post("/api/ad_upload")
async def api_ad_upload(request: Request, what: str = "banner", ad: str = "main"):
    """Загрузка баннера (картинка, GIF, видео) или мидролла (видео со звуком). Тело — сам файл."""
    from . import ads
    if what not in AD_FILES:
        raise HTTPException(400)
    name = request.headers.get("x-filename", "banner.png").lower()
    ext = os.path.splitext(name)[1]
    allowed = ads.VIDEO_EXT if what == "midroll" else ads.BANNER_EXT
    if ext not in allowed:
        raise HTTPException(400, "нужно видео (MP4, MOV, WEBM)" if what == "midroll"
                            else "нужна картинка (PNG, JPG, WEBP), GIF или видео (MP4, MOV, WEBM)")
    key, folder = AD_FILES[what]
    if _ad_cfg(ad)["ad"]["id"] != "main":
        folder = adprofiles.folder(ad) + ("/midrolls" if what == "midroll" else "/banners")
    fdir = os.path.join(store.ROOT, folder)
    os.makedirs(fdir, exist_ok=True)
    # прежний одиночный файл (старые версии) переносим в папку, чтобы он не пропал
    old = ads.resolve(store.config().get("ad", {}).get(key)) if ad == "main" else None
    if old and os.path.isfile(old) and os.path.dirname(old) != fdir:
        os.replace(old, os.path.join(fdir, os.path.basename(old)))
    from urllib.parse import unquote
    stem = re.sub(r"[^\w.-]+", "_", os.path.splitext(os.path.basename(unquote(name)))[0]).strip("._")[:60] or what
    dst = os.path.join(fdir, stem + ext)
    n = 2
    while os.path.exists(dst):
        dst = os.path.join(fdir, f"{stem}_{n}{ext}")
        n += 1
    tmp = dst + ".upload"
    size = 0
    with open(tmp, "wb") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > 400 * 1024 * 1024:
                f.close()
                os.remove(tmp)
                raise HTTPException(400, "файл больше 400 МБ")
            f.write(chunk)
    if not size:
        os.remove(tmp)
        raise HTTPException(400, "файл пустой")
    os.replace(tmp, dst)
    if ad == "main":
        store.set_override({"ad": {key: folder}})
    store.log("Реклама", ("мидролл" if what == "midroll" else "баннер") + f" загружен: {os.path.basename(dst)}")
    return {"ok": True, "file": folder + "/" + os.path.basename(dst)}


def _ad_files(what, pid="main"):
    from . import ads
    ad = pipeline.ad_settings(_ad_cfg(pid), force=True)
    return ads.files(ad.get("midroll" if what == "midroll" else "image"))


def _ad_file(what, name="", pid="main"):
    fs = _ad_files(what, pid)
    return next((f for f in fs if os.path.basename(f) == name), None) if name else (fs[0] if fs else None)


@app.post("/api/ad_delete")
def api_ad_delete(data: dict = Body(...)):
    """Убрать один баннер или мидролл."""
    what, name = data.get("what", "banner"), data.get("name", "")
    f = _ad_file(what, name, data.get("ad") or "main") if name else None
    if not f:
        raise HTTPException(404, "файл не найден")
    os.remove(f)
    store.log("Реклама", f"удалён файл рекламы {name}")
    return {"ok": True}


@app.get("/api/ad_thumb")
def api_ad_thumb(what: str = "banner", name: str = "", ad: str = "main"):
    """Миниатюра баннера / мидролла (для видео — кадр из середины)."""
    import subprocess
    import tempfile
    from . import ads
    f = _ad_file(what, name, ad)
    if not f:
        raise HTTPException(404)
    if ads.kind_of(f) == "image":
        return FileResponse(f, headers={"Cache-Control": "no-store"})
    png = os.path.join(tempfile.mkdtemp(prefix="adt_"), "t.png")
    d = ads.probe(f)[2]
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{d / 2:.2f}", "-i", f, "-frames:v", "1",
                    "-vf", "scale=360:-1", png], check=False)
    if not os.path.exists(png):
        raise HTTPException(404)
    with open(png, "rb") as fh:
        return Response(fh.read(), media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/ad_image")
def api_ad_image():
    return api_ad_thumb("banner")


@app.get("/api/ad_checks")
def api_ad_checks(layout: str = "split", ad: str = "main"):
    from . import ads
    ad = pipeline.ad_settings(_ad_cfg(ad), force=True)
    out = {"checks": ads.checks(ad, layout != "split"),
           "banners": [os.path.basename(f) for f in ads.files(ad.get("image"))],
           "midrolls": [os.path.basename(f) for f in ads.files(ad.get("midroll"))]}
    plans = {}
    for d in (15, 25, 40, 120):
        p = ads.plan(d, ad)
        plans[d] = {"drops": p.get("drops"), "midroll": p["midroll"] and {"at": p["midroll"]["at"], "len": p["midroll"]["len"]},
                    "banner": p["banner"], "notes": p["notes"]}
    out["plans"] = plans
    return out


def _test_bottom(cfg, tmp, seconds):
    import subprocess
    pool = zalipgen.pool_files(cfg) or zalipgen.pool_files(only_allowed=False)
    if pool:
        return pool[0], 0.0, None, True
    bottom = os.path.join(tmp, "b.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x07060c:s=1080x960:d={seconds}",
                    "-pix_fmt", "yuv420p", bottom], check=True)
    return bottom, 0.0, None, False


def _test_top(tmp, seconds):
    import subprocess
    top = os.path.join(tmp, "t.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=1280x720:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=f=330:d={seconds}", "-shortest", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", top], check=True)
    return top


@app.post("/api/ad_test")
def api_ad_test(data: dict = Body(default={})):
    """Тестовый ролик с рекламой по текущим настройкам: clips/_ad_test.mp4."""
    import tempfile
    from . import ads
    cfg = _ad_cfg(data.get("ad"))
    seconds = max(8, min(60, int(data.get("seconds", 35))))
    layout = data.get("layout", "split")
    tmp = tempfile.mkdtemp(prefix="adtest_")
    top = _test_top(tmp, seconds)
    out = os.path.join(store.CLIPS, "_ad_test.mp4")
    try:
        pipeline.make_short(out, top, 0, seconds, "Тестовый ролик с рекламой",
                            [(1, 4, "здесь будут субтитры")], cfg, layout=layout, ad=True,
                            zalip_src=_test_bottom(cfg, tmp, seconds) if layout == "split" else None)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, str(e)[:400]) from e
    p = ads.plan(seconds, pipeline.ad_settings(cfg, force=True))
    return {"ok": True, "url": "/clips/_ad_test.mp4", "duration": round(pipeline.video_duration(out), 1),
            "plan": {"midroll": p["midroll"] and {"at": p["midroll"]["at"], "len": p["midroll"]["len"]},
                     "banner": p["banner"], "notes": p["notes"]}}


@app.get("/api/ad_preview")
def api_ad_preview(layout: str = "split", what: str = "banner", name: str = "", ad: str = "main"):
    """Кадр с рекламой: как она встанет в ролик. what=midroll — кадр во время мидролла (стоп-кадр)."""
    import subprocess
    import tempfile
    from . import ads, compose
    pid, cfg = ad, _ad_cfg(ad)
    ad = dict(pipeline.ad_settings(cfg, force=True))
    ad["image"] = (_ad_file("banner", name, pid) if what == "banner" else None) or _ad_file("banner", "", pid)
    ad["midroll"] = (_ad_file("midroll", name, pid) if what == "midroll" else None) or _ad_file("midroll", "", pid)
    if what == "banner" and pid != "main" and not ad["image"]:
        raise HTTPException(404, "баннер не загружен")
    tmp = tempfile.mkdtemp(prefix="adp_")
    out, png = os.path.join(tmp, "p.mp4"), os.path.join(tmp, "p.png")
    full = layout != "split"
    secs = 3 if what == "midroll" else 1
    top = _test_top(tmp, secs) if full else None
    bottom = None if full else _test_bottom(cfg, tmp, secs)[0]
    subs = [(0, secs, "тут субтитры")]
    ad_c = None if what == "midroll" else {**ad, "_from": 0, "_to": secs}
    compose.compose(out, bottom, top, duration=secs, title="Название ролика", subtitles=subs, ad=ad_c,
                    family=cfg.get("font", "Montserrat"), layout="full" if full else "split")
    at = 0.5
    if what == "midroll":
        mf = ad.get("midroll")
        if not mf:
            raise HTTPException(404, "мидролл не загружен")
        out2 = os.path.join(tmp, "m.mp4")
        ads.insert_midroll(out, out2, 1.0, mf, ad, layout_full=full)
        out, at = out2, 1.0 + min(2.0, (ads.probe(mf)[2] or 2) / 2)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.2f}", "-i", out, "-frames:v", "1",
                    "-vf", "scale=540:-1", png], check=True)
    with open(png, "rb") as f:
        return Response(f.read(), media_type="image/png", headers={"Cache-Control": "no-store"})


# ---------- видео и сериалы ----------
@app.post("/api/jobs")
def api_add_jobs(data: dict = Body(...)):
    try:
        jobs = sources.add(data.get("kind", "video"), data.get("target", ""), data.get("name", ""),
                           layout=data.get("layout") or None, ad=adprofiles.normalize_choice(data.get("ad")), meta=data.get("meta"),
                           whole_playlist=data.get("playlist", True) is not False)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "n": len(jobs)}


@app.post("/api/job/{jid}/{action}")
def api_job(jid: str, action: str):
    j = store.get_job(jid)
    if not j:
        raise HTTPException(404)
    if action == "retry":
        store.update_job(jid, status="queued", stage="в очереди", progress=0, error="", cancel=False, retry_at=0, tries=0)
    elif action == "cancel":  # из очереди — убираем, в работе — останавливаем
        _cancel(j)
    elif action == "cancel_playlist":  # все серии/видео этого плейлиста, которые ещё не готовы
        kids = [x for x in store.state()["jobs"] if x.get("parent") == jid]
        n = sum(_cancel(x) for x in kids)
        store.update_job(jid, stage=f"плейлист отменён (заданий: {n})")
        store.log("Задания", f"плейлист «{j.get('name') or j.get('url')}»: отменено заданий — {n}")
    elif action == "delete":
        if j["status"] == "working":
            raise HTTPException(400, "задание сейчас обрабатывается")
        with store._lock:
            store.state()["jobs"] = [x for x in store.state()["jobs"] if x["id"] != jid]
            store.save()
    else:
        raise HTTPException(400)
    return {"ok": True}


def _cancel(j):
    if j["status"] == "working":
        store.update_job(j["id"], cancel=True, stage="отменяю…")
        return 1
    if j["status"] == "queued":
        with store._lock:
            store.state()["jobs"] = [x for x in store.state()["jobs"] if x["id"] != j["id"]]
            store.save()
        return 1
    return 0


@app.get("/api/update")
def api_update():
    return updater.info()


@app.post("/api/update/settings")
def api_update_settings(data: dict = Body(...)):
    src = str(data.get("source") or "").strip()
    src = updater.normalize_source(src)  # любая ссылка на github.com → владелец/имя
    if src and not (re.fullmatch(r"[\w.-]+/[\w.-]+", src) or src.startswith("https://")):
        raise HTTPException(400, "укажи «владелец/репозиторий» на GitHub или ссылку https://")
    store.set_override({"update": {"source": src, "auto": bool(data.get("auto"))}})
    return {"ok": True}


@app.post("/api/update/check")
def api_update_check():
    return updater.check()


@app.post("/api/update/install")
def api_update_install():
    if not updater.supported():
        raise HTTPException(400, "обновлять сама себя умеет только ContentFarm.exe на Windows")
    threading.Thread(target=updater.download_and_install, daemon=True).start()
    return {"ok": True}


@app.post("/api/update/upload")
async def api_update_upload(request: Request):
    """Архив новой версии с этого компьютера (с телефона нельзя — это замена самой программы)."""
    if not remote.is_local(request):
        raise HTTPException(403, "обновлять из архива можно только на самом компьютере с фермой")
    if not updater.supported():
        raise HTTPException(400, "обновлять сама себя умеет только ContentFarm.exe на Windows")
    d = updater._tmp()
    os.makedirs(d, exist_ok=True)
    zp = os.path.join(d, "upload.zip")
    size = 0
    with open(zp, "wb") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > 1500 * 1024 * 1024:
                raise HTTPException(400, "файл слишком большой")
            f.write(chunk)
    import zipfile
    if not zipfile.is_zipfile(zp):
        os.remove(zp)
        raise HTTPException(400, "это не zip-архив")
    ver = updater.zip_version(zp)
    try:
        await asyncio.to_thread(updater.install_zip, zp)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "version": ver}


@app.post("/api/jobs_clear")
def api_jobs_clear():
    with store._lock:
        store.state()["jobs"] = [x for x in store.state()["jobs"] if x["status"] not in ("done", "error", "cancelled")]
        store.save()
    return {"ok": True}


@app.post("/api/zalip_rebuild")
def api_zalip_rebuild():
    threading.Thread(target=pipeline.rebuild_pool, daemon=True).start()
    return {"ok": True}


@app.get("/api/zalip_list")
def api_zalip_list():
    cfg = store.config()
    files = zalipgen.pool_files(only_allowed=False)
    allowed = set(zalipgen.pool_files(cfg))
    tpls = zalipgen.templates()
    tnames = {t["id"]: t["name"] for t in tpls}
    return {"presets": [{"id": k, "name": v, "count": len(pipeline.pool_items([k]))} for k, v in zalip.PRESET_NAMES.items()],
            "enabled": pipeline.enabled_presets(cfg), "own": [os.path.basename(p) for p in pipeline.own_items()],
            "total": len(allowed), "own_dir": store.OWN_ZALIP, "templates": tpls,
            "pool": [{"file": os.path.basename(f), "preset": zalipgen.parse_pool_name(f)[0],
                      "name": zalip.PRESET_NAMES.get(zalipgen.parse_pool_name(f)[0], "?"),
                      "tag": zalipgen.parse_pool_name(f)[1],
                      "tpl": tnames.get(zalipgen.parse_pool_name(f)[1], ""), "used": f in allowed} for f in files[::-1]],
            "render": zalipgen.status, "pool_status": pipeline.status.get("pool", "")}


# ---------- генератор залипалок ----------
@app.get("/zalip", response_class=HTMLResponse)
def zalip_page():
    with open(os.path.join(HERE, "zalip.html"), encoding="utf-8") as f:
        return f.read()


# ---------- фото/видео для стенок залипалок-хромакеев ----------
def _fill_dir():
    d = os.path.join(store.ROOT, pipeline.FILL_DIR)
    os.makedirs(d, exist_ok=True)
    return d


@app.get("/api/zfill")
def api_zfill():
    z = store.config()["zalip"]
    return {"files": [os.path.basename(f) for f in pipeline.fill_files()],
            "chance": float(z.get("fill_chance", 0))}


@app.post("/api/zfill_upload")
async def api_zfill_upload(request: Request):
    """Фото или видео для стенок. Тело — сам файл, имя — в заголовке X-Filename."""
    from urllib.parse import unquote
    name = unquote(request.headers.get("x-filename", "fill.jpg"))
    ext = os.path.splitext(name)[1].lower()
    if ext not in compose.FILL_IMAGE_EXT + compose.FILL_VIDEO_EXT:
        raise HTTPException(400, "нужно фото (JPG, PNG, WEBP) или видео (MP4, MOV, WEBM, GIF)")
    stem = re.sub(r"[^\w.-]+", "_", os.path.splitext(os.path.basename(name))[0]).strip("._")[:60] or "fill"
    d = _fill_dir()
    dst, n = os.path.join(d, stem + ext), 2
    while os.path.exists(dst):
        dst, n = os.path.join(d, f"{stem}_{n}{ext}"), n + 1
    size = 0
    with open(dst + ".part", "wb") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > 500 * 1024 * 1024:
                f.close()
                os.remove(dst + ".part")
                raise HTTPException(400, "файл больше 500 МБ")
            f.write(chunk)
    if not size:
        os.remove(dst + ".part")
        raise HTTPException(400, "файл пустой")
    os.replace(dst + ".part", dst)
    if not await asyncio.to_thread(zalipgen.fill_thumb, dst):  # ffmpeg не открыл — файл битый
        os.remove(dst)
        raise HTTPException(400, "не получилось открыть файл: это точно фото или видео?")
    store.log("Залипалки", f"добавлено для стенок: {os.path.basename(dst)}")
    return {"ok": True, "name": os.path.basename(dst)}


@app.post("/api/zfill_delete")
def api_zfill_delete(data: dict = Body(...)):
    name = os.path.basename(str(data.get("name", "")))
    f = os.path.join(_fill_dir(), name)
    if not name or not os.path.isfile(f):
        raise HTTPException(404)
    os.remove(f)
    return {"ok": True}


@app.get("/api/zfill_thumb")
def api_zfill_thumb(name: str):
    f = os.path.join(_fill_dir(), os.path.basename(name))
    if not os.path.isfile(f):
        raise HTTPException(404)
    png = zalipgen.fill_thumb(f)
    if not png:
        raise HTTPException(404)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/zgen/presets")
def zgen_presets():
    return [zalip.schema(p) for p in zalip.CLASSES]


@app.get("/api/zgen/thumb/{preset}")
def zgen_thumb(preset: str):
    if preset not in zalip.CLASSES:
        raise HTTPException(404)
    return Response(zalipgen.thumb(preset), media_type="image/png", headers={"Cache-Control": "max-age=3600"})


@app.post("/api/zgen/preview")
def zgen_preview(data: dict = Body(...)):
    preset = data.get("preset")
    if preset not in zalip.CLASSES:
        raise HTTPException(400, "нет такого пресета")
    return {"sid": zalipgen.preview_start(preset, data.get("params") or {}, data.get("sid"))}


@app.get("/api/zgen/frame/{sid}")
def zgen_frame(sid: str):
    png = zalipgen.preview_frame(sid)
    if png is None:
        raise HTTPException(404)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/zgen/random")
def zgen_random(data: dict = Body(...)):
    preset = data.get("preset")
    if preset not in zalip.CLASSES:
        raise HTTPException(400)
    return zalip.randomize(preset, palettes=data.get("palettes"))


@app.post("/api/zgen/templates")
def zgen_save(data: dict = Body(...)):
    try:
        return zalipgen.save_template(data.get("name", ""), data.get("preset"), data.get("params"), data.get("id"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/zgen/template/{tid}/{action}")
def zgen_tpl(tid: str, action: str):
    if action not in ("toggle", "delete"):
        raise HTTPException(400)
    zalipgen.template_action(tid, action)
    return {"ok": True}


@app.post("/api/zgen/render")
def zgen_render(data: dict = Body(...)):
    preset = data.get("preset")
    if preset not in zalip.CLASSES:
        raise HTTPException(400)
    count = max(1, min(20, int(data.get("count", 1))))
    seconds = max(15, min(300, int(data.get("seconds", 90))))
    tag = data.get("tag") or "man"
    if tag != "man" and not any(t["id"] == tag for t in zalipgen.templates()):
        tag = "man"
    try:
        zalipgen.render_batch(preset, data.get("params") or {}, count, seconds, tag, bool(data.get("vary", True)))
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@app.post("/api/shrink")
def shrink_start():
    from . import fitsize
    try:
        return {"ok": True, "n": fitsize.redo_all()}
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/shrink")
def shrink_status():
    from . import fitsize
    return {**fitsize.status, "big": len(fitsize.big_clips()), "mb": fitsize.limit_mb(store.config())}


@app.post("/api/race/start")
def race_start(data: dict = Body(...)):
    from . import racegen
    count = max(1, min(10, int(data.get("count") or 1)))
    try:
        racegen.start(data, count)
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@app.get("/api/race/status")
def race_status():
    from . import racegen
    return racegen.status


@app.post("/api/race/preview")
def race_preview(data: dict = Body(...)):
    from . import racegen
    return Response(racegen.frame_png(data), media_type="image/png")


@app.post("/api/zgen/pool_delete")
def zgen_pool_delete(data: dict = Body(...)):
    if data.get("all"):
        zalipgen.clear_pool()
    else:
        zalipgen.delete_pool_file(data.get("file", ""))
    return {"ok": True}


@app.get("/api/ls")
def api_ls(path: str = ""):
    """Простой обзор папок для выбора файла (панель работает только на этом компьютере)."""
    if not path:
        if os.name == "nt":
            drives = [f"{c}:\\" for c in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{c}:\\")]
            home = os.path.expanduser("~")
            extra = [os.path.join(home, d) for d in ("Videos", "Downloads", "Desktop") if os.path.isdir(os.path.join(home, d))]
            return {"path": "", "parent": None, "dirs": extra + drives, "files": []}
        path = os.path.expanduser("~")
    path = os.path.abspath(path)
    if not os.path.isdir(path):
        raise HTTPException(400, "папка не найдена")
    dirs, files = [], []
    try:
        for e in sorted(os.scandir(path), key=lambda e: sources._natural(e.name)):
            if e.name.startswith(".") or e.name.startswith("$"):
                continue
            try:
                if e.is_dir():
                    dirs.append(e.path)
                elif e.name.lower().endswith(sources.VIDEO_EXT):
                    files.append({"path": e.path, "mb": round(e.stat().st_size / 1e6)})
            except OSError:
                continue
    except PermissionError as e:
        raise HTTPException(403, "нет доступа к папке") from e
    parent = os.path.dirname(path)
    return {"path": path, "parent": parent if parent != path else "", "dirs": dirs, "files": files}


@app.post("/api/open_folder")
def api_open_folder(request: Request, data: dict = Body(default={})):
    which = {"inbox": store.INBOX, "clips": store.CLIPS, "ready": store.READY, "zalip": store.OWN_ZALIP}.get(data.get("which"), store.ROOT)
    if os.name == "nt" and remote.is_local(request):  # с телефона папку на компьютере не открываем
        os.startfile(which)  # noqa: S606
    return {"ok": True, "path": which}


@app.post("/api/process_file")
def api_process(data: dict = Body(...)):
    """Смонтировать любой локальный файл (для проверки без стрима)."""
    path, ch = data.get("path", ""), data.get("channel", "test")
    if not os.path.exists(path):
        raise HTTPException(400, "файл не найден")
    threading.Thread(target=pipeline.process_chunk, args=(path, ch), daemon=True).start()
    return {"ok": True}


@app.get("/api/example")
def api_example():
    out = os.path.join(store.CLIPS, "example.mp4")
    from .example import make_example
    make_example(out)
    return FileResponse(out, media_type="video/mp4")
