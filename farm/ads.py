"""Реклама в роликах по регламенту рекламных кампаний (например, Playerok).

Режимы (ad.mode):
  banner  — стандартный баннер на весь ролик (картинка, GIF или видео, зацикливается);
  midroll — «баннер с озвучкой»: в нужный момент кадр останавливается, поверх стоп-кадра полностью
            проигрывается видео-мидролл со своим звуком (звук ролика на это время замолкает),
            потом ролик продолжается. Если итоговый ролик длиннее 30 с — с 30-й секунды до конца
            добавляется стандартный баннер. Ролики короче 12 с получают стандартный баннер;
  drop    — «дроп»: стоп-кадр размывается и темнеет, по центру проигрывается баннер с озвучкой, потом
            ролик продолжается. По одной вставке на каждую минуту, перед развязкой или в середине,
            не в первые 3 секунды и не в самом конце;
  slot    — свой интервал: баннер с N-й секунды на M секунд (с обратным отсчётом).

Когда ставится мидролл (midroll_at: auto):
  12–20 с — в середине ролика (но не в последние 3 секунды);
  от 20 с — на 10-й секунде.
"""
import math
import os
import random
import re
import subprocess

import numpy as np

from . import store

W, H = 1080, 1920
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
GIF_EXT = (".gif",)
VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi")
BANNER_EXT = IMAGE_EXT + GIF_EXT + VIDEO_EXT
MIN_SHARE = 1 / 6  # баннер должен занимать не меньше 1/6 экрана

CHROMA = {"green": "0x00FF00", "blue": "0x0000FF", "black": "0x000000", "white": "0xFFFFFF"}


def resolve(path):
    """Файл или папка с файлами рекламы (абсолютный путь) либо None."""
    if not path:
        return None
    p = path if os.path.isabs(path) else os.path.join(store.ROOT, path)
    if os.path.isdir(p):
        return p if files(p) else None
    return p if os.path.exists(p) else None


def files(path):
    """Все файлы рекламы: путь к файлу → [он], к папке → её картинки и видео."""
    if not path:
        return []
    p = path if os.path.isabs(path) else os.path.join(store.ROOT, path)
    if os.path.isdir(p):
        return sorted(os.path.join(p, n) for n in os.listdir(p)
                      if n.lower().endswith(BANNER_EXT) and not n.startswith("."))
    return [p] if os.path.exists(p) else []


def pick(path):
    """Один файл для ролика: из папки — случайный (мидроллы и баннеры чередуются)."""
    fs = files(path)
    return random.choice(fs) if fs else None


_AN = {}


def _frame(path, t, sw, sh):
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                        "-vf", f"scale={sw}:{sh}", "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                       capture_output=True)
    if len(r.stdout) != sw * sh * 4:
        return None
    return np.frombuffer(r.stdout, np.uint8).reshape(sh, sw, 4).astype(np.int16)


