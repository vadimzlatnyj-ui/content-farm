"""Доступ к панели с телефона и из интернета.

* По Wi‑Fi: второй сервер панели на 0.0.0.0:<порт+1> — открывается с телефона по адресу http://192.168.x.x:8001.
* Из интернета: туннель Cloudflare (cloudflared, без регистрации) — https://xxxx.trycloudflare.com.
* На сервере (VPS, Docker): FARM_HOST=0.0.0.0 — панель сразу слушает все адреса.

С компьютера, на котором запущена ферма (localhost), вход без пароля. Со всех остальных устройств —
только по паролю (PANEL_PASSWORD в .env) и только если удалённый доступ включён.
"""
import hashlib
import hmac
import io
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time

from . import store

COOKIE = "farm_auth"
_fails = {}  # ip -> [время неудачных попыток]
_lan = {"server": None, "thread": None, "port": None, "error": ""}
tunnel = {"state": "off", "url": "", "error": "", "proc": None}


# ---------- пароль ----------
def password():
    return os.environ.get("PANEL_PASSWORD", "").strip()


def set_password(value):
    from . import ai
    ai.write_env("PANEL_PASSWORD", value)


def _secret():
    path = os.path.join(store.DATA, "secret.key")
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(32))
    with open(path, encoding="utf-8") as f:
        return f.read().strip().encode()


def token():
    pw = password()
    return hmac.new(_secret(), pw.encode(), hashlib.sha256).hexdigest() if pw else ""


def server_mode():
    """Запущено на сервере (Docker / VPS): панель слушает все адреса."""
    return os.environ.get("FARM_HOST", "127.0.0.1") not in ("127.0.0.1", "localhost", "::1")


def enabled(cfg=None):
    cfg = cfg or store.config()
    return bool((cfg.get("remote") or {}).get("enabled")) or server_mode() or tunnel["state"] == "on"


def allowed():
    """Пускать ли вообще с других устройств (по паролю)."""
    return bool(password()) and enabled()


# ---------- кто пришёл ----------
def _host(request):
    h = (request.headers.get("host") or "").strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h
    return h.split(":")[0]


def is_local(request):
    """Запрос с этого же компьютера (не через туннель и не по сети)."""
    client = request.client.host if request.client else ""
    fwd = any(k in request.headers for k in ("x-forwarded-for", "cf-connecting-ip", "forwarded", "x-real-ip"))
    return client in ("127.0.0.1", "::1") and _host(request) in ("localhost", "127.0.0.1", "::1") and not fwd


def client_ip(request):
    for k in ("cf-connecting-ip", "x-real-ip"):
        if request.headers.get(k):
            return request.headers[k].strip()
    if request.headers.get("x-forwarded-for"):
        return request.headers["x-forwarded-for"].split(",")[0].strip()
    return request.client.host if request.client else "?"


def authed(request):
    t = token()
    c = request.cookies.get(COOKIE, "")
    return bool(t) and bool(c) and hmac.compare_digest(c, t)


def login(request, pw):
    """True — пароль верный. Защита от подбора: после 8 ошибок за 10 минут — пауза."""
    ip = client_ip(request)
    now = time.time()
    lst = [t for t in _fails.get(ip, []) if now - t < 600]
    if len(lst) >= 8:
        raise PermissionError("слишком много попыток, подожди 10 минут")
    real = password()
    if real and hmac.compare_digest(str(pw or "").strip().encode(), real.encode()):
        _fails.pop(ip, None)
        return True
    lst.append(now)
    _fails[ip] = lst
    time.sleep(1)
    return False


def is_https(request):
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https" \
        or "cf-connecting-ip" in request.headers


# ---------- адреса в домашней сети ----------
def lan_ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # пакеты не отправляются — так узнаём свой адрес в сети
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.append(info[4][0])
    except OSError:
        pass
    out = []
    for ip in ips:
        if ip.startswith(("127.", "169.254.")) or ip in out:
            continue
        out.append(ip)
    return sorted(out, key=lambda x: (not x.startswith("192.168."), x))


def lan_port(cfg=None):
    cfg = cfg or store.config()
    return int((cfg.get("remote") or {}).get("port") or int(cfg.get("panel_port", 8000)) + 1)


def lan_urls(cfg=None):
    port = lan_port(cfg)
    return [f"http://{ip}:{port}" for ip in lan_ips()]


