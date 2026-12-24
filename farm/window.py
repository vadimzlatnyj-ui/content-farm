"""Окно программы: панель открывается в своём окне, без браузера и чёрной консоли.

Windows: окно на движке Edge WebView2 (есть в Windows 11 и обновлённой Windows 10). Нет WebView2 —
окно-приложение Microsoft Edge, нет и его — обычный браузер. Крестик прячет окно в трей."""
import os
import subprocess
import threading
import time
import webbrowser

from . import store

TITLE = "Контент-ферма"
state = {"kind": "none", "visible": False, "quitting": False, "url": ""}
_win = [None]
_hint = [False]


def _tray_on():
    from . import tray
    return tray.active()


def _open_fallback():
    """Без WebView2: окно-приложение Edge или браузер."""
    url = state["url"]
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
        exe = os.path.join(os.environ.get(base, ""), "Microsoft", "Edge", "Application", "msedge.exe")
        if os.name == "nt" and os.path.isfile(exe):
            subprocess.Popen([exe, f"--app={url}"])
            return
    webbrowser.open(url)


def show():
    """Показать окно (из трея, при повторном запуске программы)."""
    w = _win[0]
    if w is None:
        if state["kind"] in ("fallback", "browser"):
            _open_fallback()
        return
    try:
        w.show()
        if state.get("min"):
            w.restore()
        state["visible"] = True
    except Exception as e:  # noqa: BLE001
        store.log("Окно", f"не удалось показать окно ({str(e)[:100]}) — открываю иначе")
        _open_fallback()


def _hide():
    w = _win[0]
    if w is None:
        return
    w.hide()
    state["visible"] = False
    if not _hint[0]:  # один раз за запуск подсказываем, куда делось окно
        _hint[0] = True
        from . import tray
        tray.notify("Ферма работает дальше. Открыть или выключить — значок у часов.")


def _on_closing():
    if state["quitting"]:
        return True
    if _tray_on():
        threading.Thread(target=_hide, daemon=True).start()  # не из обработчика: окно в этот момент занято
        return False
    threading.Thread(target=quit_app, daemon=True).start()
    return False


def quit_app():
    """Выключить ферму вместе с её ffmpeg и загрузками."""
    if state["quitting"]:
        return
    state["quitting"] = True
    store.log("Ферма", "выключаюсь")
    try:
        store.save()
    except Exception:  # noqa: BLE001
        pass
    from . import tray
    tray.stop()
    if os.name == "nt":
        try:
            subprocess.Popen(["taskkill", "/PID", str(os.getpid()), "/T", "/F"])
            time.sleep(4)
        except OSError:
            pass
    os._exit(0)


def _webview():
    if os.name != "nt":
        return None
    try:
        import webview
        from webview.platforms import winforms
        if not winforms._is_chromium():
            store.log("Окно", "нет Edge WebView2 — открываю панель через Edge или браузер")
            return None
        return webview
    except Exception as e:  # noqa: BLE001
        store.log("Окно", f"своё окно недоступно ({str(e)[:150]}) — открываю панель через Edge или браузер")
        return None


def run(url, visible=True):
    """Показывает окно и держит программу запущенной. Вызывать из главного потока."""
    state["url"] = url
    wv = _webview()
    if wv:
        try:
            wv.settings["ALLOW_DOWNLOADS"] = True
            import ctypes
            sw, sh = (ctypes.windll.user32.GetSystemMetrics(i) for i in (0, 1))  # маленький экран — окно меньше
            w = wv.create_window(TITLE, url, width=min(1320, max(700, sw - 60)), height=min(900, max(560, sh - 90)),
                                 min_size=(420, 560),
                                 hidden=not visible,
                                 text_select=True, background_color="#0E0C16")
            w.events.closing += _on_closing
            w.events.minimized += lambda: state.update(min=True)
            w.events.restored += lambda: state.update(min=False)
            w.events.maximized += lambda: state.update(min=False)
            _win[0] = w
            state.update(kind="webview", visible=visible)
            wv.start(gui="edgechromium", private_mode=False,
                     storage_path=os.path.join(store.DATA, "webview"))
            if state["quitting"]:
                time.sleep(5)
                return
            store.log("Окно", "окно закрылось — ферма работает в трее")
        except Exception as e:  # noqa: BLE001
            store.log("Окно", f"ошибка окна ({str(e)[:200]}) — открываю панель через Edge или браузер")
        _win[0] = None
    state.update(kind="fallback", visible=False)
    if visible and not wv:
        _open_fallback()
    while True:
        time.sleep(3600)