def analyze(path):
    """Что за файл: размер, цвет фона (для хромакея), где сам баннер (обрезка пустых полей),
    и не нарисован ли он уже на весь кадр 9:16 (тогда кладём как есть — положение задано в файле)."""
    try:
        st = os.stat(path)
    except OSError:
        return {"w": 900, "h": 300, "bg": None, "crop": None, "full": False}
    key = (path, st.st_mtime, st.st_size)
    if key in _AN:
        return _AN[key]
    w, h, dur, _a, _c = probe(path)
    res = {"w": w, "h": h, "bg": None, "crop": None, "full": abs(w / max(1, h) - W / H) < 0.02}
    sw = 240
    sh = max(2, int(round(sw * h / max(1, w) / 2)) * 2)
    times = [0.0] if kind_of(path) == "image" or not dur else [dur * f for f in (0.1, 0.3, 0.5, 0.7, 0.9)]
    frames = [f for f in (_frame(path, t, sw, sh) for t in times) if f is not None]
    if frames:
        f0 = frames[0]
        corners = np.concatenate([f0[:4, :4].reshape(-1, 4), f0[:4, -4:].reshape(-1, 4),
                                  f0[-4:, :4].reshape(-1, 4), f0[-4:, -4:].reshape(-1, 4)])
        transparent = corners[:, 3].max() < 20
        bg = None
        if not transparent and (corners[:, :3].max(0) - corners[:, :3].min(0)).max() < 30:
            bg = tuple(int(v) for v in np.median(corners[:, :3], 0))
        if kind_of(path) != "image" and bg:
            res["bg"] = bg
        mask = np.zeros(f0.shape[:2], bool)
        for fr in frames:
            m = fr[..., 3] > 20
            if bg:
                m &= np.abs(fr[..., :3] - np.array(bg)).sum(-1) > 90
            mask |= m
        ys, xs = np.nonzero(mask)
        if len(xs) and (bg or transparent):
            k = w / sw
            x0, x1 = max(0, int(xs.min() * k) - 8), min(w, int((xs.max() + 1) * k) + 8)
            y0, y1 = max(0, int(ys.min() * h / sh) - 8), min(h, int((ys.max() + 1) * h / sh) + 8)
            cw, ch = (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2
            if cw * ch < 0.9 * w * h and cw > 16 and ch > 16:
                res["crop"] = (x0, y0, cw, ch)
    _AN[key] = res
    return res


def kind_of(path):
    e = os.path.splitext(str(path or ""))[1].lower()
    if e in VIDEO_EXT:
        return "video"
    if e in GIF_EXT:
        return "gif"
    return "image"


def probe(path):
    """(ширина, высота, длительность, есть звук, кодек видео)."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", path], capture_output=True, text=True, errors="ignore")
    err = r.stderr
    m = re.search(r"Video:([^\n]*?), (\d{2,5})x(\d{2,5})[,\s\[]", err) or re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", err)
    if m and m.lastindex == 3:
        w, h = int(m.group(2)), int(m.group(3))
    elif m:
        w, h = int(m.group(1)), int(m.group(2))
    else:
        w, h = 900, 300
    d = re.search(r"Duration: (\d+):(\d+):(\d+\.?\d*)", err)
    dur = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)) if d else 0.0
    c = re.search(r"Video: (\w+)", err)
    return w, h, dur, "Audio:" in err, (c.group(1) if c else "")


def input_args(path, seconds):
    """Аргументы ffmpeg для зацикленного на `seconds` баннера любого вида."""
    k = kind_of(path)
    if k == "image":
        return ["-loop", "1", "-t", f"{seconds:.3f}", "-i", path]
    if k == "gif":
        return ["-ignore_loop", "0", "-t", f"{seconds:.3f}", "-i", path]
    codec = probe(path)[4]
    dec = ["-c:v", "libvpx-vp9"] if codec == "vp9" else (["-c:v", "libvpx"] if codec == "vp8" else [])
    return ["-stream_loop", "-1", "-t", f"{seconds:.3f}", *dec, "-i", path]  # vp8/vp9 — с прозрачностью


def key_filter(ad, path=None):
    """Убрать фон (хромакей) у видео-баннера: auto (сам определяет цвет фона по углам кадра) /
    green / blue / black / white / #rrggbb / none."""
    c = str(ad.get("chroma") or "auto").strip().lower()
    if c == "none":
        return "format=rgba"
    if c == "auto":
        bg = analyze(path)["bg"] if path else None
        if not bg:
            return "format=rgba"
        sim = float(ad.get("chroma_similarity", 0.22))
        return f"format=rgba,colorkey=0x{bg[0]:02X}{bg[1]:02X}{bg[2]:02X}:{sim:.2f}:0.06"
    hexc = CHROMA.get(c) or ("0x" + c.lstrip("#") if re.match(r"^#?[0-9a-f]{6}$", c) else None)
    if not hexc:
        return "format=rgba"
    sim = float(ad.get("chroma_similarity", 0.3))
    return f"format=rgba,colorkey={hexc}:{sim:.2f}:0.08"


def place(ad, path, layout_full=False):
    """Как положить файл рекламы в кадр 1080x1920: (цепочка фильтров, x, y, ширина, высота).
    Файл 9:16 на весь кадр — кладётся как есть (положение задано в самом файле),
    у остальных обрезаются пустые поля и баннер ставится по настройкам (ширина, положение)."""
    an = analyze(path)
    key = key_filter(ad, path)
    if an["full"]:
        return f"{key},scale={W}:{H}", 0, 0, W, H
    cw, ch = (an["crop"][2], an["crop"][3]) if an["crop"] else (an["w"], an["h"])
    x, y, bw, bh = geometry(ad, cw, ch, layout_full)
    crop = "crop={2}:{3}:{0}:{1},".format(*an["crop"]) if an["crop"] else ""
    return f"{crop}{key},scale={bw}:{bh}", x, y, bw, bh


def content_share(ad, path, layout_full=False):
    """Какую долю экрана занимает сам баннер (без прозрачного фона)."""
    an = analyze(path)
    _c, _x, _y, bw, bh = place(ad, path, layout_full)
    if an["full"] and an["crop"]:
        return an["crop"][2] / an["w"] * an["crop"][3] / an["h"]
    return share(bw, bh)


def geometry(ad, src_w, src_h, layout_full=False):
    """(x, y, ширина, высота) баннера в кадре 1080x1920."""
    bw = max(200, min(W, int(ad.get("width", 900))))
    bh = int(round(bw * src_h / max(1, src_w) / 2) * 2)
    pos = ad.get("position", "center")
    x = (W - bw) // 2
    if pos == "rules":  # как на примерах из регламента: чуть выше середины и левее кнопок справа
        x = int(min(max(0, 0.44 * W - bw / 2), W - bw))
        y = int(0.45 * H - bh / 2)
    elif pos == "center":
        y = int((H - bh) / 2)
    elif pos == "top":
        y = 330 if not layout_full else max(120, int(600 - bh))
    elif pos == "bottom":
        y = int(H - bh - 230)
    else:
        y = int(ad.get("y_full", 1560) if layout_full else ad.get("y", 330))
    y = max(0, min(H - bh, y))
    return x, y, bw, bh


def share(bw, bh):
    return bw * bh / (W * H)


def mode_of(ad):
    m = (ad or {}).get("mode", "banner")
    return "banner" if m == "constant" else m


def midroll_at(duration, ad):
    """Секунда (в ролике), на которой останавливаем кадр и включаем мидролл."""
    v = str(ad.get("midroll_at", "auto")).strip().lower()
    if v not in ("", "auto"):
        try:
            at = float(v)
        except ValueError:
            at = 10.0
    else:
        at = duration / 2 if duration < 20 else 10.0
    return round(max(1.0, min(at, duration - 3.0)), 2)


DROP_W = 840    # шире — справа начинаются кнопки TikTok / Shorts
DROP_MIN = 9.0  # короче — негде поставить: не в первые 3 секунды и не в конце


def drop_points(duration, peak=None, subs=None):
    """Секунды ролика, где ставить вставки: одна на каждую минуту. peak — развязка (вставка прямо перед ней)."""
    if duration < DROP_MIN:
        return []
    n = max(1, math.ceil((duration - 5) / 60))
    lo_all, hi_all = 3.5, duration - 4.0
    seg = duration / n
    res = []
    for i in range(n):
        lo, hi = max(lo_all, i * seg + (0 if i == 0 else 5)), min(hi_all, (i + 1) * seg)
        at = (i + 0.5) * seg
        if peak is not None and lo <= peak - 0.3 <= hi and peak >= i * seg + seg * 0.3:
            at = peak - 0.3
        # не посреди фразы: сдвигаемся к ближайшей паузе между строками субтитров
        gaps = [(a + b) / 2 if 0 <= b - a < 0.6 else a + 0.2 if b > a else b
                for (_, a, _t), (b, _e, _t2) in zip(subs or [], (subs or [])[1:])]
        near = [g for g in gaps if abs(g - at) <= 2.5 and lo <= g <= hi]
        if near:
            at = min(near, key=lambda g: abs(g - at))
        res.append(round(max(lo, min(at, hi)), 2))
    return res


def drop_place(ad, path):
    """Баннер «дропа»: (фильтры, x, y, режим наложения). Всегда по центру и не шире безопасной зоны.
    Чёрный фон убирается по яркости, цветной — хромакеем с подрезкой края, чтобы не было ореола."""
    an = analyze(path)
    if an["full"]:
        bw, bh, crop = W, H, ""
    else:
        cw, ch = (an["crop"][2], an["crop"][3]) if an["crop"] else (an["w"], an["h"])
        bw = max(200, min(DROP_W, int(ad.get("width", DROP_W)))) // 2 * 2
        bh = int(round(bw * ch / max(1, cw) / 2) * 2)
        if bh > 1000:  # высокий баннер не должен залезать на подпись снизу
            bw, bh = int(bw * 1000 / bh) // 2 * 2, 1000
        crop = "crop={2}:{3}:{0}:{1},".format(*an["crop"]) if an["crop"] else ""
    x, y = (W - bw) // 2, (H - bh) // 2
    c = str(ad.get("chroma") or "auto").strip().lower()
    bg = an["bg"] if c == "auto" else None
    if c == "black" or (bg and max(bg) < 24):
        # картинка на чёрном = уже умноженная на прозрачность: края и плавные появления без ореола
        return (f"{crop}scale={bw}:{bh}:flags=lanczos,format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
                "a='st(0,max(r(X,Y),max(g(X,Y),b(X,Y))));if(lt(ld(0),10),0,ld(0))'"), x, y, ":alpha=premultiplied"
    key = key_filter(ad, path)
    if "colorkey" not in key:
        return f"{crop}{key},scale={bw}:{bh}:flags=lanczos", x, y, ""
    return (f"{crop}{key},split[kc][ka];[ka]alphaextract,erosion,erosion[km];[kc][km]alphamerge,"
            f"scale={bw}:{bh}:flags=lanczos"), x, y, ""


def plan(duration, ad, peak=None, subs=None):
    """Что вставлять в ролик длиной duration. Возвращает словарь:
    banner: {"from": c какой секунды исходного ролика, "to": до какой} или None;
    midroll: {"at": секунда, "file": путь, "len": длина} или None; notes: [пояснения]."""
    if not ad:
        return {"banner": None, "midroll": None, "notes": []}
    mode = mode_of(ad)
    notes = []
    if mode == "slot":
        a0 = float(ad.get("start", 5))
        return {"banner": {"from": a0, "to": min(duration, a0 + float(ad.get("duration", 5))), "label": True},
                "midroll": None, "notes": notes}
    if mode == "drop":
        mf = ad.get("midroll")
        mfile = mf if mf and os.path.isfile(str(mf)) else pick(mf)
        pts = drop_points(duration, peak, subs) if mfile else []
        if not mfile:
            notes.append("нет видео баннера с озвучкой — реклама не ставится")
        elif not pts:
            notes.append(f"ролик короче {DROP_MIN:.0f} с — реклама не ставится")
        mlen = (probe(mfile)[2] or 5.0) if pts else 0
        return {"banner": None, "notes": notes, "drops": pts,
                "midroll": {"at": pts[0], "file": mfile, "len": round(mlen, 2)} if pts else None}
    if mode == "midroll":
        mf = ad.get("midroll")
        mfile = mf if mf and os.path.isfile(str(mf)) else pick(mf)
        if not mfile:
            notes.append("нет файла мидролла — вместо него стандартный баннер")
        elif duration < 12:
            notes.append("ролик короче 12 с — мидролл не ставится, стандартный баннер на весь ролик")
        else:
            mlen = probe(mfile)[2] or 5.0
            at = midroll_at(duration, ad)
            final = duration + mlen
            banner = None
            if final > 30 and ad.get("banner_after_30", True):
                b0 = max(at, 30 - mlen)  # 30-я секунда итогового ролика в секундах исходного
                banner = {"from": round(b0, 2), "to": duration}
            return {"banner": banner, "midroll": {"at": at, "file": mfile, "len": round(mlen, 2)}, "notes": notes}
    return {"banner": {"from": 0.0, "to": duration}, "midroll": None, "notes": notes}


def insert_midroll(src, out, at, midroll, ad, layout_full=False, ffmpeg="ffmpeg", crf=20):
    """Останавливает кадр на секунде `at`, поверх стоп-кадра проигрывает мидролл с его звуком,
    затем продолжает ролик. Звук ролика на время мидролла молчит."""
    mw, mh, mlen, m_audio, _ = probe(midroll)
    mlen = mlen or 5.0
    drop = mode_of(ad) == "drop"
    fx, over = "", ""
    if drop:
        chain, x, y, over = drop_place(ad, midroll)
        on = f"enable='gte(t,{at - 0.001:.3f})*lt(t,{at + mlen:.3f})'"
        fx = f",gblur=sigma=14:{on},drawbox=color=black@0.55:t=fill:{on}"
    else:
        chain, x, y, _bw, _bh = place(ad, midroll, layout_full)
    src_audio = probe(src)[3]
    codec = probe(midroll)[4]
    dec = ["-c:v", "libvpx-vp9"] if codec == "vp9" else (["-c:v", "libvpx"] if codec == "vp8" else [])
    inputs = ["-i", src, *dec, "-i", midroll]  # мидролл проигрывается один раз, целиком
    f = [
        "[0:v]split=2[va][vb]",
        f"[va]trim=end={at:.3f},setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={mlen:.3f}[pa]",
        f"[vb]trim=start={at:.3f},setpts=PTS-STARTPTS[pb]",
        f"[pa][pb]concat=n=2:v=1:a=0,fps=30{fx}[base]",
        f"[1:v]{chain},setpts=PTS-STARTPTS+{at:.3f}/TB[mv]",
        f"[base][mv]overlay={x}:{y}:eof_action=pass{over}:enable='between(t,{at:.3f},{at + mlen:.3f})',"
        "format=yuv420p[vout]",
    ]
    if src_audio:
        f += ["[0:a]aresample=44100,asplit=2[aa0][ab0]",
              f"[aa0]atrim=end={at:.3f},asetpts=PTS-STARTPTS[aa]",
              f"[ab0]atrim=start={at:.3f},asetpts=PTS-STARTPTS[ab]"]
    else:
        f += [f"anullsrc=r=44100:cl=stereo,atrim=duration={at:.3f}[aa]",
              "anullsrc=r=44100:cl=stereo,atrim=duration=600[ab]"]
    if m_audio:
        f.append(f"[1:a]aresample=44100,aformat=channel_layouts=stereo,apad,atrim=duration={mlen:.3f},"
                 "asetpts=PTS-STARTPTS[am]")
    else:
        f.append(f"anullsrc=r=44100:cl=stereo,atrim=duration={mlen:.3f}[am]")
    f.append("[aa]aformat=channel_layouts=stereo[aa2];[ab]aformat=channel_layouts=stereo[ab2];"
             "[aa2][am][ab2]concat=n=3:v=0:a=1[aout]")
    total = probe(src)[2] + mlen
    cmd = [ffmpeg, "-y", "-v", "error", *inputs, "-filter_complex", ";".join(f), "-map", "[vout]", "-map", "[aout]",
           "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-r", "30", out]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg (мидролл): " + r.stderr[-1500:])
    return out


def checks(ad, layout_full=False):
    """Проверки по регламенту — для панели."""
    res = []
    if not ad:
        return res
    mode = mode_of(ad)
    if mode == "drop":
        mfs = files(ad.get("midroll"))
        if not mfs:
            res.append({"ok": False, "text": "Не загружено видео баннера с озвучкой"})
        for mf in mfs:
            _w, _h, d, a, _ = probe(mf)
            bg = analyze(mf)["bg"]
            res.append({"ok": a, "text": f"{os.path.basename(mf)}: {d:.1f} с, "
                        + ("со звуком" if a else "БЕЗ звука — нужен файл с озвучкой")
                        + (", фон убирается сам" if bg and str(ad.get("chroma") or "auto") == "auto" else "")})
        if mfs:
            res.append({"ok": True, "text": "Стоп-кадр размывается, баннер — по центру, звук ролика молчит. Одна вставка на "
                                            "каждую минуту: перед развязкой или в середине, не в первые 3 с и не в конце."})
        return res
    imgs = files(ad.get("image"))
    for img in imgs:
        sh = content_share(ad, img, layout_full)
        an = analyze(img)
        _c, _x, _y, bw, _bh = place(ad, img, layout_full)
        need = ""
        if sh < MIN_SHARE and sh > 0 and not an["full"]:  # ширина, при которой баннер дотянет до 1/6 экрана
            need = f" — поставь ширину от {math.ceil(bw * math.sqrt(MIN_SHARE / sh) / 10) * 10} px"
        name = os.path.basename(img) + ": "
        extra = " (фон убирается сам)" if an["bg"] and str(ad.get("chroma") or "auto") == "auto" else ""
        res.append({"ok": sh >= MIN_SHARE, "text": f"{name}баннер занимает {sh * 100:.1f}% экрана "
                                                  f"(нужно не меньше {MIN_SHARE * 100:.1f}%){need}{extra}"})
    if not imgs and (mode != "midroll" or ad.get("banner_after_30", True)):
        res.append({"ok": False, "text": "Не загружен стандартный баннер — в роликах будет заглушка"
                    if ad.get("id", "main") == "main" else "Не загружен баннер — ставиться будет только то, что загружено"})
    if mode == "midroll":
        mfs = files(ad.get("midroll"))
        if not mfs:
            res.append({"ok": False, "text": "Не загружен мидролл (видео с озвучкой)"})
        for mf in mfs:
            w, h, d, a, _ = probe(mf)
            an = analyze(mf)
            how = "на весь кадр, как в файле" if an["full"] else "по ширине и положению из настроек"
            res.append({"ok": a, "text": f"{os.path.basename(mf)}: {d:.1f} с, "
                                         + ("со звуком" if a else "БЕЗ звука — нужен файл с озвучкой")
                                         + f", {how}" + (", фон убирается сам" if an["bg"] else "")})
        if len(mfs) > 1:
            res.append({"ok": True, "text": f"Мидроллов {len(mfs)} — в каждый ролик берётся случайный."})
        if mfs:
            res.append({"ok": True, "text": "Ставится: 12–20 с — в середине ролика, от 20 с — на 10-й секунде; "
                                            "кадр замирает, звук ролика молчит. С 30-й секунды — стандартный баннер."})
    return res
