"""Сборка шортса 1080x1920: сверху момент со стрима, снизу залипалка,
подпись, субтитры и слот рекламы (например, баннер Playerok) с отсчётом."""
import math
import os
import subprocess
import tempfile

import cairo

W, H, HALF = 1080, 1920, 960


# ---------- картинки с текстом (свободные шрифты из папки fonts, см. fonts.py) ----------
from . import fonts as _fonts  # noqa: E402


def text_png(path, text, size=64, family="Montserrat", max_w=960, color=(1, 1, 1), stroke=10, upper=False):
    """Прозрачная PNG 1080 px шириной с текстом по центру и чёрной обводкой."""
    text = text.upper() if upper else text
    lines = _fonts.wrap(family, size, text, max_w)
    lh = size * 1.18
    h = int(lh * len(lines) + stroke * 2 + size * 0.4)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, h)
    ctx = cairo.Context(surf)
    for i, ln in enumerate(lines):
        _fonts.draw(ctx, ln, W / 2, stroke + size + i * lh, size, color, stroke=stroke / 2, name=family)
    surf.write_to_png(path)
    return h


def placeholder_png(path, family="Montserrat"):
    """Заглушка верхней половины: «Твоё видео здесь»."""
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, W, HALF)
    ctx = cairo.Context(surf)
    g = cairo.LinearGradient(0, 0, W, HALF)
    g.add_color_stop_rgb(0, 0.16, 0.13, 0.25)
    g.add_color_stop_rgb(1, 0.07, 0.10, 0.16)
    ctx.set_source(g)
    ctx.paint()
    ctx.set_source_rgba(1, 1, 1, 0.35)
    ctx.set_line_width(6)
    ctx.set_dash([28, 18])
    ctx.rectangle(60, 60, W - 120, HALF - 120)
    ctx.stroke()
    ctx.set_dash([])
    # значок «плей»
    cx, cy = W / 2, HALF / 2 - 70
    ctx.set_source_rgba(1, 1, 1, 0.9)
    ctx.arc(cx, cy, 70, 0, math.tau)
    ctx.set_line_width(8)
    ctx.stroke()
    ctx.move_to(cx - 22, cy - 36)
    ctx.line_to(cx + 40, cy)
    ctx.line_to(cx - 22, cy + 36)
    ctx.close_path()
    ctx.fill()
    for txt, size, dy, alpha in (("ТВОЁ ВИДЕО ЗДЕСЬ", 76, 110, 1), ("момент со стрима, 9:16 сверху", 38, 175, 0.7)):
        _fonts.draw(ctx, txt, W / 2, HALF / 2 + dy, size, alpha=alpha, name=family, bold=size > 50)
    surf.write_to_png(path)


def ad_placeholder_png(path, text="Реклама Playerok", family="Montserrat", w=900, h=300):
    """Заглушка баннера, пока нет настоящего баннера из кампании."""
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    ctx = cairo.Context(surf)
    r = 36
    ctx.new_path()
    ctx.arc(w - r, r, r, -math.pi / 2, 0)
    ctx.arc(w - r, h - r, r, 0, math.pi / 2)
    ctx.arc(r, h - r, r, math.pi / 2, math.pi)
    ctx.arc(r, r, r, math.pi, 1.5 * math.pi)
    ctx.close_path()
    ctx.set_source_rgb(0.98, 0.98, 1)
    ctx.fill_preserve()
    ctx.set_source_rgb(0.37, 0.95, 0.78)
    ctx.set_line_width(10)
    ctx.stroke()
    for txt, size, y, col in ((text, 64, h / 2 + 4, (0.08, 0.07, 0.12)),
                              ("сюда встанет баннер из кампании", 32, h / 2 + 62, (0.4, 0.38, 0.5))):
        _fonts.draw(ctx, txt, w / 2, y, size, col, name=family, bold=size > 40)
    surf.write_to_png(path)


