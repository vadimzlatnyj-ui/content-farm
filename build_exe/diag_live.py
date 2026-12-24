import glob, os, subprocess, sys, threading, time
import numpy as np
sys.path.insert(0, os.getcwd()); sys.path.insert(0, os.path.join(os.getcwd(), "build_exe"))
from farm import compose, netfix, recorder, store
import _co_old
netfix.apply()
cfg = store.config(); cfg["record"]["chunk_minutes"] = 1
got = None
for ch in ("q1ngvl", "t2x2", "stintik", "lagoda1337", "abradiya", "buster", "evelone2004", "zubarefff", "dmitry_lixxx", "recrent"):
    try:
        th = threading.Thread(target=recorder.record_once, args=(ch, cfg), daemon=True); th.start(); th.join(14)
        if th.is_alive() and ch in recorder._procs: got = ch; break
    except Exception as e: print(ch, e)
print("live:", got)
if not got: sys.exit(0)
time.sleep(135)
src, ff_ = recorder._procs.pop(got); src.close(); time.sleep(6)
files = sorted(glob.glob(os.path.join(store.RECORDS, got, "*.ts")))
def out(*a): return subprocess.run(["ffmpeg", "-v", "error", *a], capture_output=True).stdout
def vid(f, vf=""): return np.frombuffer(out("-i", f, "-vf", f"{vf}fps=30:start_time=0,scale=64:36,format=gray", "-f", "rawvideo", "-"), np.uint8).reshape(-1, 64*36).astype(np.float32)
def aud(f): return np.frombuffer(out("-i", f, "-af", "aresample=8000:async=1:first_pts=0", "-ac", "1", "-f", "s16le", "-"), np.int16).astype(np.float32)
for f in files[:2]:
    print("==", os.path.basename(f), os.path.getsize(f))
    print(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time,duration,r_frame_rate,avg_frame_rate,has_b_frames,sample_rate", "-of", "compact", f], capture_output=True, text=True).stdout)
    V, A = vid(f), aud(f); print("ref", len(V)/30, len(A)/8000)
    D = min(len(V)/30, len(A)/8000)
    if D < 45: continue
    for name, m in (("old", _co_old), ("new", compose)):
        tl = m.precut_teaser(f, "h.mp4", [36.0, 38.37], 9.0, 25.0)
        m.compose("o.mp4", None, "h.mp4", top_start=0.0, duration=tl+25, layout="full")
        m.compose("n.mp4", None, f, top_start=9.0, duration=25, layout="full")
        for what, g, vf, base in (("hook", "h.mp4", "", tl), ("final", "o.mp4", "crop=1080:608:0:656,", tl), ("nohook", "n.mp4", "crop=1080:608:0:656,", 0)):
            v, a = vid(g, vf), aud(g); r = []
            for T in (1.0, 5, 9, 13, 17, 21, 24):
                e = 9.0 + T; t = base + T
                x = v[min(len(v)-1, int(round(t*30)))]
                lo, hi = int((e-2.5)*30), int((e+2.5)*30)
                vs = (lo + int(((V[lo:hi]-x)**2).mean(1).argmin()))/30 - e
                s = a[int(t*8000):int(t*8000)+8000]; w = A[int((e-2.5)*8000):int((e+2.5)*8000)+8000]
                s = s - s.mean(); n = len(w)-len(s)
                c = np.fft.irfft(np.fft.rfft(w, 2**17)*np.conj(np.fft.rfft(s, 2**17)), 2**17)[:n]
                en = np.sqrt(np.convolve(w**2, np.ones(len(s)), "valid")[:n]+1)
                as_ = int((c/en).argmax())/8000 - 2.5
                r.append(f"{vs:+.2f}/{as_:+.2f}")
            print(name, what, "картинка/звук:", *r)
