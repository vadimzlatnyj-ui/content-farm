"""Значок в трее Windows: ферма работает в фоне, когда окно закрыто."""
import os
import threading
import time

from . import store

_state = {"icon": None}


def supported():
    return os.name == "nt"


def active():
    return _state["icon"] is not None


def notify(text):
    try:
        if _state["icon"]:
            _state["icon"].notify(text, "Контент-ферма")
    except Exception:  # noqa: BLE001
        pass


def stop():
    try:
        if _state["icon"]:
            _state["icon"].visible = False
            _state["icon"].stop()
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


def start():
    """Запускает значок в трее (только Windows). Возвращает True, если получилось."""
    if not supported() or not (store.config().get("tray") or {}).get("enabled", True):
        return False
    try:
        import pystray
    except Exception as e:  # noqa: BLE001
        store.log("Ферма", f"трей недоступен ({e}) — крестик будет выключать программу")
        return False
    from . import window, winproc

    def toggle_pause(icon, _item):
        store.set_paused(not store.paused())
        icon.icon = _image()

    def open_log(_icon, _item):
        if os.path.exists(winproc.log_path()):
            os.startfile(winproc.log_path())  # noqa: S606

    menu = pystray.Menu(
        pystray.MenuItem("Открыть", lambda _i, _: window.show(), default=True),
        pystray.MenuItem("Пауза", toggle_pause, checked=lambda _: store.paused()),
        pystray.MenuItem("Журнал работы", open_log),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Выключить ферму", lambda _i, _: threading.Thread(target=window.quit_app).start()),
    )
    icon = pystray.Icon("ContentFarm", _image(), "Контент-ферма", menu)

    def run():
        try:
            icon.run()
        except Exception as e:  # noqa: BLE001
            store.log("Ферма", f"трей не запустился ({str(e)[:100]}) — крестик будет выключать программу")
        _state["icon"] = None

    _state["icon"] = icon
    threading.Thread(target=run, daemon=True, name="tray").start()

    def refresh():  # значок паузы, если её поставили из панели
        last = store.paused()
        while _state["icon"] is icon:
            p = store.paused()
            if p != last:
                last = p
                try:
                    icon.icon = _image()
                    icon.title = "Контент-ферма — пауза" if p else "Контент-ферма"
                except Exception:  # noqa: BLE001
                    pass
            time.sleep(3)

    threading.Thread(target=refresh, daemon=True).start()
    return True
