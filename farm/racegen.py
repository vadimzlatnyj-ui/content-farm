"""Генератор видео «Гонка уровней»: две колонки пробивают одинаковые уровни.

Слева/справа — разные стратегии: огромная, но постоянная сила (куча шаров)
против одного шара, чья сила растёт (×уровень, ×2 за удар, ×10 за уровень).
Числа подобраны так, что гонка решается в последние секунды.
Видео 1080×1920 со звуком, сразу попадает в список роликов с описанием.
"""
import math
import os
import random
import subprocess
import threading
import time
import uuid
import wave

import cairo
import numpy as np

from . import fonts, store

W, H, FPS = 1080, 1920, 30

SCENARIOS = {
    "fact": ("1 ШАР", "СИЛА × УРОВЕНЬ (n!)"),
    "double": ("1 ШАР", "СИЛА ×2 ЗА УДАР"),
    "x10": ("1 ШАР", "СИЛА ×10 ЗА УРОВЕНЬ"),
}
SCENARIO_NAMES = {"fact": "сила × номер уровня", "double": "сила ×2 за удар", "x10": "сила ×10 за уровень"}

THEMES = {  # (постоянная сила, растущая сила)
    "ice_fire": ((0.62, 0.86, 1.0), (1.0, 0.55, 0.12)),
    "neon": ((0.35, 1.0, 0.55), (1.0, 0.25, 0.85)),
    "classic": ((0.92, 0.92, 0.95), (1.0, 0.2, 0.22)),
    "gold": ((1.0, 0.82, 0.3), (0.45, 0.5, 1.0)),
}
THEME_NAMES = {"ice_fire": "лёд и огонь", "neon": "неон", "classic": "белый и красный", "gold": "золото и синий"}

_BIG = [(1e33, "дециллион", "дцлн"), (1e30, "нониллион", "нонлн"), (1e27, "октиллион", "октлн"),
        (1e24, "септиллион", "септлн"), (1e21, "секстиллион", "секстлн"), (1e18, "квинтиллион", "квинтлн"),
        (1e15, "квадриллион", "квдрлн"), (1e12, "триллион", "трлн"), (1e9, "миллиард", "млрд"),
        (1e6, "миллион", "млн")]


def fmt(v):
    """Число коротко: 161 000, 1,45 млн, 3,4 трлн."""
    v = max(0.0, float(v))
    for base, _, short in _BIG:
        if v >= base:
            x = v / base
            s = f"{x:.3g}" if x < 1000 else f"{x:.0f}"
            return s.replace(".", ",") + " " + short
    return f"{int(round(v)):,}".replace(",", " ")


def _plural(n, one, few, many):
    n = abs(int(n)) % 100
    if 11 <= n <= 19:
        return many
    n %= 10
    return one if n == 1 else few if 2 <= n <= 4 else many


def words(v, gen=False):
    """Крупное круглое число словами: «1 КВАДРИЛЛИОН», «500 МИЛЛИАРДОВ» (gen — «против 1 триллиона»)."""
    for base, name, _ in _BIG:
        if v >= base:
            x = round(v / base)
            nm = name + (_plural(x, "а", "ов", "ов") if gen else _plural(x, "", "а", "ов"))
            return f"{x} {nm}".upper()
    return f"{int(v):,}".replace(",", " ")


def pretty(v):
    """Ближайшее «красивое» число 1/2/5 × 10^k."""
    if v <= 1:
        return 1
    e = math.floor(math.log10(v))
    m = v / 10 ** e
    m = 1 if m < 1.6 else 2 if m < 3.5 else 5 if m < 7.5 else 10
    return m * 10 ** e


