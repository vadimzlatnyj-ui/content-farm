"""Пример шортса: сверху заглушка «Твоё видео здесь», снизу залипалка, вставка рекламы."""
import os
import tempfile

from . import compose, store, zalip
from .pipeline import ad_settings


def make_example(out, preset="rings", seconds=20):
    cfg = store.config()
    tmp = tempfile.mkdtemp(prefix="ex_")
    zv, zw = os.path.join(tmp, "z.mp4"), os.path.join(tmp, "z.wav")
    zalip.render(zv, preset, seconds=seconds, palette="rainbow", seed=7, wav_path=zw)
    ad = ad_settings(cfg) or {"mode": "slot", "start": 6, "duration": 5, "label": "Реклама · {s} сек"}
    compose.compose(out, zv, None, duration=seconds, title="Подпись к ролику пишет нейросеть",
                    subtitles=[(1, 4, "а вот тут субтитры"), (4.2, 7, "со словами стримера")],
                    ad=ad, pings_wav=zw, family=cfg.get("font", "Montserrat"))
    return out