def start_lan(app, cfg=None):
    """Второй сервер панели на всех адресах — для телефона в той же сети Wi‑Fi."""
    import uvicorn
    if server_mode() or (_lan["server"] and _lan["thread"] and _lan["thread"].is_alive()):
        return
    port = lan_port(cfg)
    try:  # порт свободен?
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("0.0.0.0", port))
        s.close()
    except OSError:
        _lan["error"] = f"порт {port} занят — укажи другой (remote.port)"
        store.log("Телефон", _lan["error"])
        return
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning", log_config=None))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    _lan.update(server=server, thread=th, port=port, error="")
    store.log("Телефон", f"доступ по Wi‑Fi включён: {', '.join(lan_urls(cfg)) or 'порт ' + str(port)}")


def stop_lan():
    if _lan["server"]:
        _lan["server"].should_exit = True
        store.log("Телефон", "доступ по Wi‑Fi выключен")
    _lan.update(server=None, thread=None)


def lan_running():
    return server_mode() or bool(_lan["thread"] and _lan["thread"].is_alive())


# ---------- QR-код ----------
def qr_svg(text):
    import segno
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2, dark="#000", light="#fff")
    return buf.getvalue()


# ---------- туннель Cloudflare (доступ из интернета) ----------
def _cf_name():
    return "cloudflared.exe" if os.name == "nt" else "cloudflared"


def cloudflared_path():
    for p in (os.path.join(store.ROOT, "tools", _cf_name()), os.path.join(store.ROOT, _cf_name())):
        if os.path.exists(p):
            return p
    return shutil.which("cloudflared")


def _cf_url():
    base = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
    arch = platform.machine().lower()
    if os.name == "nt":
        return base + ("cloudflared-windows-386.exe" if arch in ("x86", "i386", "i686") else
                       "cloudflared-windows-amd64.exe")
    if platform.system() == "Linux":
        return base + ("cloudflared-linux-arm64" if arch in ("aarch64", "arm64") else "cloudflared-linux-amd64")
    return None


def download_cloudflared():
    import requests
    url = _cf_url()
    if not url:
        raise RuntimeError("на этой системе поставь cloudflared сам: brew install cloudflared")
    d = os.path.join(store.ROOT, "tools")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, _cf_name())
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(dst + ".part", "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    os.replace(dst + ".part", dst)
    if os.name != "nt":
        os.chmod(dst, 0o755)
    return dst


def start_tunnel(port):
    if tunnel["state"] in ("starting", "on", "downloading"):
        return
    if not password():
        raise RuntimeError("сначала задай пароль — без него панель нельзя открывать в интернет")

    def run():
        try:
            exe = cloudflared_path()
            if not exe:
                tunnel.update(state="downloading", error="")
                exe = download_cloudflared()
            if tunnel["state"] == "off":  # выключили, пока качался cloudflared
                return
            tunnel.update(state="starting")
            flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
            proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="ignore", creationflags=flags)
            tunnel["proc"] = proc
            if tunnel["state"] == "off":
                proc.terminate()
                return
            for line in proc.stdout:
                m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                if m and not tunnel["url"]:
                    tunnel.update(state="on", url=m.group(0))
                    store.log("Интернет", f"панель доступна по ссылке {m.group(0)} (вход по паролю)")
            proc.wait()
            if tunnel["state"] != "off":
                tunnel.update(state="error", error="туннель закрылся", url="")
        except Exception as e:  # noqa: BLE001
            tunnel.update(state="error", error=str(e)[:200], url="")
            store.log("Интернет", f"туннель не запустился: {e}")

    tunnel.update(state="starting", url="", error="")
    threading.Thread(target=run, daemon=True).start()


def stop_tunnel():
    p = tunnel.get("proc")
    tunnel.update(state="off", url="", error="", proc=None)
    if p and p.poll() is None:
        p.terminate()
    store.log("Интернет", "доступ из интернета выключен")


def status(cfg=None):
    cfg = cfg or store.config()
    return {
        "password_set": bool(password()),
        "enabled": bool((cfg.get("remote") or {}).get("enabled")),
        "server_mode": server_mode(),
        "lan_running": lan_running(),
        "lan_urls": lan_urls(cfg) if not server_mode() else [],
        "lan_error": _lan["error"],
        "tunnel": {k: tunnel[k] for k in ("state", "url", "error")},
    }