class Race:
    def __init__(self, seconds=45, levels=22, scenario="fact", winner="growth", theme="ice_fire",
                 title="", seed=None, growth_left=False):
        self.rng = random.Random(seed)
        self.S = float(seconds)
        self.L = int(levels)
        self.scenario = scenario
        self.col_c, self.col_g = THEMES.get(theme, THEMES["ice_fire"])
        self.title = title or f"КТО ПЕРВЫМ ПРОБЬЁТ {self.L} {_plural(self.L, 'УРОВЕНЬ', 'УРОВНЯ', 'УРОВНЕЙ')}?"
        self.g_left = growth_left
        self.title_size = 56
        while self.title_size > 30 and fonts.width(fonts.DEFAULT, self.title_size, self.title) > W - 70:
            self.title_size -= 2
        self._plan(winner)
        self._layout()
        self.events = []      # звуки: (t, вид, высота)
        self.parts = []       # частицы
        self.floats = []      # всплывающие «+X»
        self.shards = []      # обломки уровней
        self.shake = 0.0

    # ---------- расчёт гонки ----------
    def _plan(self, winner):
        rng, L = self.rng, self.L
        hits = []     # урон каждого удара растущего шара: (уровень, урон)
        hp = []
        d = 1.0
        for n in range(1, L + 1):
            h = rng.choice((2, 3, 3, 4)) if n < L else rng.choice((4, 5))
            tot = 0.0
            for _ in range(h):
                if self.scenario == "fact":
                    d = float(math.factorial(n + 1))
                elif self.scenario == "x10":
                    d = 10.0 ** n
                else:
                    d = d * 2 if hits else 2.0
                hits.append((n - 1, d))
                tot += d
            hp.append(tot)
        self.hp = hp
        self.hits = hits
        ok = (winner == "growth") if winner in ("growth", "const") else self.rng.random() < 0.6
        self.growth_wins = ok
        # время в «гонке»: от 0 до R секунд видео
        self.t0 = 1.2
        self.R = self.S - self.t0 - 3.6
        n = len(hits)
        span = self.R if ok else self.R * self.rng.uniform(1.02, 1.05)
        self.hit_t = [self.t0 + span * (i + 1) / n for i in range(n)]
        self.g_end = self.hit_t[-1]
        c_end = self.t0 + (self.R * self.rng.uniform(1.015, 1.035) if ok else self.R * 0.985)
        if not ok:
            c_end = min(c_end, self.g_end - 0.35)
        self.c_end = c_end
        total = sum(hp)
        self.c_rate = total / (c_end - self.t0)
        # уровень, на котором стоит «постоянная» сторона к концу — пусть начнёт быстро
        self.c_cum = np.cumsum(hp)
        self.c_count = pretty(self.c_rate * (self.R / n) / 3)
        self.end_t = max(self.g_end, self.c_end)
        self.win_t = min(self.g_end, self.c_end)

    def c_done(self, t):
        """Сколько урона нанесла постоянная сторона к моменту t."""
        return max(0.0, min(self.c_rate * (t - self.t0), float(self.c_cum[-1])))

    def g_done(self, t):
        s = 0.0
        for ht, (_, d) in zip(self.hit_t, self.hits):
            if ht > t:
                break
            s += d
        return s

    @staticmethod
    def _state(done, hp):
        """(сломано уровней, остаток HP текущего уровня)."""
        k, acc = 0, 0.0
        for h in hp:
            if done >= acc + h - 1e-9 * h:
                acc += h
                k += 1
            else:
                return k, h - (done - acc)
        return k, 0.0

    # ---------- раскладка ----------
    def _layout(self):
        cw, gap, top, bot = 450, 50, 560, 1770
        x0 = (W - 2 * cw - gap) / 2
        boxes = [(x0, top, cw, bot - top), (x0 + cw + gap, top, cw, bot - top)]
        self.box_g, self.box_c = (boxes[0], boxes[1]) if self.g_left else (boxes[1], boxes[0])
        self.lv_y0 = top + 210
        self.lv_dy = (bot - 40 - self.lv_y0) / max(1, self.L - 1)
        rng = self.rng
        self.pile = []
        for _ in range(420):
            u = rng.random()
            self.pile.append((rng.uniform(8, cw - 8), (u ** 1.6) * 105 + rng.uniform(0, 6), rng.uniform(5, 8.5),
                              rng.uniform(0, 6.28), rng.uniform(0.7, 1.0)))
        self.pile_y = None
        self.c_prev = 0
        self.g_prev = 0

    def lv_y(self, i):
        return self.lv_y0 + i * self.lv_dy

    # ---------- кадр ----------
    def frame(self, ctx, t, dt):
        self._events(t, dt)
        ctx.save()
        ctx.set_source_rgb(0.035, 0.03, 0.04)
        ctx.paint()
        if self.shake > 0:
            a = self.shake * 9
            ctx.translate(self.rng.uniform(-a, a), self.rng.uniform(-a, a))
            self.shake = max(0.0, self.shake - dt * 3)
        fin = t >= self.win_t
        fonts.draw(ctx, self.title, W / 2, 200, self.title_size, rgb=(1, 1, 1), stroke=6, stroke_rgb=(0, 0, 0))
        g_k, g_rem = self._state(self.g_done(t), self.hp)
        c_k, c_rem = self._state(self.c_done(t), self.hp)
        lead_g = g_k > c_k or (g_k == c_k and g_rem / self.hp[min(g_k, self.L - 1)] <
                               c_rem / self.hp[min(c_k, self.L - 1)])
        cur_d = self.hits[0][1]
        for ht, (_, d) in zip(self.hit_t, self.hits):
            if ht > t + 0.6:
                break
            cur_d = d
        g_win = fin and self.growth_wins
        c_win = fin and not self.growth_wins
        self._header(ctx, self.box_c, self.col_c, f"{words(self.c_count)} ШАРОВ", fmt(self.c_count),
                     "СИЛА НЕ МЕНЯЕТСЯ", c_k, (not lead_g) and not fin, c_win, fin and not c_win)
        top_g, lab_g = SCENARIOS.get(self.scenario, SCENARIOS["fact"])
        self._header(ctx, self.box_g, self.col_g, top_g, fmt(cur_d), lab_g, g_k, lead_g and not fin, g_win,
                     fin and not g_win)
        self._column(ctx, self.box_c, self.col_c, c_k, c_rem, fin and not c_win)
        self._column(ctx, self.box_g, self.col_g, g_k, g_rem, fin and not g_win)
        self._pile(ctx, t, dt, c_k)
        self._ball(ctx, t, g_k)
        self._fx(ctx, dt)
        if fin:
            self._win(ctx, t, self.box_g if g_win else self.box_c, self.col_g if g_win else self.col_c)
        ctx.restore()

    def _header(self, ctx, box, col, top, big, label, k, lead, win, lose):
        x, y, w, _ = box
        cx = x + w / 2
        a = 0.45 if lose else 1.0
        fonts.draw(ctx, ("ПОБЕДА" if win else top), cx, 300, 30 if not win else 38,
                   rgb=col if win else (0.75, 0.75, 0.78), alpha=a)
        fonts.draw(ctx, big, cx, 378, 62, rgb=(1, 1, 1), alpha=a, stroke=4, stroke_rgb=(0, 0, 0))
        sub = f"УРОВЕНЬ {min(k + 1, self.L)}/{self.L}" + (" · ВПЕРЕДИ" if lead else "")
        if win:
            sub = "ВСЕ УРОВНИ ПРОБИТЫ"
        fonts.draw(ctx, sub, cx, 422, 26, rgb=col if lead or win else (0.6, 0.6, 0.65), alpha=a)
        fonts.draw(ctx, label, cx, 488, 40, rgb=col, alpha=a, stroke=3, stroke_rgb=(0, 0, 0))

    def _rrect(self, ctx, x, y, w, h, r):
        ctx.new_sub_path()
        ctx.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        ctx.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        ctx.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        ctx.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
        ctx.close_path()

    def _column(self, ctx, box, col, k, rem, dim):
        x, y, w, h = box
        a = 0.35 if dim else 1.0
        for lw, al in ((16, 0.10), (8, 0.22), (3, 1.0)):
            self._rrect(ctx, x, y, w, h, 14)
            ctx.set_source_rgba(*col, al * a)
            ctx.set_line_width(lw)
            ctx.stroke()
        # финиш — клетчатая полоса
        sq = 15
        fy = y + h - 22
        for i in range(int(w // sq)):
            ctx.rectangle(x + i * sq + 2, fy + (i % 2) * 8 - 4, sq, 8)
        ctx.set_source_rgba(1, 1, 1, 0.55 * a)
        ctx.fill()
        for i in range(k, self.L):
            ly = self.lv_y(i)
            cur = i == k
            txt = fmt(rem if cur else self.hp[i])
            size = 40 if cur else 25
            tw = fonts.width(fonts.DEFAULT, size, txt) + 26
            ctx.set_line_width(8 if cur else 3)
            ctx.set_source_rgba(*col, (1.0 if cur else 0.55) * a)
            ctx.move_to(x + 10, ly)
            ctx.line_to(x + w / 2 - tw / 2, ly)
            ctx.move_to(x + w / 2 + tw / 2, ly)
            ctx.line_to(x + w - 10, ly)
            ctx.stroke()
            fonts.draw(ctx, txt, x + w / 2, ly + size * 0.36, size,
                       rgb=(1, 1, 1) if cur else col, alpha=(1.0 if cur else 0.75) * a,
                       stroke=4 if cur else 0, stroke_rgb=(0, 0, 0))

    def _pile(self, ctx, t, dt, k):
        x, y, w, h = self.box_c
        target = self.lv_y(min(k, self.L - 1)) - 6 if k < self.L else y + h - 30
        if t < self.t0:
            target = y + 120 + 105
        if self.pile_y is None:
            self.pile_y = y + 120 + 105
            self.pile_v = 0.0
        if self.pile_y < target:
            self.pile_v += 5200 * dt
            self.pile_y = min(target, self.pile_y + self.pile_v * dt)
        else:
            self.pile_v = 0.0
            self.pile_y = target
        stretch = min(2.2, 1 + self.pile_v / 1400)
        for px, py, r, ph, br in self.pile:
            jy = math.sin(t * 9 + ph) * 1.6
            yy = self.pile_y - py * stretch - r + jy
            if yy < y + 8:
                continue
            ctx.arc(x + px, yy, r, 0, 6.2832)
            c = self.col_c
            ctx.set_source_rgba(c[0] * br, c[1] * br, c[2] * br, 0.95)
            ctx.fill()

    def _ball(self, ctx, t, k):
        x, y, w, h = self.box_g
        if t >= self.g_end or k >= self.L:
            return
        i = next((j for j, ht in enumerate(self.hit_t) if ht > t), None)
        if i is None:
            return
        prev = self.hit_t[i - 1] if i else self.t0 - 0.5
        lv = self.hits[i][0]
        ty = self.lv_y(lv) - 16
        fall = min(0.9, (self.hit_t[i] - prev) * 0.85)
        p = (t - (self.hit_t[i] - fall)) / fall
        if p < 0:
            return
        p = min(1.0, p)
        by = y + 40 + (ty - y - 40) * p * p
        bx = x + w / 2 + math.sin(i * 2.3) * w * 0.28
        for j in range(8):  # след
            yy = by - j * 14 * p
            ctx.arc(bx, yy, 16 * (1 - j / 9), 0, 6.2832)
            ctx.set_source_rgba(*self.col_g, 0.18 * (1 - j / 8))
            ctx.fill()
        g = cairo.RadialGradient(bx, by, 0, bx, by, 44)
        g.add_color_stop_rgba(0, *self.col_g, 0.55)
        g.add_color_stop_rgba(1, *self.col_g, 0)
        ctx.set_source(g)
        ctx.arc(bx, by, 44, 0, 6.2832)
        ctx.fill()
        ctx.arc(bx, by, 16, 0, 6.2832)
        ctx.set_source_rgb(*[min(1, c * 1.15 + 0.15) for c in self.col_g])
        ctx.fill()
        self.ball_x = bx

    def _burst(self, x, y, col, n, spd):
        for _ in range(n):
            a = self.rng.uniform(math.pi, 2 * math.pi) if self.rng.random() < 0.8 else self.rng.uniform(0, 6.28)
            v = self.rng.uniform(0.3, 1) * spd
            self.parts.append([x, y, math.cos(a) * v, math.sin(a) * v, self.rng.uniform(0.5, 1.1), col,
                               self.rng.uniform(2.5, 5.5)])

    def _break(self, box, col, i, t):
        x, y, w, _ = box
        ly = self.lv_y(i)
        self.events.append((t, "break", 1.0 - i / max(1, self.L)))
        if len(self.shards) > 24:  # пачка уровней разом в начале — без лишнего мусора
            return
        for half in (0, 1):
            self.shards.append([x + 10 + half * w / 2, ly, w / 2 - 20, self.rng.uniform(-90, 90) + (half * 2 - 1) * 160,
                                self.rng.uniform(-260, -80), 0.0, (half * 2 - 1) * self.rng.uniform(2, 5), col, 1.0])
        self._burst(x + w / 2, ly, col, 26, 650)
        self.shake = min(1.0, self.shake + 0.35)

    def _events(self, t, dt):
        g_k, _ = self._state(self.g_done(t), self.hp)
        c_k, _ = self._state(self.c_done(t), self.hp)
        for i in range(self.c_prev, c_k):
            self._break(self.box_c, self.col_c, i, t)
        self.c_prev = c_k
        for j, ht in enumerate(self.hit_t):
            if t - dt < ht <= t:
                lv, d = self.hits[j]
                x, _, w, _ = self.box_g
                bx = getattr(self, "ball_x", x + w / 2)
                self._burst(bx, self.lv_y(lv) - 10, self.col_g, 12, 380)
                self.floats.append([bx + self.rng.uniform(-30, 30), self.lv_y(lv) - 40, "+" + fmt(d), 1.0])
                self.events.append((t, "hit", lv / max(1, self.L)))
        for i in range(self.g_prev, g_k):
            self._break(self.box_g, self.col_g, i, t)
        self.g_prev = g_k
        if t - dt < self.win_t <= t:
            self.events.append((t, "win", 0))
            box, col = (self.box_g, self.col_g) if self.growth_wins else (self.box_c, self.col_c)
            x, y, w, h = box
            for _ in range(140):
                self._burst(x + self.rng.uniform(20, w - 20), y + h - 40, col, 1, 1400)

    def _fx(self, ctx, dt):
        keep = []
        for p in self.parts:
            p[0] += p[2] * dt
            p[1] += p[3] * dt
            p[3] += 900 * dt
            p[4] -= dt
            if p[4] > 0:
                ctx.arc(p[0], p[1], p[6], 0, 6.2832)
                ctx.set_source_rgba(*p[5], min(1, p[4] * 1.5))
                ctx.fill()
                keep.append(p)
        self.parts = keep
        keep = []
        for s in self.shards:
            s[0] += s[3] * dt
            s[1] += s[4] * dt
            s[4] += 1300 * dt
            s[5] += s[6] * dt
            s[8] -= dt * 1.2
            if s[8] > 0:
                ctx.save()
                ctx.translate(s[0] + s[2] / 2, s[1])
                ctx.rotate(s[5])
                ctx.set_source_rgba(*s[7], s[8])
                ctx.set_line_width(6)
                ctx.move_to(-s[2] / 2, 0)
                ctx.line_to(s[2] / 2, 0)
                ctx.stroke()
                ctx.restore()
                keep.append(s)
        self.shards = keep
        keep = []
        for f in self.floats:
            f[1] -= 70 * dt
            f[3] -= dt * 0.9
            if f[3] > 0:
                fonts.draw(ctx, f[2], f[0], f[1], 34, rgb=self.col_g, alpha=f[3], stroke=3, stroke_rgb=(0, 0, 0))
                keep.append(f)
        self.floats = keep

    def _win(self, ctx, t, box, col):
        x, y, w, h = box
        p = min(1.0, (t - self.win_t) / 0.5)
        pulse = 0.5 + 0.5 * math.sin(t * 8)
        self._rrect(ctx, x, y, w, h, 14)
        ctx.set_source_rgba(*col, 0.10 + 0.08 * pulse * p)
        ctx.fill()
        if self.rng.random() < 0.6:
            self._burst(x + self.rng.uniform(20, w - 20), y + h - 40, col, 3, 1200)
        sz = 70 + 10 * pulse
        fonts.draw(ctx, "ПОБЕДА!", x + w / 2, y + h / 2, sz * p, rgb=(1, 1, 1), stroke=7, stroke_rgb=col)

    # ---------- звук ----------
    def write_wav(self, path, sr=44100):
        n = int(self.S * sr)
        out = np.zeros(n, dtype=np.float32)
        rs = np.random.RandomState(1)
        for t0, kind, h in self.events:
            i = int(t0 * sr)
            if i >= n:
                continue
            if kind == "hit":
                L = int(0.25 * sr)
                tt = np.arange(L) / sr
                f = 330 * 2 ** (h * 2)
                seg = (np.sin(2 * np.pi * f * tt) + 0.4 * np.sin(4 * np.pi * f * tt)) * np.exp(-tt * 16) * 0.3
            elif kind == "break":
                L = int(0.35 * sr)
                tt = np.arange(L) / sr
                noise = rs.uniform(-1, 1, L)
                noise = np.convolve(noise, np.ones(6) / 6, mode="same")
                thump = np.sin(2 * np.pi * (90 + 60 * h) * tt) * np.exp(-tt * 14)
                seg = (noise * np.exp(-tt * 11) * 0.35 + thump * 0.4)
            else:  # победа — арпеджио
                L = int(1.6 * sr)
                tt = np.arange(L) / sr
                seg = np.zeros(L)
                for k, f in enumerate((523, 659, 784, 1047)):
                    s0 = int(k * 0.13 * sr)
                    t2 = tt[: L - s0]
                    seg[s0:] += np.sin(2 * np.pi * f * t2) * np.exp(-t2 * 3) * 0.22
            j = min(n, i + L)
            out[i:j] += seg[: j - i].astype(np.float32)
        out = np.tanh(out * 1.2)
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes((out * 30000).astype(np.int16).tobytes())


def render(out_path, seconds=45, levels=22, scenario="fact", winner="growth", theme="ice_fire",
           title="", seed=None, growth_left=False, progress=None, ffmpeg="ffmpeg"):
    race = Race(seconds, levels, scenario, winner, theme, title, seed, growth_left)
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H)
    ctx = cairo.Context(surf)
    tmp_v = out_path + ".v.mp4"
    tmp_a = out_path + ".wav"
    cmd = [ffmpeg, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{W}x{H}",
           "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", tmp_v]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    frames = int(seconds * FPS)
    dt = 1 / FPS
    try:
        for f in range(frames):
            race.frame(ctx, f * dt, dt)
            surf.flush()
            proc.stdin.write(bytes(surf.get_data()))
            if progress and f % 30 == 0:
                progress(f / frames)
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("ffmpeg не смог записать видео")
        race.write_wav(tmp_a)
        r = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", tmp_v, "-i", tmp_a, "-c:v", "copy", "-c:a", "aac",
                            "-b:a", "160k", "-shortest", "-movflags", "+faststart", out_path],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("ffmpeg: " + r.stderr[-300:])
    finally:
        if proc.poll() is None:
            proc.kill()
        for p in (tmp_v, tmp_a):
            if os.path.exists(p):
                os.remove(p)
    return race