def pill_png(path, text, family="Montserrat", size=40):
    tw = _fonts.width(family, size, text)
    w, h = int(tw + 64), int(size * 1.8)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    ctx = cairo.Context(surf)
    ctx.new_path()
    ctx.arc(h / 2, h / 2, h / 2, math.pi / 2, 1.5 * math.pi)
    ctx.arc(w - h / 2, h / 2, h / 2, -math.pi / 2, math.pi / 2)
    ctx.close_path()
    ctx.set_source_rgb(1, 0.33, 0.42)
    ctx.fill()
    _fonts.draw(ctx, text, 32, h / 2 + size * 0.36, size, align="left", name=family)
    surf.write_to_png(path)
    return w, h


# ---------- субтитры ----------
def write_ass(path, segments, family="Montserrat", y=860, avoid=None):
    """avoid: (t0, t1, y2) — в это время (показ рекламы) субтитры ставятся на высоту y2."""
    """segments: [(start, end, text)] в секундах относительно начала клипа."""
    def ts(t):
        t = max(0, t)
        return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"

    head = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Sub,{_fonts.ASS_NAME[_fonts.family(family)]},72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,5,60,60,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(head)
        for s, e, txt in segments:
            txt = txt.strip().replace("\n", " ").replace("{", "(").replace("}", ")")
            if txt:
                # \pos — по центру, чуть выше стыка половин
                yy = avoid[2] if avoid and s < avoid[1] and e > avoid[0] else y
                f.write(f"Dialogue: 0,{ts(s)},{ts(e)},Sub,,0,0,0,,{{\\pos(540,{yy})}}{txt.upper()}\n")


def _ff_path(p):
    """Путь для фильтра subtitles= (Windows: C\\:/...)."""
    p = os.path.abspath(p).replace("\\", "/")
    return p.replace(":", "\\:")


def image_size(path):
    """(ширина, высота) картинки через ffmpeg (PNG, JPG, WEBP…)."""
    import re
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", path], capture_output=True, text=True, errors="ignore")
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", r.stderr)
    return (int(m.group(1)), int(m.group(2))) if m else (900, 300)


def has_audio(path):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", path], capture_output=True, text=True, errors="ignore")
    return "Audio:" in r.stderr


def ad_y(ad, bh, layout_full):
    """Высота верхнего края баннера: по центру кадра (на стыке видео и залипалки), сверху, снизу или своя."""
    pos = ad.get("position", "center")
    if pos == "center":
        return int((H - bh) / 2)
    if pos == "top":
        return 330 if not layout_full else max(120, int(600 - bh))
    if pos == "bottom":
        return int(H - bh - 230)
    return int(ad.get("y_full", 1560) if layout_full else ad.get("y", 330))


# ---------- главная сборка ----------
# ---------- залипалка-хромакей ----------
FILL_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
FILL_VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi", ".gif")


def fill_input_args(path, duration):
    if path == "gradient":  # своих фото нет — переливающийся градиент
        return ["-f", "lavfi", "-t", f"{duration:.3f}", "-i",
                "gradients=s=1080x960:r=30:speed=0.015:c0=0xff4d8d:c1=0x4dc3ff:c2=0xffd24d:nb_colors=3"]
    if path.lower().endswith(FILL_IMAGE_EXT):
        return ["-loop", "1", "-t", f"{duration:.3f}", "-i", path]
    if path.lower().endswith(".gif"):
        return ["-ignore_loop", "0", "-t", f"{duration:.3f}", "-i", path]
    return ["-stream_loop", "-1", "-t", f"{duration:.3f}", "-i", path]


