"""Видеокарта NVIDIA для распознавания речи.

faster-whisper на видеокарте нужны библиотеки NVIDIA (cuBLAS и cuDNN для CUDA 12). В программу они
не входят (~1 ГБ), поэтому по кнопке в панели скачиваются один раз — официальные пакеты NVIDIA с
pypi.org — и раскладываются в data/cuda. Проверяется контрольная сумма каждого файла.
"""
import hashlib
import os
import shutil
import subprocess
import threading
import zipfile

from . import store

# версии под CTranslate2 4.x (CUDA 12, cuDNN 9)
PACKAGES = [("nvidia-cublas-cu12", "12.6.4.1"), ("nvidia-cudnn-cu12", "9.5.1.17")]
NEED = ("cublas64_12.dll", "cublasLt64_12.dll", "cudnn64_9.dll")

state = {"status": "idle", "progress": 0, "error": "", "step": ""}
_lock = threading.Lock()
_dirs = []


def folder():
    return os.path.join(store.DATA, "cuda")


def installed():
    d = folder()
    return all(os.path.exists(os.path.join(d, n)) for n in NEED)


def setup_path():
    """Показывает библиотекам NVIDIA из data/cuda загрузчику Windows (до загрузки модели речи)."""
    d = folder()
    if os.name != "nt" or not os.path.isdir(d) or _dirs:
        return
    try:
        _dirs.append(os.add_dll_directory(d))
    except (OSError, AttributeError):
        pass
    os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


def card():
    """{'name', 'total', 'used'} видеокарты NVIDIA по nvidia-smi или None."""
    exe = shutil.which("nvidia-smi") or (r"C:\Windows\System32\nvidia-smi.exe" if os.name == "nt" else None)
    if not exe or not os.path.exists(exe):
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        name, total, used = [x.strip() for x in out.strip().splitlines()[0].split(",")]
        return {"name": name, "total": int(total), "used": int(used)}
    except Exception:  # noqa: BLE001
        return None


def info():
    return {**state, "installed": installed(), "card": card(), "windows": os.name == "nt",
            "device": store.config()["montage"].get("whisper_device", "auto")}


def _wheel(name, version):
    import requests
    r = requests.get(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30)
    r.raise_for_status()
    for f in r.json()["urls"]:
        if f["filename"].endswith("win_amd64.whl"):
            return f["url"], f["size"], f["digests"]["sha256"]
    raise RuntimeError(f"нет пакета {name} {version} для Windows")


def _install():
    import requests
    d = folder()
    tmp = os.path.join(store.DATA, "cuda_tmp")
    os.makedirs(tmp, exist_ok=True)
    os.makedirs(d, exist_ok=True)
    wheels = [_wheel(n, v) for n, v in PACKAGES]
    total = sum(w[1] for w in wheels) or 1
    done = 0
    for (name, _v), (url, _size, sha) in zip(PACKAGES, wheels):
        state["step"] = f"скачиваю {name}"
        path = os.path.join(tmp, name + ".whl")
        h = hashlib.sha256()
        with requests.get(url, stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(path, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
                    h.update(chunk)
                    done += len(chunk)
                    state["progress"] = min(95, int(done * 95 / total))
        if h.hexdigest() != sha:
            raise RuntimeError(f"{name}: файл скачался повреждённым — попробуй ещё раз")
        state["step"] = f"распаковываю {name}"
        with zipfile.ZipFile(path) as z:
            for i in z.infolist():
                if i.filename.lower().endswith(".dll") and "/bin/" in i.filename.replace("\\", "/"):
                    with z.open(i) as src, open(os.path.join(d, os.path.basename(i.filename)), "wb") as dst:
                        shutil.copyfileobj(src, dst)
        os.remove(path)
    shutil.rmtree(tmp, ignore_errors=True)
    if not installed():
        raise RuntimeError("в пакетах NVIDIA не нашлись нужные библиотеки")


def install():
    if not _lock.acquire(blocking=False):
        return
    state.update(status="installing", progress=0, error="", step="")

    def run():
        try:
            _install()
            setup_path()
            from . import highlights
            highlights.reset_whisper()  # следующая серия — уже на видеокарте
            state.update(status="done", progress=100, step="")
            store.log("Монтаж", "библиотеки NVIDIA скачаны — распознавание речи пойдёт на видеокарте")
        except Exception as e:  # noqa: BLE001
            state.update(status="error", error=str(e)[:300])
            store.log("Монтаж", f"библиотеки NVIDIA не скачались: {str(e)[:200]}")
        finally:
            _lock.release()
    threading.Thread(target=run, daemon=True).start()


def remove():
    shutil.rmtree(folder(), ignore_errors=True)
    from . import highlights
    highlights.reset_whisper()
    state.update(status="idle", progress=0, error="", step="")