def frame_png(opts, t=None):
    """Кадр для предпросмотра в панели (PNG)."""
    import io
    o = _opts(opts)
    race = Race(o["seconds"], o["levels"], o["scenario"], o["winner"], o["theme"], o["title"], 7, o["growth_left"])
    t = race.t0 + race.R * 0.55 if t is None else t
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H)
    ctx = cairo.Context(surf)
    step = 1 / FPS
    tt = 0.0
    while tt < t:  # проматываем, чтобы частицы и куча встали на место
        race.frame(ctx, tt, step)
        tt += step * 3
    race.frame(ctx, t, step)
    surf.flush()
    buf = io.BytesIO()
    surf.write_to_png(buf)
    return buf.getvalue()


# ---------- запуск из панели ----------
status = {"running": False, "done": 0, "total": 0, "progress": 0.0, "msg": ""}
_lock = threading.Lock()


def _opts(o):
    o = dict(o or {})
    pick = random.Random()
    sc = o.get("scenario") or "random"
    th = o.get("theme") or "random"
    return {
        "seconds": max(20, min(120, int(o.get("seconds") or 45))),
        "levels": max(10, min(30, int(o.get("levels") or 22))),
        "scenario": sc if sc in SCENARIOS else pick.choice(list(SCENARIOS)),
        "winner": o.get("winner") if o.get("winner") in ("growth", "const", "random") else "growth",
        "theme": th if th in THEMES else pick.choice(list(THEMES)),
        "title": str(o.get("title") or "").strip()[:60],
        "growth_left": {"left": True, "right": False}.get(o.get("side"), pick.random() < 0.5),
    }