def fill_filter(idx, w, h, src, out):
    """[src] — залипалка с зелёными стенками на тёмном фоне; фото/видео [idx] проступает там, где зелёный.

    Яркость зелёного = маска: a = g - max(r, b). Итог = залипалка без зелёного + фото * a.
    Так и тонкие сглаженные линии (тёмно-зелёные) получают фото, без зелёной каймы.
    """
    p = src
    return (f"[{idx}:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps=30,"
            f"format=gbrp[{p}f];"
            f"[{p}]fps=30,format=gbrp,extractplanes=g+b+r[{p}g][{p}b][{p}r];"
            f"[{p}g]split[{p}g1][{p}g2];[{p}b]split[{p}b1][{p}b2];[{p}r]split[{p}r1][{p}r2];"
            f"[{p}r1][{p}b1]blend=all_mode=lighten,split[{p}m1][{p}m2];"
            f"[{p}m1][{p}g1]blend=all_mode=subtract,lut=c0='min(max(val-16\\,0)*1.07\\,255)',split=3[{p}a1][{p}a2][{p}a3];"
            f"[{p}g2][{p}m2]blend=all_mode=darken[{p}gd];"
            f"[{p}gd][{p}b2][{p}r2]mergeplanes=0x00102000:gbrp[{p}z];"
            f"[{p}a1][{p}a2][{p}a3]mergeplanes=0x00102000:gbrp[{p}a];"
            f"[{p}f][{p}a]blend=all_mode=multiply[{p}fa];"
            f"[{p}z][{p}fa]blend=all_mode=addition,format=yuv420p[{out}]")


def backdrop_filter(idx, w, h, src, out):
    """Размытое видео самого ролика [idx] под залипалкой [src]: там, где у залипалки тёмный фон."""
    return (f"[{idx}:v]fps=30,scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},scale={w // 10}:{h // 10},"
            f"gblur=sigma=5,scale={w}:{h}:flags=bicubic,setsar=1,format=gbrp,lutrgb=r=val*0.72:g=val*0.72:b=val*0.72[bd];"
            f"[{src}]format=gbrp,split[bz][bq];[bq]extractplanes=g+b+r[bg][bb][br];"
            f"[bg][bb]blend=all_mode=lighten[bm];[bm][br]blend=all_mode=lighten,"
            f"lut=c0='min(max(val-22\\,0)*4\\,255)',split=3[b1][b2][b3];[b1][b2][b3]mergeplanes=0x001020:gbrp[bk];"
            f"[bd][bz][bk]maskedmerge,format=yuv420p[{out}]")


