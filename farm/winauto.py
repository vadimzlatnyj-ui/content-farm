"""Windows: продолжить нарезку после перезагрузки и не давать уснуть, пока ферма работает.

Запись в автозагрузке (HKCU\\...\\Run) есть, только пока в очереди есть задания: перезагрузился
компьютер посреди нарезки — ферма запустится сама и продолжит; очередь пуста — запись убирается,
и с Windows ферма не запускается."""
import os
import sys
import threading
import time

from . import store

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "ContentFarm"


def supported():
    return os.name == "nt" and store.FROZEN


def autostart_on():
    if not supported():
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            v, _ = winreg.QueryValueEx(k, NAME)
        return os.path.normcase(sys.executable) in os.path.normcase(v)
    except OSError:
        return False


def set_autostart(on):
    if not supported():
        raise RuntimeError("автозапуск есть только у ContentFarm.exe на Windows")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:  # --autostart: без открытия браузера
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, f'"{sys.executable}" --autostart')
        else:
            try:
                winreg.DeleteValue(k, NAME)
            except OSError:
                pass


def busy():
    return any(j["status"] in ("queued", "working") for j in store.state()["jobs"])


def awake_loop():
    """Пока есть задания — Windows не уходит в сон, и ферма записана в автозагрузку."""
    if os.name != "nt":
        return
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    on, reg = None, None
    while True:
        try:
            b = busy()
            cfg = store.config()
            want = b and cfg.get("keep_awake", True)
            want_reg = b and cfg.get("resume_after_reboot", True) and supported()
        except Exception:  # noqa: BLE001
            want, want_reg = False, reg
        if want != on:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if want else 0))
            on = want
        if want_reg != reg:
            try:
                set_autostart(bool(want_reg))
                reg = want_reg
            except Exception:  # noqa: BLE001
                pass
        time.sleep(20)


def start():
    threading.Thread(target=awake_loop, daemon=True).start()