def _one(opts, k, count):
    from . import describe
    cfg = store.config()
    o = _opts(opts)
    cid = time.strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
    out_dir = os.path.join(store.CLIPS, "Гонка_уровней")
    os.makedirs(out_dir, exist_ok=True)
    from . import clipname
    out = os.path.join(out_dir, f"short_{cid}.mp4")  # имя по названию — когда ролик готов

    def prog(p):
        status["progress"] = (k + p) / count

    race = render(out, o["seconds"], o["levels"], o["scenario"], o["winner"], o["theme"], o["title"],
                  progress=prog, growth_left=o["growth_left"])
    from . import adprofiles, fitsize
    prof = adprofiles.pick(adprofiles.candidates(cfg, "gen", "Гонка уровней"))
    if prof:
        from . import pipeline
        clean = out[:-4] + ".noad.mp4"
        os.replace(out, clean)
        try:
            pipeline.make_short(out, clean, 0, o["seconds"], "", None, adprofiles.with_profile(cfg, prof),
                                layout="crop", ad=True, peak=race.win_t - 1.5)
        finally:
            os.remove(clean)
    seconds = pipeline.video_duration(out) if prof else float(o["seconds"])
    out = fitsize.finish(out, seconds, cfg)
    many = words(race.c_count).lower()
    title = f"1 шар против {words(race.c_count, True).lower()} шаров — кто первым пробьёт {o['levels']} уровней?"
    about = (f"Слева и справа одинаковые уровни. С одной стороны {many} шаров с постоянной силой, "
             f"с другой — один шар: {SCENARIO_NAMES[o['scenario']]}. Досмотри до конца 👀")
    clip = {
        "id": cid, "streamer": "Гонка уровней", "kind": "gen", "episode": "",
        "file": os.path.relpath(out, store.ROOT).replace("\\", "/"),
        "title": title, "caption": "", "duration": round(seconds, 1), "source": "генератор",
        "start": 0, "mb": round(os.path.getsize(out) / 1e6, 1), "created": time.strftime("%Y-%m-%d %H:%M"),
        "status": "queued" if cfg["publish"].get("enabled") else "ready",
        "ad_name": prof["name"] if prof else "",
        "meta": adprofiles.apply_meta({"video_title": "Гонка уровней"}, prof), "about": about, "ai_tags": [],
    }
    describe.refresh(clip, cfg)
    store.add_clip(clip)
    clipname.rename(clip)


def start(opts, count=1):
    with _lock:
        if status["running"]:
            raise RuntimeError("генератор уже работает — дождись окончания")
        status.update(running=True, done=0, total=count, progress=0.0, msg="")

    def run():
        try:
            for k in range(count):
                store.wait_if_paused(None)
                _one(opts, k, count)
                status["done"] = k + 1
            store.log("Генератор", f"«Гонка уровней»: готово роликов {count}")
            status["msg"] = f"Готово роликов: {count}"
        except Exception as e:  # noqa: BLE001
            store.log("Генератор", f"«Гонка уровней»: ошибка {e}")
            status["msg"] = f"Ошибка: {e}"
        finally:
            status["running"] = False
            status["progress"] = 1.0

    threading.Thread(target=run, daemon=True).start()