def compose(out_path, bottom_video, top_video=None, top_start=0.0, duration=30.0, title="",
            subtitles=None, ad=None, bottom_start=0.0, pings_wav=None, ping_volume=0.25,
            family="Montserrat", ffmpeg="ffmpeg", crf=20, layout="split", bottom_loop=False, bottom_fill=None, backdrop=False,
            bleeps=None, top_fit="crop"):
    """Собирает шортс.

    layout: "split" — сверху видео, снизу залипалка (bottom_video);
            "full"  — видео целиком по центру на размытом фоне из него же (bottom_video не нужен);
            "crop"  — видео обрезано по центру до 9:16 на весь экран (без залипалки).
    bottom_loop: зациклить нижнее видео (своя залипалка короче ролика).

    top_video: файл со стримом (или None — заглушка «Твоё видео здесь»).
    subtitles: [(start, end, text)] относительно начала клипа.
    ad: {"image": путь или None, "start": сек, "duration": сек, "label": "Реклама · {s} сек",
         "mode": "slot"|"constant", "y": 330}
    """
    tmp = tempfile.mkdtemp(prefix="short_")
    inputs, filters = [], []

    def add_input(args):
        inputs.extend(args)
        return len([a for a in inputs if a == "-i"]) - 1

    full = layout in ("full", "crop") and top_video
    crop = layout == "crop" and top_video
    # 0: верх
    if crop:
        i_top = add_input(["-ss", f"{top_start:.3f}", "-t", f"{duration:.3f}", "-i", top_video])
        filters.append(f"[{i_top}:v]scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
                       f"crop={W}:{H},setsar=1,fps=30,format=yuv420p[v0]")
    elif full:
        i_top = add_input(["-ss", f"{top_start:.3f}", "-t", f"{duration:.3f}", "-i", top_video])
        filters.append(f"[{i_top}:v]setsar=1,split=2[bga][fga]")
        filters.append(f"[bga]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},"
                       f"boxblur=10:2,eq=brightness=-0.12:saturation=1.2,scale={W}:{H}[bg]")
        filters.append(f"[fga]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1[fg]")
        filters.append("[bg][fg]overlay=(W-w)/2:(H-h)/2,fps=30,format=yuv420p[v0]")
    elif top_video:
        i_top = add_input(["-ss", f"{top_start:.3f}", "-t", f"{duration:.3f}", "-i", top_video])
        if top_fit == "whole":  # кадр целиком, ничего не обрезаем (лицо стримера в углу не пропадёт)
            filters.append(f"[{i_top}:v]setsar=1,split=2[tba][tfa]")
            filters.append(f"[tba]scale={W // 4}:{HALF // 4}:force_original_aspect_ratio=increase,"
                           f"crop={W // 4}:{HALF // 4},boxblur=8:2,eq=brightness=-0.12:saturation=1.2,"
                           f"scale={W}:{HALF}[tbg]")
            filters.append(f"[tfa]scale={W}:{HALF}:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1[tfg]")
            filters.append("[tbg][tfg]overlay=(W-w)/2:(H-h)/2,fps=30[top]")
        else:
            filters.append(f"[{i_top}:v]scale={W}:{HALF}:force_original_aspect_ratio=increase:flags=lanczos,"
                           f"crop={W}:{HALF},setsar=1,fps=30[top]")
    else:
        ph = os.path.join(tmp, "top.png")
        placeholder_png(ph, family)
        i_top = add_input(["-loop", "1", "-t", f"{duration:.3f}", "-i", ph])
        filters.append(f"[{i_top}:v]fps=30,format=yuv420p[top]")
    # 1: низ (только для split)
    if not full:
        loop = ["-stream_loop", "-1"] if bottom_loop else []
        i_bot = add_input([*loop, "-ss", f"{bottom_start:.3f}", "-t", f"{duration:.3f}", "-i", bottom_video])
        filters.append(f"[{i_bot}:v]scale={W}:{HALF}:force_original_aspect_ratio=increase,crop={W}:{HALF},"
                       f"setsar=1,fps=30[{'bot0' if bottom_fill or backdrop else 'bot'}]")
        if bottom_fill:  # залипалка-хромакей: в зелёных стенках — фото или видео
            filters.append(fill_filter(add_input(fill_input_args(bottom_fill, duration)), W, HALF, "bot0", "bot"))
        elif backdrop:
            filters.append(backdrop_filter(add_input(["-ss", f"{top_start:.3f}", "-t", f"{duration:.3f}", "-i", top_video]),
                                           W, HALF, "bot0", "bot"))
        filters.append("[top][bot]vstack=inputs=2[v0]")
    else:
        pings_wav = None
    cur = "v0"

    def overlay(png, x, y, enable=None):
        nonlocal cur
        idx = add_input(["-loop", "1", "-t", f"{duration:.3f}", "-i", png])
        en = f":enable='{enable}'" if enable else ""
        nxt = f"v{idx}"
        filters.append(f"[{cur}][{idx}:v]overlay={x}:{y}:format=auto{en}[{nxt}]")
        cur = nxt

    if title:
        tp = os.path.join(tmp, "title.png")
        th = text_png(tp, title, size=64, family=family)
        # full: над кадром 16:9 (он занимает примерно 656–1264 px по высоте)
        overlay(tp, 0, 150 if crop else (max(60, 600 - th) if full else 70))

    if ad:
        from . import ads
        mode = ads.mode_of(ad)
        # окно показа: из плана (ads.plan) или по старым настройкам
        if "_from" in ad:
            a0, a1 = float(ad["_from"]), float(ad.get("_to", duration))
        elif mode == "slot":
            a0 = float(ad.get("start", 5))
            a1 = a0 + float(ad.get("duration", 5))
        else:
            a0, a1 = 0.0, duration
        a1 = min(duration, a1)
        img = ad.get("image")
        if img and os.path.isdir(img):
            img = ads.pick(img)
        if not img or not os.path.isfile(img):
            img = os.path.join(tmp, "ad.png")
            ad_placeholder_png(img, ad.get("placeholder", "Реклама Playerok"), family)
        chain, x, y, bw, bh = ads.place(ad, img, full)
        idx = add_input(ads.input_args(img, max(0.1, a1 - a0)))
        filters.append(f"[{idx}:v]{chain},setpts=PTS-STARTPTS+{a0:.3f}/TB[adimg]")
        nxt = f"v{idx}"
        filters.append(f"[{cur}][adimg]overlay={x}:{y}:eof_action=pass:"
                       f"enable='between(t,{a0:.2f},{a1:.2f})'[{nxt}]")
        cur = nxt
        label = ad.get("label", "Реклама · {s} сек") if mode == "slot" else ad.get("banner_label", "")
        ly = y - 90 if y >= 100 else y + bh + 18  # надпись над баннером (или под ним, если сверху нет места)
        if label and "{s}" in label and mode == "slot":
            secs = int(math.ceil(a1 - a0))
            for k in range(secs):
                lp = os.path.join(tmp, f"lab{k}.png")
                pw, _ = pill_png(lp, label.format(s=secs - k), family)
                t0, t1 = a0 + k, min(a1, a0 + k + 1)
                overlay(lp, (W - pw) // 2, ly, f"between(t,{t0:.2f},{t1 - 0.001:.3f})")
        elif label:
            lp = os.path.join(tmp, "lab.png")
            pw, _ = pill_png(lp, label.replace("{s}", "").replace("·  сек", "").strip(" ·"), family)
            overlay(lp, x + (bw - pw) // 2, ly, f"between(t,{a0:.2f},{a1:.2f})")
        top_edge = min(y, ly) if label else y
        bot_edge = max(y + bh, ly + 72) if label else y + bh
        ad_box = (a0, a1, top_edge, bot_edge)
    else:
        ad_box = None

    if subtitles:
        ass = os.path.join(tmp, "subs.ass")
        sy = 1300 if crop else (1370 if full else 860)
        avoid = None
        if ad_box and ad_box[2] - 70 < sy < ad_box[3] + 70:
            # субтитры попадают на рекламу — на время показа уводим их выше или ниже баннера
            alt = ad_box[2] - 80 if ad_box[2] - 80 > 250 else ad_box[3] + 80
            avoid = (ad_box[0], ad_box[1], int(alt))
        write_ass(ass, subtitles, family, y=sy, avoid=avoid)
        filters.append(f"[{cur}]subtitles='{_ff_path(ass)}':fontsdir='{_ff_path(_fonts.fonts_dir())}'[vs]")
        cur = "vs"

    # звук: звук стрима + тихие отскоки
    audio_parts = []
    if top_video and has_audio(top_video):  # у видео может не быть звука
        if bleeps:  # мат: звук глушится, поверх — писк
            cond = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in bleeps)
            audio_parts.append(f"[{i_top}:a]aresample=44100:async=1:first_pts=0,volume='if({cond},0,1)':eval=frame[a_top]")
            i_b = add_input(["-f", "lavfi", "-t", f"{duration:.3f}", "-i", "sine=frequency=1000:sample_rate=44100"])
            audio_parts.append(f"[{i_b}:a]aformat=channel_layouts=stereo,volume='if({cond},0.35,0)':eval=frame[a_bl]")
        else:
            audio_parts.append(f"[{i_top}:a]aresample=44100:async=1:first_pts=0,volume=1.0[a_top]")
    if pings_wav:
        i_p = add_input(["-ss", f"{bottom_start:.3f}", "-t", f"{duration:.3f}", "-i", pings_wav])
        audio_parts.append(f"[{i_p}:a]aresample=44100,volume={ping_volume}[a_p]")
    amap = []
    if audio_parts:
        filters.extend(audio_parts)
        labels ="".join(f"[{p.rsplit('[', 1)[1]}" for p in audio_parts)
        if len(audio_parts) > 1:
            filters.append(f"{labels}amix=inputs={len(audio_parts)}:duration=first:normalize=0[aout]")
        else:
            filters.append(f"{labels}anull[aout]")
        amap = ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]

    cmd = [ffmpeg, "-y", "-v", "error", *inputs, "-filter_complex", ";".join(filters),
           "-map", f"[{cur}]", *amap, "-t", f"{duration:.3f}", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", str(crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-r", "30", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 and _mem_err(r.stderr):  # не хватило памяти — ещё раз, экономно
        import time
        time.sleep(10)
        i = cmd.index("-c:v")
        cmd2 = cmd[:i] + ["-threads", "2", "-filter_threads", "1", "-x264-params", "rc-lookahead=10:threads=2"] + cmd[i:]
        r = subprocess.run(cmd2, capture_output=True, text=True)
    if r.returncode != 0:
        if _mem_err(r.stderr):
            from .store import LowMemory
            raise LowMemory("ffmpeg: " + r.stderr[-300:])
        raise RuntimeError("ffmpeg: " + r.stderr[-2000:])
    return out_path


TRANS = 0.4  # переход от хука к моменту, секунд


def precut_teaser(src, out, teaser, start, duration, ffmpeg="ffmpeg", trans="hblur"):
    """Склеивает «хук» (кусок teaser=[t0, t1]) + плавный переход + момент с начала в один временный файл.
    На переходе последний кадр хука замирает и смазывается, как при резком повороте камеры, поверх — «вжух»; речь момента при этом не теряется.
    У каждого куска картинка и звук выравниваются до одной и той же длины: в записях эфиров бывают пропуски
    и разное начало дорожек, и без этого голос после склейки расходился с картинкой.
    Возвращает длину хука в секундах."""
    t0, t1 = teaser
    tl = round(max(0.5, t1 - t0) * 30) / 30  # ровно по кадрам
    dur = max(1.0, round(duration * 30) / 30)

    def vid(i, d, tail):
        return (f"[{i}:v]scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,fps=30:start_time=0,"
                f"tpad=stop_mode=clone:stop_duration=30,trim=duration={d + tail:.4f},setpts=PTS-STARTPTS,"
                f"format=yuv420p,settb=AVTB[v{i}]")

    def snd(i, d, fades):
        return (f"[{i}:a]aresample=44100:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad,atrim=duration={d:.4f},asetpts=PTS-STARTPTS,{fades}[a{i}]")

    f = [vid(0, tl, TRANS), vid(1, dur, 0),
         f"[v0][v1]xfade=transition={trans}:duration={TRANS}:offset={tl:.4f},format=yuv420p[v]"]
    if has_audio(src):
        ms = int(max(0.0, tl - 0.12) * 1000)
        f += [snd(0, tl, f"afade=t=out:st={max(0.0, tl - 0.12):.3f}:d=0.12"),
              snd(1, dur, "afade=t=in:st=0:d=0.06"),
              "[a0][a1]concat=n=2:v=0:a=1[sp]",
              "anoisesrc=color=pink:duration=0.6:amplitude=0.9:sample_rate=44100,highpass=f=500,lowpass=f=6000,"
              "afade=t=in:d=0.22:curve=qua,afade=t=out:st=0.22:d=0.38:curve=qua,volume=0.5,"
              f"aformat=sample_fmts=fltp:channel_layouts=stereo,adelay={ms}|{ms}[wh]",
              "[sp][wh]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.97[a]"]
        amap = ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    else:
        amap = []
    cmd = [ffmpeg, "-y", "-v", "error", "-ss", f"{t0:.3f}", "-t", f"{tl:.3f}", "-i", src,
           "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", src, "-filter_complex", ";".join(f),
           "-map", "[v]", *amap, "-t", f"{tl + dur:.4f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", out]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        if _mem_err(r.stderr):
            from .store import LowMemory
            raise LowMemory("ffmpeg: " + r.stderr[-300:])
        raise RuntimeError("ffmpeg (хук): " + r.stderr[-1000:])
    return tl


def _mem_err(text):
    from .store import MEM_WORDS
    t = (text or "").lower()
    return any(w in t for w in MEM_WORDS)
