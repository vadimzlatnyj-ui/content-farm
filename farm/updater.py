"""Обновление ContentFarm.exe.

Откуда берётся новая версия (настройка update.source в панели или config.yaml):
  * «владелец/репозиторий» на GitHub — последний релиз с файлом ContentFarm_windows.zip;
  * ссылка на JSON вида {"version": "2026.12.20", "url": "https://…/ContentFarm_windows.zip", "notes": "…"};
  * или архив ContentFarm_windows.zip, загруженный в панель вручную.

Как ставится: архив распаковывается во временную папку, программа закрывается, маленький скрипт
PowerShell заменяет ContentFarm.exe и папку _internal (со страховкой: старая папка возвращается,
если что-то пошло не так) и снова запускает программу. Настройки, ключи, ролики и залипалки не трогаются.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile

from . import __version__, store

ASSET = "ContentFarm_windows.zip"
DEFAULT_SOURCE = "vadimzlatnyj-ui/content-farm"  # GitHub, откуда по умолчанию берутся новые версии
state = {"status": "idle", "latest": "", "notes": "", "url": "", "error": "", "progress": 0, "checked": ""}
_lock = threading.Lock()


def current():
    return __version__


def supported():
    """Само себя обновлять умеет только собранная программа для Windows."""
    return store.FROZEN and os.name == "nt"


def _cfg():
    c = dict(store.config().get("update") or {})
    if "source" not in c or c["source"] is None:  # не задано (старый config.yaml) — наш репозиторий
        c["source"] = DEFAULT_SOURCE
    return c


def _vkey(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "0"))) or (0,)


def newer(v):
    return _vkey(v) > _vkey(__version__)


# ---------- проверка ----------
def normalize_source(src):
    """Любая ссылка на репозиторий GitHub (…/releases, …/tree/main, .git) → «владелец/имя»."""
    src = str(src or "").strip()
    m = re.match(r"^(?:https?://)?(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?:[/?#].*)?$", src, re.I)
    return f"{m.group(1)}/{m.group(2)}" if m else src


def _github_latest(src):
    """Последний релиз на GitHub → (версия, ссылка на zip, что нового).

    Сначала через api.github.com. Если он недоступен или отвечает не JSON (так бывает,
    когда провайдер или VPN подменяет страницу), — по редиректу github.com/…/releases/latest."""
    import requests
    api_err = ""
    try:
        r = requests.get(f"https://api.github.com/repos/{src}/releases/latest", timeout=20,
                         headers={"Accept": "application/vnd.github+json"})
        if r.status_code == 404:
            raise RuntimeError(f"на GitHub нет публичных релизов в {src} (репозиторий приватный или релизов ещё нет)")
        if r.status_code == 200:
            try:
                j = r.json()
            except ValueError:
                j = None
                api_err = "api.github.com ответил не данными, а другой страницей"
            if isinstance(j, dict) and j.get("tag_name"):
                asset = next((a for a in j.get("assets") or [] if a.get("name") == ASSET), None)
                if not asset:
                    raise RuntimeError(f"в последнем релизе нет файла {ASSET}")
                return j["tag_name"].lstrip("vV"), asset["browser_download_url"], j.get("body") or ""
        else:
            api_err = f"api.github.com: HTTP {r.status_code}"
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001
        api_err = f"api.github.com недоступен ({str(e)[:80]})"
    # запасной путь: github.com/<src>/releases/latest перенаправляет на …/releases/tag/<версия>
    try:
        r = requests.get(f"https://github.com/{src}/releases/latest", timeout=20, allow_redirects=True)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"нет связи с GitHub ({api_err}; github.com: {str(e)[:80]}). Проверь интернет или VPN") from e
    m = re.search(r"/releases/tag/([^/?#]+)", r.url)
    if not m:
        raise RuntimeError(f"не удалось узнать последнюю версию на GitHub ({api_err}; github.com: HTTP {r.status_code})")
    tag = m.group(1)
    return tag.lstrip("vV"), f"https://github.com/{src}/releases/download/{tag}/{ASSET}", ""


def check():
    """Узнаёт последнюю версию по update.source. Возвращает state."""
    import requests
    src = normalize_source(_cfg().get("source"))
    if not src:
        state.update(status="idle", error="не указано, откуда брать обновления")
        return state
    state.update(status="checking", error="")
    try:
        if re.fullmatch(r"[\w.-]+/[\w.-]+", src):  # GitHub: владелец/репозиторий
            latest, url, notes = _github_latest(src)
        elif src.startswith("https://"):
            r = requests.get(src, timeout=20)
            r.raise_for_status()
            try:
                j = r.json()
            except ValueError:
                raise RuntimeError("по этой ссылке не описание обновления, а обычная страница. "
                                   "Впиши «владелец/репозиторий», например vadimzlatnyj-ui/content-farm") from None
            latest, url, notes = str(j.get("version", "")), str(j.get("url", "")), str(j.get("notes", ""))
            if not url.startswith("https://"):
                raise RuntimeError("в описании обновления нет ссылки https:// на архив")
        else:
            raise RuntimeError("источник обновлений: «владелец/репозиторий» на GitHub или ссылка https://")
        state.update(latest=latest, url=url, notes=notes[:2000], checked=time.strftime("%Y-%m-%d %H:%M"),
                     status="available" if newer(latest) else "uptodate")
    except Exception as e:  # noqa: BLE001
        state.update(status="error", error=str(e)[:300])
    return state


# ---------- скачивание и установка ----------
def _tmp():
    return os.path.join(store.DATA, "update")


def download_and_install():
    """Скачивает найденную новую версию и ставит её (программа перезапустится)."""
    import requests
    if not state.get("url"):
        check()
    if state["status"] != "available":
        return state
    if not _lock.acquire(blocking=False):
        return state
    try:
        os.makedirs(_tmp(), exist_ok=True)
        zp = os.path.join(_tmp(), ASSET)
        state.update(status="downloading", progress=0, error="")
        with requests.get(state["url"], stream=True, timeout=60) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length") or 0)
            done = 0
            with open(zp + ".part", "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        state["progress"] = round(done * 100 / total)
        os.replace(zp + ".part", zp)
        install_zip(zp)
    except Exception as e:  # noqa: BLE001
        state.update(status="error", error=str(e)[:300])
        store.log("Обновление", f"не удалось обновить: {str(e)[:200]}")
    finally:
        _lock.release()
    return state


def zip_version(zp):
    """Версия внутри архива (файл ContentFarm/version.txt) или ''."""
    with zipfile.ZipFile(zp) as z:
        for n in z.namelist():
            if n.replace("\\", "/").rstrip("/").endswith("ContentFarm/version.txt") or n == "version.txt":
                return z.read(n).decode("utf-8", "replace").strip()
    return ""


def install_zip(zp):
    """Распаковывает архив новой версии и запускает замену файлов после выхода программы."""
    if not supported():
        raise RuntimeError("обновлять сама себя умеет только ContentFarm.exe на Windows")
    state.update(status="installing", error="", progress=0)
    new_root = os.path.join(_tmp(), "new")
    shutil.rmtree(new_root, ignore_errors=True)
    with zipfile.ZipFile(zp) as z:
        infos = z.infolist()
        bad = [i.filename for i in infos
               if i.filename.startswith(("/", "\\")) or ".." in i.filename.replace("\\", "/").split("/")]
        if bad:
            raise RuntimeError("архив повреждён или не тот")
        have_ff = os.path.exists(os.path.join(store.ROOT, "ffmpeg.exe"))
        infos = [i for i in infos  # ffmpeg.exe уже есть — не распаковываем лишние 170 МБ
                 if not (have_ff and i.filename.replace("\\", "/").endswith("ffmpeg.exe"))]
        total = sum(i.file_size for i in infos) or 1
        n = len(infos) or 1
        done = 0
        for k, i in enumerate(infos, 1):  # по одному файлу — чтобы в панели был виден процент
            z.extract(i, new_root)
            done += i.file_size
            # половина — по размеру, половина — по числу файлов: в конце тысячи мелких файлов,
            # антивирус проверяет каждый, и по одному размеру казалось бы, что всё зависло на 98 %
            state["progress"] = min(99, int(50 * done / total + 50 * k / n))
            state["files"] = f"{k} из {n}"
    src = None
    for dp, dirs, files in os.walk(new_root):
        if "ContentFarm.exe" in files and "_internal" in dirs:
            src = dp
            break
    if not src:
        raise RuntimeError("в архиве нет ContentFarm.exe и папки _internal — это не архив программы")
    app = store.ROOT
    script = os.path.join(_tmp(), "install.ps1")

    def q(p):  # строка для PowerShell в одинарных кавычках
        return "'" + p.replace("'", "''") + "'"
    docs = [n for n in ("README.md", "КАК_ЗАПУСТИТЬ.txt", "version.txt") if os.path.exists(os.path.join(src, n))]
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "Start-Transcript -Path (Join-Path " + q(store.ROOT) + " 'update_log.txt') -Append -ErrorAction SilentlyContinue",
        f"$app = {q(app)}", f"$new = {q(src)}", f"$tmp = {q(_tmp())}",
        f"try {{ Wait-Process -Id {os.getpid()} -Timeout 90 -ErrorAction SilentlyContinue }} catch {{}}",
        "Start-Sleep -Seconds 2",
        "$old = Join-Path $app '_internal.old'",
        "if (Test-Path $old) { Remove-Item $old -Recurse -Force -ErrorAction SilentlyContinue }",
        "$ok = $false",
        "try {",
        "  Rename-Item (Join-Path $app '_internal') '_internal.old'",
        "  Move-Item (Join-Path $new '_internal') (Join-Path $app '_internal')",
        "  Copy-Item (Join-Path $new 'ContentFarm.exe') (Join-Path $app 'ContentFarm.exe') -Force",
        *[f"  Copy-Item (Join-Path $new {q(d)}) (Join-Path $app {q(d)}) -Force" for d in docs],
        "  if (Test-Path (Join-Path $new 'ffmpeg.exe')) { Copy-Item (Join-Path $new 'ffmpeg.exe') (Join-Path $app 'ffmpeg.exe') -Force }",
        "  $ok = $true",
        "} catch {",
        "  Add-Content (Join-Path $app 'update_error.txt') $_",
        "  if (-not (Test-Path (Join-Path $app '_internal')) -and (Test-Path $old)) { Rename-Item $old '_internal' }",
        "}",
        "if ($ok) { Remove-Item $old -Recurse -Force -ErrorAction SilentlyContinue }",
        "Remove-Item (Join-Path $tmp 'new') -Recurse -Force -ErrorAction SilentlyContinue",
        "Remove-Item (Join-Path $tmp '*.zip') -Force -ErrorAction SilentlyContinue",
        "Start-Process -FilePath (Join-Path $app 'ContentFarm.exe') -WorkingDirectory $app",
    ]
    with open(script, "w", encoding="utf-8-sig") as f:  # с BOM — чтобы PowerShell понял русские пути
        f.write("\r\n".join(lines) + "\r\n")
    ver = zip_version(zp) or "?"
    store.log("Обновление", f"ставлю версию {ver} — программа перезапустится через несколько секунд")
    state.update(status="restarting", latest=ver if ver != "?" else state.get("latest", ""))
    no_win, group, away = 0x08000000, 0x00000200, 0x01000000  # без окна, своя группа, вне job-объекта
    if _vtuple(ver) >= (2026, 12, 26):  # новая версия умеет ставить сама себя — без PowerShell
        cmd = [os.path.join(src, "ContentFarm.exe"), "--finish-update", app, str(os.getpid())]
        cwd = src
    else:
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script]
        cwd = _tmp()
    try:
        try:
            subprocess.Popen(cmd, creationflags=no_win | group | away, close_fds=True, cwd=cwd)
        except OSError:  # выйти из job-объекта не разрешено — без этого флага
            subprocess.Popen(cmd, creationflags=no_win | group, close_fds=True, cwd=cwd)
    except OSError as e:
        state.update(status="error", error=f"не запустилась установка ({e})")
        raise RuntimeError("не запустилась установка: обнови вручную — замени ContentFarm.exe и папку _internal") from e
    threading.Timer(1.5, lambda: os._exit(0)).start()  # даём панели ответить и выходим


def _vtuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


def cleanup_after_update():
    """После обновления: убрать распакованную копию и старую папку _internal.old."""
    if not supported():
        return
    for p in (os.path.join(_tmp(), "new"), os.path.join(store.ROOT, "_internal.old")):
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)


# ---------- автоматически ----------
def busy():
    return any(j["status"] == "working" for j in store.state()["jobs"])


def loop():
    """Раз в 6 часов проверяет обновления; с update.auto — ставит сам, когда ничего не нарезается."""
    try:
        cleanup_after_update()
    except Exception:  # noqa: BLE001
        pass
    time.sleep(20)  # первая проверка вскоре после запуска
    while True:
        c = _cfg()
        if c.get("source") and c.get("check", True):
            check()
            if state["status"] == "available":
                store.log("Обновление", f"доступна новая версия {state['latest']} (сейчас {__version__})")
                if c.get("auto") and supported():
                    while busy():
                        time.sleep(60)
                    download_and_install()
        time.sleep(6 * 3600)


def info():
    c = _cfg()
    return {**{k: v for k, v in state.items()}, "current": __version__, "supported": supported(),
            "source": c.get("source", ""), "auto": bool(c.get("auto")), "frozen": store.FROZEN,
            "page": page_url(c.get("source", "")), "update_error": _last_error()}


def page_url(src):
    """Страница, где лежат все версии (для ссылки в панели)."""
    src = str(src or "").strip()
    if re.fullmatch(r"[\w.-]+/[\w.-]+", src):
        return f"https://github.com/{src}/releases"
    return src if src.startswith("https://") else ""


def _last_error():
    p = os.path.join(store.ROOT, "update_error.txt")
    try:
        if os.path.exists(p) and time.time() - os.path.getmtime(p) < 3 * 86400:
            return open(p, encoding="utf-8", errors="replace").read()[-500:]
    except OSError:
        pass
    return ""


if __name__ == "__main__":  # pragma: no cover
    print(json.dumps(info(), ensure_ascii=False, indent=1))
    sys.exit(0)
