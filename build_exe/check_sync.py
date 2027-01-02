"""Проверка сборки: в ролике с завлекающим началом звук не расходится с картинкой.
Запись «эфира» с метками (раз в секунду вспышка и писк), поздним стартом звука и пропусками."""
import os
import subprocess
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from farm import compose, fitsize  # noqa: E402


def ff(*a):
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *a], capture_output=True)
    if r.returncode:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-800:])
    return r.stdout


def shifts(f, lo):
    """Сдвиг писка относительно вспышки по секундам ролика."""
    v = np.frombuffer(ff("-i", f, "-vf", "fps=60,crop=100:100,scale=1:1:flags=area,format=gray", "-f", "rawvideo", "-"),
                      np.uint8) / 255
    a = np.frombuffer(ff("-i", f, "-af", "highpass=f=700,lowpass=f=1500,aresample=16000:async=1:first_pts=0",
                         "-ac", "1", "-f", "s16le", "-"), np.int16) / 32768
    a = np.abs(a[:len(a) // 160 * 160]).reshape(-1, 160).max(1)

    def on(x, rate, th):
        return [i / rate for i in range(1, len(x)) if x[i] > th >= x[i - 1] and i / rate > lo]
    beeps = on(a, 100, 0.3)
    return [round(min((x - t for x in beeps), key=abs), 2) for t in on(v, 60, 0.6) if beeps]


def main():
    tmp = tempfile.mkdtemp()
    p = lambda n: os.path.join(tmp, n)  # noqa: E731
    ff("-f", "lavfi", "-i", "color=c=black:s=640x360:r=60:d=60,drawbox=t=fill:c=white:enable='lt(mod(t,1),0.1)'",
       "-f", "lavfi", "-i", "aevalsrc='if(lt(mod(t,1),0.1),0.8*sin(2*PI*1000*t),0)':s=48000:d=60",
       "-c:v", "libx264", "-preset", "ultrafast", "-g", "120", "-c:a", "aac", p("full.mp4"))
    ff("-i", p("full.mp4"), "-vf", "select='not(between(t,33,33.5))'",
       "-af", "aselect='gte(t,0.35)*not(between(t,24,24.6))*not(between(t,31,32.3))'", "-fps_mode", "passthrough",
       "-c:v", "libx264", "-preset", "ultrafast", "-g", "120", "-c:a", "aac", p("live.ts"))
    bad = False
    mods = [("ролик", compose)]
    try:
        import _co_old
        mods.insert(0, ("старый код", _co_old))
    except ImportError:
        pass
    for name, m in mods:
        for src in ("full.mp4", "live.ts"):
            tl = m.precut_teaser(p(src), p("h.mp4"), [30.2, 33.7], 20.4, 25)
            m.compose(p("o.mp4"), None, p("h.mp4"), top_start=0.0, duration=tl + 25, layout="full")
            m.compose(p("n.mp4"), None, p(src), top_start=20.4, duration=25, layout="full")
            fitsize._encode(p("o.mp4"), p("e.mp4"), 900, "ffmpeg")
            for what, sh in (("с началом", shifts(p("o.mp4"), tl + 0.6)), ("без него", shifts(p("n.mp4"), 0.6)),
                             ("после сжатия", shifts(p("e.mp4"), tl + 0.6))):
                sh = [x for x in sh if abs(x) < 0.7]  # около 1 с — метка попала в пропуск записи
                worst = max(map(abs, sh)) if sh else 9
                print(name, src, what, "сдвиг до", worst, "с, меток", len(sh))
                bad |= m is compose and (worst > 0.06 or len(sh) < 17)
    # размытый ролик под залипалкой: в тёмных местах низа должен быть виден фон из верхнего видео
    ff("-f", "lavfi", "-i", "color=c=0x3050C0:s=640x360:r=30:d=2", "-c:v", "libx264", p("top.mp4"))
    ff("-f", "lavfi", "-i", "color=c=0x07060c:s=1080x960:r=30:d=2,drawbox=x=0:y=0:w=540:h=960:c=0xF0A020:t=fill",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", p("zal.mp4"))
    compose.compose(p("bd.mp4"), p("zal.mp4"), p("top.mp4"), duration=1.5, backdrop=True)
    px = np.frombuffer(ff("-ss", "1", "-i", p("bd.mp4"), "-frames:v", "1", "-vf", "crop=1080:400:0:1240",
                          "-pix_fmt", "rgb24", "-f", "rawvideo", "-"), np.uint8).reshape(400, 1080, 3)[200, [200, 900]].astype(int)
    print("фон под залипалкой: слева", px[0], "справа", px[1])
    bad |= not (px[0][0] > 200 and px[1][2] > 100 and px[1][2] > px[1][0] + 50)
    return bad


sys.exit(1 if main() else 0)
