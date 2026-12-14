"""streamlink и yt-dlp оба подменяют urllib3.util.url._PERCENT_RE. Если загружены оба,
обёртка yt-dlp вокруг обёртки streamlink теряет метод .sub, и любой запрос yt-dlp падает:
AttributeError: 'Urllib3UtilUrlPercentReOverride' object has no attribute 'sub'.
Здесь обе библиотеки загружаются, а затем ставится одна общая исправная подмена."""
import re


class _PercentRe:
    """Не меняет регистр %xx в ссылках (как хотят обе библиотеки), остальное — как у обычного re."""

    def __init__(self):
        self.re = re.compile(r"%[a-fA-F0-9]{2}")

    def __getattr__(self, item):
        return getattr(self.re, item)

    def subn(self, repl, string, *args, **kwargs):
        return string, len(self.re.findall(string))


def apply():
    try:
        import urllib3.util.url as u
    except Exception:  # noqa: BLE001
        return
    for mod in ("streamlink.session.http", "yt_dlp.networking._requests"):
        try:
            __import__(mod)
        except Exception:  # noqa: BLE001
            pass
    if hasattr(u, "_PERCENT_RE"):
        u._PERCENT_RE = _PercentRe()
