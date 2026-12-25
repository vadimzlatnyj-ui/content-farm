"""Программа без консоли: журнал в файл и никаких мелькающих чёрных окон у ffmpeg и других помощников.
Только стандартная библиотека — подключается раньше всего остального."""
import os
import subprocess
import sys
import threading
import weakref

_children = {}  # поток → запущенные им процессы


def log_path():
    root = os.environ.get("FARM_HOME") or os.path.dirname(os.path.abspath(sys.executable))
    return os.path.join(root, "data", "farm.log")


def _parent_console():
    """Запустили командой из PowerShell (ContentFarm.exe video …) — печатаем туда же."""
    if os.name != "nt" or len(sys.argv) < 2 or sys.argv[1].startswith("--"):
        return
    try:
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):
            f = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)  # noqa: SIM115
            sys.stdout = sys.stdout or f
            sys.stderr = sys.stderr or f
    except OSError:
        pass


def setup():
    if sys.stdout is None or sys.stderr is None:
        _parent_console()
    if sys.stdout is None or sys.stderr is None:  # exe без консоли: печатать некуда
        try:
            p = log_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            if os.path.exists(p) and os.path.getsize(p) > 5_000_000:
                os.replace(p, p + ".old")
            f = open(p, "a", encoding="utf-8", errors="replace", buffering=1)  # noqa: SIM115
        except OSError:
            f = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f
    if sys.stdin is None:
        sys.stdin = open(os.devnull, encoding="utf-8")  # noqa: SIM115
    if not getattr(subprocess.Popen, "_farm_hidden", False):
        orig = subprocess.Popen.__init__
        new_console, detached, no_window = 0x10, 0x08, 0x08000000

        def init(self, *a, **k):
            if len(a) < 14:  # creationflags передают по имени
                fl = k.get("creationflags", 0) or 0
                if os.name == "nt" and not fl & (new_console | detached):
                    k["creationflags"] = fl | no_window
            orig(self, *a, **k)
            t = threading.get_ident()
            alive = [r for r in _children.get(t, []) if r() is not None and r().returncode is None]
            _children[t] = alive + [weakref.ref(self)]

        subprocess.Popen.__init__ = init
        subprocess.Popen._farm_hidden = True


def kill_children(tid):
    """Останавливает ffmpeg и других помощников, которых запустил этот поток."""
    n = 0
    for r in list(_children.get(tid, [])):
        p = r()
        if p is not None and p.returncode is None:
            try:
                p.kill()
                n += 1
            except OSError:
                pass
    return n


def message(text, title="Контент-ферма"):
    """Сообщение об ошибке окном: консоли у программы нет."""
    print(text, flush=True)
    if os.name == "nt" and getattr(sys, "frozen", False) and not os.environ.get("FARM_NO_BROWSER"):
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, str(text), title, 0x10)
