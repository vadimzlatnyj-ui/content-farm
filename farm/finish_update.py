"""Замена файлов при обновлении — без PowerShell.

Старая программа распаковывает новую версию в data/update/new/ContentFarm, запускает оттуда
НОВЫЙ ContentFarm.exe с ключом --finish-update ПАПКА_ПРОГРАММЫ PID и выходит. Новый exe ждёт,
пока старый закроется, копирует свои файлы на место старых, запускает программу и выходит.
Только стандартная библиотека: модуль работает до загрузки остальной фермы.
"""
import os
import shutil
import subprocess
import sys
import time

DOCS = ("README.md", "КАК_ЗАПУСТИТЬ.txt", "version.txt")


def _log(app, msg):
    try:
        with open(os.path.join(app, "update_log.txt"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def _retry(fn, what, app, seconds=120):
    """Повторяет fn, пока Windows держит файлы (старая программа ещё закрывается, антивирус проверяет)."""
    end = time.time() + seconds
    while True:
        try:
            return fn()
        except OSError as e:
            if time.time() > end:
                raise RuntimeError(f"{what}: {e}") from e
            time.sleep(1)


def _wait_pid(pid, seconds=120):
    if os.name != "nt" or not pid:
        return
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if h:
        k.WaitForSingleObject(h, seconds * 1000)
        k.CloseHandle(h)


def start_app(app):
    exe = os.path.join(app, "ContentFarm.exe")
    flags = 0
    if os.name == "nt":
        flags = 0x00000010 | 0x00000200  # своё окно консоли, своя группа процессов
    subprocess.Popen([exe], cwd=app, creationflags=flags, close_fds=True)


def finish(app, pid):
    new = os.path.dirname(os.path.abspath(sys.executable))
    _log(app, f"замена файлов: {new} → {app}")
    _wait_pid(pid)
    time.sleep(1.5)
    cur = os.path.join(app, "_internal")
    old = os.path.join(app, "_internal.old")
    ok = False
    try:
        if os.path.isdir(old):
            shutil.rmtree(old, ignore_errors=True)
        _retry(lambda: os.rename(cur, old), "не переименовать старую папку _internal", app)
        try:
            shutil.copytree(os.path.join(new, "_internal"), cur)
            _retry(lambda: shutil.copy2(os.path.join(new, "ContentFarm.exe"), os.path.join(app, "ContentFarm.exe")),
                   "не заменить ContentFarm.exe", app)
            for n in DOCS + ("ffmpeg.exe",):
                if os.path.exists(os.path.join(new, n)):
                    try:
                        shutil.copy2(os.path.join(new, n), os.path.join(app, n))
                    except OSError as e:
                        _log(app, f"не скопирован {n}: {e}")
            ok = True
        except Exception:
            shutil.rmtree(cur, ignore_errors=True)  # возвращаем старую версию
            os.rename(old, cur)
            raise
    except Exception as e:  # noqa: BLE001
        _log(app, f"ОШИБКА: {e}")
        try:
            with open(os.path.join(app, "update_error.txt"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M ") + str(e) + "\n")
        except OSError:
            pass
    if ok:
        shutil.rmtree(old, ignore_errors=True)  # что не удалилось — уберёт программа при запуске
        _log(app, "готово")
    try:
        start_app(app)
    except OSError as e:
        _log(app, f"не запустилась программа: {e}")
