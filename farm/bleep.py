"""Запикивание мата: в звуке — писк поверх тишины, в субтитрах — «б***»."""
import re

_PREF = r"(?:за|на|вы|от|ото|по|при|раз|рас|у|до|об|обо|пере|под|подъ|въ|съ|изъ|долбо|недо|)"
_PATTERNS = [
    r"ху[йеёяию]",
    r"пизд",
    r"^бля",
    r"муд[аои]",
    r"п[ие]д[оа]р",
    r"^педик",
    r"гандон",
    r"залуп",
    r"шлюх",
    r"^су(?:ка|ки|ку|кой|чк|чар|чь)",
    r"^" + _PREF + r"[её]б(?:а|у|л|н|и|ё|е|о|с|т|ыв|$)",
    r"[её]б(?:ан|ал|ну|ыр)",
]
_RX = re.compile("|".join(_PATTERNS))
_SAFE = ("страху", "бляха", "бляху", "бляш", "ебург", "употреб", "небоск", "хлеб", "колеба", "погреб", "гребе", "сугроб")


def is_bad(word):
    w = re.sub(r"[^а-яё]", "", str(word).lower())
    if len(w) < 3 or any(s in w for s in _SAFE):
        return False
    return bool(_RX.search(w))


def mask(word):
    m = re.match(r"^(\W*)(\w)(\w*)(\W*)$", str(word))
    if not m:
        return "***"
    return m.group(1) + m.group(2) + "*" * max(2, len(m.group(3))) + m.group(4)


def intervals(transcript, start, end, pad=0.05):
    """[(с, по)] относительно начала ролика — где пикать."""
    out = []
    for _s, _e, _t, words in transcript:
        for ws, we, w in words or []:
            if we < start or ws > end or not is_bad(w):
                continue
            a, b = max(0.0, ws - start - pad), min(end - start, we - start + pad)
            if out and a <= out[-1][1]:
                out[-1] = (out[-1][0], max(out[-1][1], b))
            elif b > a:
                out.append((a, b))
    return out


def mask_subs(subs):
    return [(s, e, " ".join(mask(w) if is_bad(w) else w for w in str(t).split())) for s, e, t in subs or []]
