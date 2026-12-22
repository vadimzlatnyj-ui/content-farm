"""Контент-ферма. Запуск:
  ContentFarm.exe  (или python run.py)        — всё сразу: запись, монтаж, публикация, панель (http://localhost:8000)
  ContentFarm.exe example                     — собрать пример ролика в clips/example.mp4
  ContentFarm.exe process ФАЙЛ [НИК]          — смонтировать шортсы из куска стрима / любого видео
  ContentFarm.exe video ФАЙЛ|ПАПКА|ССЫЛКА [НАЗВАНИЕ]   — нарезать обычное видео
  ContentFarm.exe series ФАЙЛ|ПАПКА|ССЫЛКА [НАЗВАНИЕ]  — нарезать сериал (папку с сериями)
"""
import os
import sys
import threading
import traceback
import webbrowser

if len(sys.argv) >= 4 and sys.argv[1] == "--finish-update":  # новая версия ставит сама себя
    from farm.finish_update import finish
    finish(sys.argv[2], int(sys.argv[3]))
    sys.exit(0)

from farm import netfix, store

netfix.apply()  # streamlink + yt-dlp вместе ломали запросы yt-dlp
store.load_env()


def _quiet_disconnects():
    """Windows пишет длинную ошибку WinError 10054 каждый раз, когда браузер обрывает соединение
    (перемотал или закрыл ролик в панели). Это не ошибка фермы — прячем эти сообщения."""
    import logging

    class _Drop(logging.Filter):
        def filter(self, rec):
            exc = rec.exc_info[1] if rec.exc_info else None
            return not (isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError))
                        or "_call_connection_lost" in rec.getMessage())

    logging.getLogger("asyncio").addFilter(_Drop())


def main():
    args = [a for a in sys.argv[1:] if a != "--autostart"]
    if "--autostart" in sys.argv and not any(j["status"] in ("queued", "working") for j in store.state()["jobs"]):
        return  # запущены Windows, а продолжать нечего — не запускаемся
    if not store.FFMPEG:
        print("Не найден ffmpeg. Положи ffmpeg.exe рядом с программой или установи: winget install Gyan.FFmpeg")
        if store.FROZEN:
            input("Нажми Enter, чтобы закрыть...")
        return
    if args and args[0] == "example":
        from farm.example import make_example
        out = os.path.join(store.CLIPS, "example.mp4")
        make_example(out)
        print("Готово:", out)
        if store.FROZEN and os.name == "nt":
            os.startfile(out)  # noqa: S606
        return
    if args and args[0] == "process":
        from farm import pipeline
        pipeline.ensure_pool()
        n = pipeline.process_chunk(args[1], args[2] if len(args) > 2 else "test")
        print(f"Готово роликов: {n}. Смотри папку clips/")
        return
    if args and args[0] in ("video", "series"):
        from farm import pipeline, sources
        if len(args) < 2:
            print(__doc__)
            return
        cfg = store.config()
        pipeline.ensure_pool()
        jobs = sources.add(args[0], args[1], args[2] if len(args) > 2 else "")
        ids = {j["id"] for j in jobs}
        names = {j["name"] for j in jobs if j["name"]}
        while True:  # плейлист может добавить новые задания — обрабатываем, пока есть свои
            todo = [j for j in store.state()["jobs"] if j["status"] == "queued"
                    and (j["id"] in ids or (j.get("name") and j.get("name") in names))]
            if not todo:
                break
            ids.add(todo[0]["id"])
            sources.run_job(todo[0], cfg)
            names |= {x["name"] for x in store.state()["jobs"] if x["id"] in ids and x.get("name")}
        done = [store.get_job(i) for i in ids]
        print(f"Готово роликов: {sum((j or {}).get('clips', 0) for j in done)}. Смотри папку clips/")
        for j in done:
            if j and j.get("error"):
                print("Ошибка:", j.get("name"), j["error"])
        return

    import uvicorn
    from farm import panel, pipeline, publisher, recorder
    _quiet_disconnects()

    store.log("Ферма", "запуск")
    from farm import campaigns
    campaigns.apply()
    recorder.start_all()
    from farm import updater
    for fn in (pipeline.montage_loop, publisher.loop, pipeline.cleanup_loop, updater.loop):
        threading.Thread(target=fn, daemon=True).start()
    from farm import winauto
    winauto.start()
    queued = sum(1 for j in store.state()["jobs"] if j["status"] in ("queued", "working"))
    if queued:
        store.log("Ферма", f"продолжаю задания: {queued} в очереди (прерванное начнётся заново)")
    from farm import remote
    port = int(os.environ.get("FARM_PORT") or store.config().get("panel_port", 8000))
    host = os.environ.get("FARM_HOST", "127.0.0.1")
    if remote.server_mode():  # сервер / Docker: панель слушает все адреса, вход только по паролю
        print(f"\n  Панель: http://<адрес сервера>:{port}  (вход по паролю PANEL_PASSWORD)\n")
        if not remote.password():
            print("  ВНИМАНИЕ: не задан PANEL_PASSWORD — с других устройств войти не получится.\n")
    else:
        print(f"\n  Панель: http://localhost:{port}\n  Пока это окно открыто, ферма работает.\n")
        if (store.config().get("remote") or {}).get("enabled") and remote.password():
            remote.start_lan(panel.app)
            for u in remote.lan_urls():
                print(f"  С телефона (та же сеть Wi‑Fi): {u}")
        from farm import tray
        if tray.start(f"http://localhost:{port}"):
            print("  Ферма в трее (значок у часов): правый клик — панель, пауза, выход.\n")
        if not os.environ.get("FARM_NO_BROWSER") and "--autostart" not in sys.argv:
            threading.Timer(2, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    uvicorn.run(panel.app, host=host, port=port, log_level="warning", log_config=None)


if __name__ == "__main__":
    if os.name == "nt":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
            os.system("title Контент-ферма")  # noqa: S605,S607
        except Exception:  # noqa: BLE001
            pass
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        try:
            from farm import tray
            tray.show_console(True)  # окно могло быть спрятано в трей — покажем ошибку
        except Exception:  # noqa: BLE001
            pass
        if store.FROZEN:
            input("\nОшибка. Нажми Enter, чтобы закрыть...")
