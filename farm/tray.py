"""Значок в трее Windows: ферма работает в фоне, окно консоли можно спрятать."""
import os
import threading
import webbrowser

from . import store

_state = {"icon": None, "shown": True, "url": ""}


def supported():
    return os.name == "nt"


def _console():
    import ctypes
    return ctypes.windll.kernel32.GetConsoleWindow()


def show_console(v):
    if not supported():
        return
    try:
        import ctypes
        h = _console()
        if h:
            ctypes.windll.user32.ShowWindow(h, 5 if v else 0)  # SW_SHOW / SW_HIDE
            _state["shown"] = bool(v)
    except Exception:  # noqa: BLE001
        pass


def _image():
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((2, 2, 62, 62), 14, fill=(46, 204, 113, 255))
    d.polygon([(22, 16), (22, 48), (48, 32)], fill=(255, 255, 255, 255))  # «плей»
    if store.paused():
        d.rectangle((40, 40, 62, 62), fill=(255, 179, 71, 255))
        d.rectangle((45, 44, 49, 58), fill=(0, 0, 0, 255))
        d.rectangle((53, 44, 57, 58), fill=(0, 0, 0, 255))
    return im


def _quit(icon, _item=None):
    store.log("Ферма", "выход из трея")
    try:
        icon.visible = False
        icon.stop()
    finally:
        os._exit(0)


def start(url):
    """Запускает значок в трее (только Windows). Возвращает True, если получилось."""
    if not supported() or not (store.config().get("tray") or {}).get("enabled", True):
        return False
    try:
        import pystray
    except Exception as e:  # noqa: BLE001
        store.log("Ферма", f"трей недоступен ({e}) — работаю в окне")
        return False
    _state["url"] = url

    def toggle_pause(icon, _item):
        store.set_paused(not store.paused())
        store.log("Ферма", "пауза (из трея)" if store.paused() else "продолжаю (из трея)")
        icon.icon = _image()

    menu = pystray.Menu(
        pystray.MenuItem("Открыть панель", lambda i, _: webbrowser.open(url), default=True),
        pystray.MenuItem("Пауза", toggle_pause, checked=lambda _: store.paused()),
        pystray.MenuItem("Показать окно с логом", lambda i, _: show_console(not _state["shown"]),
                         checked=lambda _: _state["shown"]),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Выход (остановить ферму)", _quit),
    )
    icon = pystray.Icon("ContentFarm", _image(), "Контент-ферма", menu)
    _state["icon"] = icon
    threading.Thread(target=icon.run, daemon=True, name="tray").start()

    def refresh():  # значок паузы, если её поставили из панели
        last = None
        while True:
            p = store.paused()
            if p != last:
                last = p
                try:
                    icon.icon = _image()
                    icon.title = "Контент-ферма — пауза" if p else "Контент-ферма"
                except Exception:  # noqa: BLE001
                    pass
            threading.Event().wait(3)

    threading.Thread(target=refresh, daemon=True).start()
    if (store.config().get("tray") or {}).get("hide_window", True):
        show_console(False)
    return True
