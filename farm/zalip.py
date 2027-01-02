"""Генератор залипалок: физические анимации для нижней половины шортса (1080x960).

У каждого пресета есть набор настроек (PARAMS): ползунки, цвета, переключатели.
Панель строит по ним форму, «Рандом» берёт случайные значения, «По умолчанию» — default.
Рендер через pycairo, кадры идут прямо в ffmpeg; звук отскоков — отдельным WAV.
"""
import colorsys
import math
import random
import subprocess
import wave

import numpy as np

from . import fonts

try:
    import cairo
except ImportError:  # pragma: no cover
    cairo = None

TAU = math.tau

# ---------- цвета ----------
PALETTES = ["rainbow", "fire", "neon", "ice", "sunset", "pastel", "gold", "mono", "custom", "chroma"]
PALETTE_NAMES = {"rainbow": "Радуга", "fire": "Огонь", "neon": "Неон", "ice": "Лёд", "sunset": "Закат",
                 "pastel": "Пастель", "gold": "Золото", "mono": "Белый", "custom": "Свой градиент (цвет 1 → 2)",
                 "chroma": "Хромакей: фото/видео в стенках"}
CHROMA_RGB = (0.0, 1.0, 0.0)  # чистый зелёный: при сборке ролика вместо него подставляется фото или видео
SCALES = {"major": [523, 587, 659, 784, 880, 1047, 1175, 1319],
          "minor": [523, 587, 622, 698, 784, 831, 932, 1047],
          "penta": [523, 587, 659, 784, 880, 1047, 1175, 1319, 1568],
          "low": [262, 294, 330, 392, 440, 523, 587, 659]}
NOTES = SCALES["major"]


def hsl(h, s, l):
    h = (h % 360) / 360
    s /= 100
    l /= 100

    def f(n):
        k = (n + h * 12) % 12
        a = s * min(l, 1 - l)
        return l - a * max(-1, min(k - 3, 9 - k, 1))

    return f(0), f(8), f(4)


def hex2rgb(h, default=(1, 1, 1)):
    try:
        h = str(h).lstrip("#")
        return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except (ValueError, IndexError):
        return default


def rgb2hex(c):
    return "#" + "".join(f"{max(0, min(255, int(v * 255))):02x}" for v in c)


def color(t, palette="rainbow", c1=(1, 0.3, 0.5), c2=(0.3, 0.6, 1)):
    t = t % 1
    if palette == "chroma":
        return CHROMA_RGB
    if palette == "fire":
        return hsl(t * 50, 95, 50 + t * 15)
    if palette == "neon":
        return hsl(280 + t * 140, 100, 62)
    if palette == "ice":
        return hsl(175 + t * 60, 90, 55 + t * 20)
    if palette == "sunset":
        return hsl(330 + t * 70, 90, 60)
    if palette == "pastel":
        return hsl(t * 360, 75, 78)
    if palette == "gold":
        return hsl(35 + t * 20, 90, 50 + abs(t - 0.5) * 30)
    if palette == "mono":
        v = 0.75 + 0.25 * abs(t * 2 - 1)
        return v, v, v
    if palette == "custom":
        u = 1 - abs(t * 2 - 1)  # туда-обратно, без скачка цвета
        return tuple(a + (b - a) * u for a, b in zip(c1, c2))
    return hsl(t * 360, 90, 60)


# ---------- описание настроек ----------
def P(id_, label, type_, default, lo=None, hi=None, step=None, options=None, rand=True):
    d = {"id": id_, "label": label, "type": type_, "default": default}
    if lo is not None:
        d.update(min=lo, max=hi, step=step or (1 if type_ == "int" else 0.01))
    if options:
        d["options"] = options
    d["rand"] = rand
    return d


BREAK_OPTS = [["dots", "Осыпается точками"], ["shards", "Разлетается осколками"], ["flash", "Вспышка-волна"],
              ["none", "Просто исчезает"]]
COMMON = [
    P("palette", "Палитра", "select", "rainbow", options=[[k, v] for k, v in PALETTE_NAMES.items()]),
    P("color1", "Цвет 1", "color", "#ff4d8d"),
    P("color2", "Цвет 2", "color", "#4dc3ff"),
    P("bg", "Фон", "color", "#07060c", rand=False),
    P("ball_color", "Цвет шарика", "select", "white",
      options=[["white", "Белый"], ["palette", "По палитре"], ["custom", "Цвет 1"]]),
    P("trail", "След шарика", "select", "none",
      options=[["none", "Нет"], ["short", "Короткий"], ["long", "Длинный"], ["rings", "Контуры"]]),
    P("glow", "Свечение", "float", 0.7, 0, 1, 0.05),
    P("counter", "Счётчик сверху", "bool", False, rand=False),
    P("scale", "Звук отскоков", "select", "major",
      options=[["major", "Мажор"], ["minor", "Минор"], ["penta", "Пентатоника"], ["low", "Низкие ноты"]]),
    P("timescale", "Скорость всего", "float", 1.0, 0.4, 2.0, 0.05, rand=False),
]

# «Почти победа» — правило для всех залипалок на весь ролик, без таймера и счёта: шарик снова и
# снова подлетает к выходу или к шипу — время замедляется, камера приближается, слышно сердцебиение;
# пронесло (или выход ускользнул) — короткая передышка, и всё заново.
# Включается в ролике (zalip.drama), здесь — тонкая настройка и предпросмотр.
DRAMA_PARAMS = [
    P("drama", "Показать «Почти победу» в предпросмотре", "bool", False, rand=False),
    P("slowmo", "Замедление у выхода и шипов", "float", 0.6, 0, 0.85, 0.05),
    P("zoom", "Приближение к шарику", "float", 0.35, 0, 0.8, 0.05),
    P("reach", "С какого расстояния напряжение", "int", 70, 30, 160, 5),
]


class Base:
    NAME = ""
    DRAMA = True     # «Почти победа» возможна (нет — у пресетов без шарика и выхода)
    MAXB = 64        # предел шариков, где пресет их размножает
    DESC = ""
    PARAMS = []

    def __init__(self, W=1080, H=960, params=None, seed=None):
        self.W, self.H = W, H
        self.k = min(W / 540, H / 600)  # масштаб: базовая сцена ~540x600
        self.p = defaults(self.ID)
        if params:
            for d in self.PARAMS + COMMON + DRAMA_PARAMS:
                if d["id"] in params and params[d["id"]] is not None:
                    self.p[d["id"]] = _coerce(d, params[d["id"]])
        self.seed = random.randrange(10 ** 9) if seed is None else seed
        self.rng = random.Random(self.seed)
        self.fx = random.Random(self.seed + 1)  # частицы — отдельно, чтобы картинка не влияла на физику
        self.C = (W / 2, H / 2)
        self.drama = False
        self.gate = None  # «убегающий выход» у пресетов без своего выхода
        self.dur = None
        self.score = 0
        self._twin = False
        self.t = 0.0
        self.events = []  # (время, частота) — для звука
        self.note_i = 0
        if self.p.get("palette") == "chroma":  # хромакей: без свечения (полупрозрачный зелёный вырезается плохо)
            self.p["glow"] = 0.0
            if self.p.get("ball_color") == "palette":
                self.p["ball_color"] = "white"
        self.c1, self.c2 = hex2rgb(self.p["color1"]), hex2rgb(self.p["color2"])
        self.bgc = hex2rgb(self.p["bg"], (0.03, 0.02, 0.05))
        self.notes = SCALES.get(self.p["scale"], NOTES)
        self.reset_full()

    # ---------- общее ----------
    def col(self, t):
        return color(t, self.p["palette"], self.c1, self.c2)

    def reset_full(self):
        self.parts, self.balls, self.ghosts, self.flyers = [], [], [], []
        self.reset_at = None
        self.count = 0
        self.reset()

    def reset(self):
        pass

    def ping(self, idx=None, freq=None):
        self.score += 1
        if not self.events or self.t - self.events[-1][0] > 0.04:
            if freq is None:
                if idx is None:
                    idx = self.note_i
                    self.note_i += 1
                freq = self.notes[idx % len(self.notes)]
            self.events.append((self.t, freq))

    def burst(self, x, y, c, n, sp, kind=0):
        if self._twin:
            return
        sp *= self.k
        for _ in range(n):
            a = self.fx.random() * TAU
            v = (0.3 + self.fx.random()) * sp
            self.parts.append([x, y, math.cos(a) * v, math.sin(a) * v, 1.0, c, kind])

    def break_fx(self, cx, cy, r, c, mode):
        if mode == "dots":
            for i in range(36):
                a = i / 36 * TAU
                self.burst(cx + math.cos(a) * r, cy + math.sin(a) * r, c, 2, 160)
        elif mode == "shards":
            for i in range(24):
                a = i / 24 * TAU
                x, y = cx + math.cos(a) * r, cy + math.sin(a) * r
                v = (120 + self.fx.random() * 200) * self.k
                self.parts.append([x, y, math.cos(a) * v, math.sin(a) * v, 1.0, c, 1])
        elif mode == "flash":
            self.ghosts.append([cx, cy, r, 1.0, c])
        self.events.append((self.t, 196))

    def new_ball(self, x=None, y=None, speed=None, angle=None, r=None, c=None):
        a = self.rng.random() * TAU if angle is None else angle
        sp = (self.p.get("speed", 400) if speed is None else speed) * self.k
        return {"x": self.C[0] + math.cos(a) * 5 if x is None else x,
                "y": self.C[1] - 20 * self.k if y is None else y,
                "vx": math.cos(a) * sp, "vy": math.sin(a) * sp,
                "r": (r if r is not None else self.p.get("ball", 10)) * self.k,
                "c": self.rng.random() if c is None else c, "tr": [], "a": 0.0, "va": 0.0, "cd": 0.0}

    def keep_speed(self, b):
        s = math.hypot(b["vx"], b["vy"])
        mn = self.p.get("speed", 400) * self.k
        mx = 2200 * self.k
        if s < mn:
            f = mn / (s or 1)
            b["vx"] *= f
            b["vy"] *= f
        elif s > mx:
            b["vx"] *= mx / s
            b["vy"] *= mx / s

    def reflect(self, b, nx, ny, rest=1.0, keep=True, jitter=30):
        """Отражение, если шарик движется вдоль нормали (nx, ny) — то есть в стенку."""
        vn = b["vx"] * nx + b["vy"] * ny
        if vn > 0:
            b["vx"] -= (1 + rest) * vn * nx
            b["vy"] -= (1 + rest) * vn * ny
            if jitter:
                b["vx"] += (self.rng.random() - 0.5) * jitter * self.k
            if keep:
                self.keep_speed(b)
            else:
                mx = 2000 * self.k
                s = math.hypot(b["vx"], b["vy"])
                if s > mx:
                    b["vx"] *= mx / s
                    b["vy"] *= mx / s
            return True
        return False

    def inside_circle(self, b, cx, cy, R, **kw):
        dx, dy = b["x"] - cx, b["y"] - cy
        d = math.hypot(dx, dy) or 1
        if d + b["r"] > R:
            nx, ny = dx / d, dy / d
            hit = self.reflect(b, nx, ny, **kw)
            kk = max(0, R - b["r"])
            b["x"], b["y"] = cx + nx * kk, cy + ny * kk
            return hit
        return False

    def outside_circle(self, b, cx, cy, R, **kw):
        dx, dy = b["x"] - cx, b["y"] - cy
        d = math.hypot(dx, dy) or 1
        if d < R + b["r"]:
            nx, ny = dx / d, dy / d
            b["x"], b["y"] = cx + nx * (R + b["r"]), cy + ny * (R + b["r"])
            return self.reflect(b, -nx, -ny, **kw)
        return False

    def segment(self, b, ax, ay, bx, by, **kw):
        ex, ey = bx - ax, by - ay
        L2 = ex * ex + ey * ey or 1
        u = max(0.0, min(1.0, ((b["x"] - ax) * ex + (b["y"] - ay) * ey) / L2))
        qx, qy = ax + ex * u, ay + ey * u
        dx, dy = b["x"] - qx, b["y"] - qy
        d = math.hypot(dx, dy)
        if d < b["r"]:
            if d < 1e-6:
                dx, dy, d = -ey, ex, math.sqrt(L2)
            nx, ny = dx / d, dy / d
            b["x"], b["y"] = qx + nx * b["r"], qy + ny * b["r"]
            return self.reflect(b, -nx, -ny, **kw)
        return False

    def walls(self, b):
        W, H = self.W, self.H
        if b["x"] < b["r"]:
            b["x"], b["vx"] = b["r"], abs(b["vx"])
        if b["x"] > W - b["r"]:
            b["x"], b["vx"] = W - b["r"], -abs(b["vx"])
        if b["y"] < b["r"]:
            b["y"], b["vy"] = b["r"], abs(b["vy"])
        if b["y"] > H - b["r"]:
            b["y"], b["vy"] = H - b["r"], -abs(b["vy"]) * 0.9

    def move(self, b, dt, g=None):
        g = (self.p.get("grav", 0) if g is None else g) * self.k
        b["vy"] += g * dt
        b["x"] += b["vx"] * dt
        b["y"] += b["vy"] * dt
        b["a"] += b["va"] * dt
        if b["cd"] > 0:
            b["cd"] -= dt

    def step(self, dt):
        dt *= self.p.get("timescale", 1.0)
        self.t += dt
        if self.drama:
            dt = self.drama_step(dt)
        if dt:
            self.update(dt)
            self.fly(dt)
        k = self.k
        for p in self.parts:
            p[0] += p[2] * dt
            p[1] += p[3] * dt
            p[3] += 400 * k * dt
            p[4] -= dt * 1.2
        self.parts = [p for p in self.parts if p[4] > 0][-3000:]
        for g in self.ghosts:
            g[2] += 260 * k * dt
            g[3] -= dt * 1.6
        self.ghosts = [g for g in self.ghosts if g[3] > 0]
        if self.reset_at is not None and self.t > self.reset_at:
            self.reset_full()

    def update(self, dt):
        pass

    # ---------- вылет за кадр ----------
    def fly_away(self, b):
        """Шарик вырвался наружу: он не лопается, а улетает за кадр и только там исчезает."""
        b["fly"] = self.t
        self.flyers.append(b)

    def fly(self, dt):
        if not self.flyers:
            return
        W, H = self.W, self.H
        keep = []
        for b in self.flyers:
            self.move(b, dt)
            m = b["r"] * 3
            if -m < b["x"] < W + m and -H < b["y"] < H + m and self.t - b["fly"] < 6:
                keep.append(b)
        self.flyers = keep

    # ---------- «Почти победа»: напряжение у выхода и шипов ----------
    def tension_targets(self):
        """[(x, y, "exit" | "spike")] — куда шарику опасно или заветно подлететь. Нет — нет напряжения."""
        return []

    def enable_drama(self, seconds=None, fps=30, sub=6):
        self.drama = True
        self.dur = seconds
        self.drama_setup()
        self.d_state()

    def drama_setup(self):
        """Пресет может подготовить сцену так, чтобы опасное место точно было (лезвие, шип…)."""

    def d_state(self):
        self.tz, self.tpeak, self.beat = 0.0, 0.0, 0.0
        self.tpt = None
        self.calm = 0.0
        self.lull = 0.0  # сколько уже без напряжения — тогда «чуткость» растёт
        self.hold = 0.0  # сколько уже в напряжении подряд — долго нельзя, нужна волна
        self.focus = list(self.C)
        own = type(self).tension_targets is not Base.tension_targets
        if not own and "arena" in self.p and self.gate is None:
            self.gate = self.rng.random() * TAU  # выход, который ускользает в последний миг

    def gate_geo(self):
        R = self.p["arena"] * self.k
        r = max([b["r"] for b in self.balls[:40]] or [8 * self.k])
        return R, (r * 1.25 + 6 * self.k) / R

    def gate_step(self, dt):
        """Выход сам подползает к шарику, а когда тот уже летит в него — ускользает на волосок."""
        if not self.balls:
            return
        C = self.C
        R, half = self.gate_geo()
        best = None
        for b in self.balls[:40]:
            dx, dy = b["x"] - C[0], b["y"] - C[1]
            d = math.hypot(dx, dy) or 1
            if best is None or d + b["r"] > best[0]:
                best = (d + b["r"], math.atan2(dy, dx), b, (b["vx"] * dx + b["vy"] * dy) / d)
        near, ba, b, vout = best
        diff = (self.gate - ba + math.pi) % TAU - math.pi
        need = half + b["r"] / R + 0.015
        close = R - near
        if vout > 0 and close < b["r"] * 3:
            if abs(diff) < need:  # летит прямо в выход — в последний миг выход отъезжает
                sgn = 1 if diff >= 0 else -1
                self.gate += sgn * min(need - abs(diff), 16 * dt)
                if close < b["r"] * 0.8:  # удар — выход точно мимо, на волосок
                    self.gate = ba + sgn * need
        else:  # подманивает: ползёт туда, куда шарик сейчас ударит
            vx, vy = b["vx"], b["vy"]
            px, py = b["x"] - C[0], b["y"] - C[1]
            A = vx * vx + vy * vy
            if A > 1:
                Bq = px * vx + py * vy
                tt = (-Bq + math.sqrt(max(0.0, Bq * Bq - A * (px * px + py * py - R * R)))) / A
                ia = math.atan2(py + vy * tt, px + vx * tt)
                d2 = (self.gate - ia + math.pi) % TAU - math.pi
                self.gate -= max(-1.0, min(1.0, d2 * 2)) * 7.0 * dt
        self.gate %= TAU

    def gate_targets(self):
        R, half = self.gate_geo()  # края щели: шарик проносится мимо них на волосок
        return [(self.C[0] + math.cos(self.gate + s_ * half) * R, self.C[1] + math.sin(self.gate + s_ * half) * R,
                 "exit") for s_ in (-1, 1)]

    def drama_step(self, dt):
        """Возвращает dt для физики: рядом с выходом или шипом время замедляется."""
        if self.gate is not None:
            self.gate_step(dt)
            tg = self.gate_targets()
        else:
            tg = self.tension_targets() if self.balls else []
        # давно не было напряжения — «чуткость» растёт, чтобы волны шли весь ролик
        reach = self.p["reach"] * self.k * min(4.0, 1 + max(0.0, self.lull - 1.5) * 1.0)
        best, bpt, bb = 0.0, None, None
        for x, y, kind in tg:
            for b in self.balls[:40]:
                dx, dy = x - b["x"], y - b["y"]
                vx, vy = b["vx"], b["vy"]
                A = vx * vx + vy * vy
                # смотрим чуть вперёд: насколько близко шарик пролетит мимо в ближайшие 0.8 с
                tca = min(0.8, max(0.0, (dx * vx + dy * vy) / A)) if A > 1 else 0.0
                d = math.hypot(dx - vx * tca, dy - vy * tca) - b["r"]
                if d > reach:
                    continue
                c = (1 - max(0.0, d) / reach) * (1 - 0.5 * tca / 0.8)
                if tca == 0 and A > 1:  # улетает прочь — напряжение спадает
                    c *= 0.5
                if c > best:
                    best, bpt, bb = c, (x, y, kind), b
        if self.t < self.calm:  # передышка после «пронесло» — чтобы напряжение шло волнами
            best *= 0.15
        rate = 9.0 if best > self.tz else 2.2
        self.tz += (best - self.tz) * min(1.0, dt * rate)
        if bpt:
            self.tpt = bpt
            fx, fy = (bpt[0] + bb["x"]) / 2, (bpt[1] + bb["y"]) / 2
            self.focus[0] += (fx - self.focus[0]) * min(1.0, dt * 6)
            self.focus[1] += (fy - self.focus[1]) * min(1.0, dt * 6)
        self.tpeak = max(self.tpeak, self.tz)
        self.lull = 0.0 if self.tz > 0.4 else self.lull + dt
        self.hold = self.hold + dt if self.tz > 0.4 else 0.0
        if self.hold > 2.0:  # слишком долго на пике — отпускаем, следующая волна скоро
            self.calm = self.t + self.rng.uniform(1.6, 2.6)
            self.hold = 0.0
        if self.tz < 0.25 and self.tpeak > 0.6:  # пронесло
            self.events.append((self.t, 784 if self.tpt and self.tpt[2] == "spike" else 330))
            self.tpeak = 0.0
            self.calm = self.t + self.rng.uniform(1.2, 2.2)
        if self.tz > 0.35 and not self._twin:  # сердцебиение, чаще — чем ближе
            self.beat -= dt
            if self.beat <= 0:
                self.events.append((self.t, 98))
                self.beat = 0.55 - 0.3 * self.tz
        return dt * (1 - self.p["slowmo"] * self.tz)

    def drama_begin(self, ctx):
        """Приближение камеры к опасному месту (до рисования сцены)."""
        z = 1 + self.p["zoom"] * self.tz
        if z > 1.001:
            fx, fy = self.focus
            ctx.translate(fx, fy)
            ctx.scale(z, z)
            ctx.translate(-fx, -fy)

    def drama_mark(self, ctx):
        """Пульсирующая метка у выхода (зелёная) или шипа (красная) — в координатах сцены."""
        if self.gate is not None:  # убегающий выход — зелёная щель на стенке
            R, half = self.gate_geo()
            R += 3 * self.k
            c = (0.3, 1, 0.55)
            ctx.new_path()
            ctx.arc(self.C[0], self.C[1], R, self.gate - half, self.gate + half)
            ctx.set_source_rgb(*self.bgc)
            ctx.set_line_width(9 * self.k)
            ctx.stroke_preserve()
            ctx.set_source_rgba(*c, 0.25 + 0.5 * self.tz)
            ctx.set_line_width(14 * self.k)
            ctx.stroke()
            for s_ in (-1, 1):
                a = self.gate + s_ * half
                ctx.new_path()
                ctx.arc(self.C[0] + math.cos(a) * R, self.C[1] + math.sin(a) * R, 5 * self.k, 0, TAU)
                ctx.set_source_rgb(*c)
                ctx.fill()
        if self.tz < 0.05 or not self.tpt:
            return
        x, y, kind = self.tpt
        rgb = (1, 0.25, 0.3) if kind == "spike" else (0.3, 1, 0.55)
        pulse = 0.5 + 0.5 * math.sin(self.t * 18)
        ctx.new_path()
        ctx.arc(x, y, (10 + 10 * pulse) * self.k, 0, TAU)
        ctx.set_source_rgba(*rgb, 0.7 * self.tz)
        ctx.set_line_width(3 * self.k)
        ctx.stroke()

    def drama_vignette(self, ctx):
        if self.tz < 0.02:
            return
        W, H = self.W, self.H
        g = cairo.RadialGradient(W / 2, H / 2, min(W, H) * 0.3, W / 2, H / 2, max(W, H) * 0.75)
        g.add_color_stop_rgba(0, 0, 0, 0, 0)
        red = self.tpt and self.tpt[2] == "spike"
        g.add_color_stop_rgba(1, 0.35 if red else 0, 0, 0, 0.65 * self.tz)
        ctx.set_source(g)
        ctx.rectangle(0, 0, W, H)
        ctx.fill()

    # ---------- рисование ----------
    def stroke_glow(self, ctx, c, w):
        g = self.p["glow"]
        if g > 0:
            for width, alpha in ((w * 3.2, 0.12), (w * 2, 0.22)):
                ctx.set_source_rgba(*c, alpha * g)
                ctx.set_line_width(width)
                ctx.stroke_preserve()
        ctx.set_source_rgb(*c)
        ctx.set_line_width(w)
        ctx.stroke()

    def arc(self, ctx, cx, cy, r, a0, a1, c, w):
        ctx.new_path()
        ctx.arc(cx, cy, r, a0, a1)
        self.stroke_glow(ctx, c, w)

    def ball_rgb(self, b):
        m = self.p["ball_color"]
        if m == "palette":
            return self.col(b["c"])
        if m == "custom":
            return self.c1
        return 1, 1, 1

    def draw_balls(self, ctx, balls=None):
        balls = self.balls + self.flyers if balls is None else balls
        k = self.k
        trail = self.p["trail"]
        n = {"short": 10, "long": 40, "rings": 60}.get(trail, 0)
        few = len(balls) < 25
        for b in balls:
            c = self.ball_rgb(b)
            if n and few:
                b["tr"].append((b["x"], b["y"], b["r"]))
                del b["tr"][:-n]
                L = len(b["tr"])
                for i, (x, y, r) in enumerate(b["tr"]):
                    a = (i + 1) / L
                    tc = self.col(b["c"] + i / 60) if self.p["ball_color"] == "white" else c
                    ctx.new_path()
                    if trail == "rings":
                        ctx.set_source_rgba(*tc, 0.5 * a)
                        ctx.set_line_width(2 * k)
                        ctx.arc(x, y, r, 0, TAU)
                        ctx.stroke()
                    else:
                        ctx.set_source_rgba(*tc, 0.45 * a)
                        ctx.arc(x, y, r * (0.4 + 0.6 * a), 0, TAU)
                        ctx.fill()
            if few and self.p["glow"] > 0:
                ctx.set_source_rgba(*c, 0.25 * self.p["glow"])
                ctx.new_path()
                ctx.arc(b["x"], b["y"], b["r"] * 1.7, 0, TAU)
                ctx.fill()
            self.draw_ball_shape(ctx, b, c)

    def draw_ball_shape(self, ctx, b, c):
        ctx.set_source_rgb(*c)
        ctx.new_path()
        ctx.arc(b["x"], b["y"], b["r"], 0, TAU)
        ctx.fill()

    def draw(self, ctx):
        k = self.k
        ctx.set_source_rgb(*self.bgc)
        ctx.rectangle(0, 0, self.W, self.H)
        ctx.fill()
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.set_line_join(cairo.LINE_JOIN_ROUND)
        ctx.save()
        if self.drama:
            self.drama_begin(ctx)
        self.paint(ctx)
        for g in self.ghosts:
            ctx.set_source_rgba(*g[4], max(0, g[3]))
            ctx.set_line_width(6 * k * g[3])
            ctx.new_path()
            ctx.arc(g[0], g[1], g[2], 0, TAU)
            ctx.stroke()
        for p in self.parts:
            ctx.set_source_rgba(*p[5], max(0, p[4]))
            if p[6] == 1:
                ctx.set_line_width(3 * k)
                ctx.new_path()
                ctx.move_to(p[0], p[1])
                ctx.line_to(p[0] - p[2] * 0.03, p[1] - p[3] * 0.03)
                ctx.stroke()
            else:
                ctx.rectangle(p[0] - 2 * k, p[1] - 2 * k, 4 * k, 4 * k)
                ctx.fill()
        self.draw_balls(ctx)
        if self.drama:
            self.drama_mark(ctx)
        ctx.restore()
        if self.drama:
            self.drama_vignette(ctx)
        elif self.p["counter"]:
            txt = self.info()
            if txt:
                ctx.new_path()
                fonts.draw(ctx, txt, self.W / 2, 40 * k, 30 * k, stroke=3 * k)

    def paint(self, ctx):
        pass

    def info(self):
        return ""


# ====================== ПРЕСЕТЫ ======================
class Rings(Base):
    ID = "rings"
    NAME = "Побег из колец"
    DESC = "Шарик пробивает вращающиеся кольца по одному, кольцо осыпается"
    PARAMS = [
        P("rings", "Колец", "int", 8, 2, 60),
        P("outer", "Внешний радиус", "int", 250, 140, 290),
        P("inner", "Внутренний радиус", "int", 60, 25, 160),
        P("thick", "Толщина колец", "float", 8, 2, 20, 0.5),
        P("gap", "Размер прохода, °", "int", 40, 12, 120),
        P("spiral", "Сдвиг проходов (спираль), °", "int", 0, 0, 60),
        P("rot", "Вращение, °/с", "int", 60, 0, 240),
        P("alt", "Кольца крутятся навстречу", "bool", True),
        P("ball", "Размер шарика", "float", 12, 4, 30, 0.5),
        P("grav", "Гравитация", "int", 900, 0, 2000, 10),
        P("speed", "Скорость шарика", "int", 420, 150, 900, 10),
        P("brk", "Разрушение кольца", "select", "dots", options=BREAK_OPTS),
        P("fill", "Заливка внутри", "bool", False),
        P("core", "Ядро в центре", "bool", False),
    ]

    def reset(self):
        p, k = self.p, self.k
        n = int(p["rings"])
        lo, hi = min(p["inner"], p["outer"] - 10), p["outer"]
        self.rings = []
        g0 = self.rng.random() * TAU
        for i in range(n):
            r = (lo + i * ((hi - lo) / max(1, n - 1))) * k
            self.rings.append({"r": r, "g": g0 + math.radians(p["spiral"]) * i, "a": 0.0,
                               "sp": (-1 if (i % 2 and p["alt"]) else 1) * (1 + i * 0.08), "t": i / n, "alive": True})
        self.balls.append(self.new_ball(y=self.C[1] - (lo * 0.4) * k if p["core"] else None))

    def ang_off(self, b, ring):
        a = (math.atan2(b["y"] - self.C[1], b["x"] - self.C[0]) - ring["a"] - ring["g"]) % TAU
        if a > math.pi:
            a -= TAU
        return abs(a)

    def kill(self, ring):
        ring["alive"] = False
        self.count += 1
        self.break_fx(self.C[0], self.C[1], ring["r"], self.col(ring["t"]), self.p["brk"])

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        TH = p["thick"] * k
        rot = math.radians(p["rot"])
        for r in self.rings:
            r["a"] += rot * r["sp"] * dt
        for b in self.balls:
            self.move(b, dt)
            if p["core"]:
                if self.outside_circle(b, C[0], C[1], 16 * k):
                    self.ping()
            dx, dy = b["x"] - C[0], b["y"] - C[1]
            d = math.hypot(dx, dy) or 1
            nx, ny = dx / d, dy / d
            ring = next((r for r in self.rings if r["alive"]), None)
            if not ring:  # все кольца пробиты — шарик улетает за кадр
                self.fly_away(b)
                b["gone"] = True
                continue
            if ring:
                inner = ring["r"] - TH / 2
                if d + b["r"] > inner:
                    half = p["gap"] * math.pi / 360 - b["r"] / ring["r"] * 0.8
                    if self.ang_off(b, ring) < half:
                        if d - b["r"] > ring["r"] + TH / 2:
                            self.kill(ring)
                    elif d < ring["r"]:
                        if self.reflect(b, nx, ny):
                            self.ping()
                        kk = inner - b["r"]
                        b["x"], b["y"] = C[0] + nx * kk, C[1] + ny * kk
                    else:
                        self.kill(ring)
        self.balls = [b for b in self.balls if not b.get("gone")]
        if not self.balls and not self.flyers and self.reset_at is None:
            self.reset_at = self.t + 0.8

    def tension_targets(self):
        ring = next((r for r in self.rings if r["alive"]), None)
        if not ring:
            return []
        half = self.p["gap"] * math.pi / 360
        a0 = ring["a"] + ring["g"]
        C = self.C
        return [(C[0] + math.cos(a0 + s * half) * ring["r"], C[1] + math.sin(a0 + s * half) * ring["r"], "exit")
                for s in (-1, 1)]

    def paint(self, ctx):
        C, k = self.C, self.k
        TH = self.p["thick"] * k
        half = self.p["gap"] * math.pi / 360
        alive = [r for r in self.rings if r["alive"]]
        if self.p["fill"] and alive:
            ctx.set_source_rgba(*self.col(alive[0]["t"]), 0.13)
            ctx.new_path()
            ctx.arc(C[0], C[1], alive[0]["r"], 0, TAU)
            ctx.fill()
        for r in alive:
            a0 = r["a"] + r["g"]
            self.arc(ctx, C[0], C[1], r["r"], a0 + half, a0 - half + TAU, self.col(r["t"]), TH)
        if self.p["core"]:
            ctx.set_source_rgb(*self.col(self.t * 0.1))
            ctx.new_path()
            ctx.arc(C[0], C[1], 16 * k, 0, TAU)
            ctx.fill()

    def info(self):
        return f"Колец осталось: {sum(r['alive'] for r in self.rings)}"


class Polygons(Base):
    ID = "polygons"
    NAME = "Побег из фигур"
    DESC = "Вложенные вращающиеся многоугольники с проходом в одной стороне"
    PARAMS = [
        P("layers", "Слоёв", "int", 5, 1, 16),
        P("sides", "Углов", "int", 3, 3, 8),
        P("outer", "Внешний размер", "int", 260, 150, 290),
        P("inner", "Внутренний размер", "int", 90, 40, 180),
        P("gap", "Размер прохода, доля стороны", "float", 0.25, 0.12, 0.7, 0.01),
        P("thick", "Толщина", "float", 6, 2, 16, 0.5),
        P("rot", "Вращение, °/с", "int", 50, 0, 200),
        P("alt", "Слои крутятся навстречу", "bool", True),
        P("ball", "Размер шарика", "float", 11, 4, 26, 0.5),
        P("grav", "Гравитация", "int", 800, 0, 2000, 10),
        P("speed", "Скорость шарика", "int", 420, 150, 900, 10),
        P("brk", "Разрушение", "select", "shards", options=BREAK_OPTS),
    ]

    def reset(self):
        p, k = self.p, self.k
        n = int(p["layers"])
        lo, hi = min(p["inner"], p["outer"] - 10), p["outer"]
        self.polys = [{"R": (lo + i * ((hi - lo) / max(1, n - 1))) * k, "a": self.rng.random() * TAU,
                       "sp": (-1 if (i % 2 and p["alt"]) else 1) * (1 + i * 0.1), "t": i / max(1, n),
                       "alive": True} for i in range(n)]
        self.balls.append(self.new_ball(x=self.C[0], y=self.C[1]))

    def edges(self, poly):
        n = int(self.p["sides"])
        C, R, a = self.C, poly["R"], poly["a"]
        pts = [(C[0] + math.cos(a + i * TAU / n) * R, C[1] + math.sin(a + i * TAU / n) * R) for i in range(n + 1)]
        g = self.p["gap"]
        out = []
        for i in range(n):
            (x0, y0), (x1, y1) = pts[i], pts[i + 1]
            if i == 0:
                u0, u1 = (1 - g) / 2, (1 + g) / 2
                out.append((x0, y0, x0 + (x1 - x0) * u0, y0 + (y1 - y0) * u0))
                out.append((x0 + (x1 - x0) * u1, y0 + (y1 - y0) * u1, x1, y1))
            else:
                out.append((x0, y0, x1, y1))
        return out

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        rot = math.radians(p["rot"])
        for poly in self.polys:
            poly["a"] += rot * poly["sp"] * dt
        for b in self.balls:
            self.move(b, dt)
            poly = next((q for q in self.polys if q["alive"]), None)
            if not poly:  # все фигуры пробиты — шарик улетает за кадр
                self.fly_away(b)
                b["gone"] = True
                continue
            if poly:
                r0 = b["r"]
                b["r"] = r0 + p["thick"] * k / 2
                for e in self.edges(poly):
                    if self.segment(b, *e):
                        self.ping()
                b["r"] = r0
                if math.hypot(b["x"] - C[0], b["y"] - C[1]) > poly["R"] + b["r"]:
                    poly["alive"] = False
                    self.count += 1
                    self.break_fx(C[0], C[1], poly["R"] * 0.9, self.col(poly["t"]), p["brk"])
        self.balls = [b for b in self.balls if not b.get("gone")]
        if not self.balls and not self.flyers and self.reset_at is None:
            self.reset_at = self.t + 0.8

    def tension_targets(self):
        poly = next((q for q in self.polys if q["alive"]), None)
        if not poly:
            return []
        e = self.edges(poly)
        return [(e[0][2], e[0][3], "exit"), (e[1][0], e[1][1], "exit")]

    def paint(self, ctx):
        k = self.k
        for poly in self.polys:
            if not poly["alive"]:
                continue
            ctx.new_path()
            for x0, y0, x1, y1 in self.edges(poly):
                ctx.move_to(x0, y0)
                ctx.line_to(x1, y1)
            self.stroke_glow(ctx, self.col(poly["t"]), self.p["thick"] * k)

    def info(self):
        return f"Осталось: {sum(q['alive'] for q in self.polys)}"


class Grow(Base):
    ID = "grow"
    NAME = "Растущий шар"
    DESC = "Шарик растёт с каждым ударом о стенку. Задел лезвие — снова маленький, и шаров вдвое больше"
    MAXB = 48
    PARAMS = [
        P("arena", "Размер арены", "int", 240, 150, 290),
        P("shape", "Форма арены", "select", "0",
          options=[["0", "Круг"], ["3", "Треугольник"], ["4", "Квадрат"], ["5", "Пятиугольник"], ["6", "Шестиугольник"]]),
        P("arot", "Вращение арены, °/с", "int", 0, 0, 120),
        P("ball", "Начальный размер", "float", 10, 3, 40, 0.5),
        P("grow", "Прирост за удар, %", "float", 4, 1, 15, 0.5),
        P("grav", "Гравитация", "int", 600, 0, 2000, 10),
        P("speed", "Скорость шарика", "int", 450, 150, 900, 10),
        P("blades", "Лезвий на стенке", "int", 1, 0, 3),
        P("bsize", "Размер лезвия", "int", 55, 25, 110),
        P("bspeed", "Скорость лезвия, °/с", "int", 70, 10, 220, 5),
        P("maxballs", "Максимум шаров", "int", 32, 2, 48),
    ]

    def reset(self):
        self.ang = 0.0
        self.bang = self.rng.random() * TAU
        self.balls.append(self.new_ball())

    def blade_r(self):
        n = int(self.p["shape"])
        R = self.p["arena"] * self.k
        return R * (math.cos(math.pi / n) if n else 1)

    def drama_setup(self):
        self.p["blades"] = max(1, int(self.p["blades"]))

    def tension_targets(self):
        return [(t[2][0], t[2][1], "spike") for t in self.blades()] if int(self.p["blades"]) else []

    def blades(self):
        """Треугольные лезвия: широкой стороной лежат на внутренней стороне стенки, остриём к центру."""
        p, k, C = self.p, self.k, self.C
        Rb = self.blade_r()
        h = p["bsize"] * k
        half = math.asin(min(0.95, h * 0.62 / Rb))  # основание ~1.25 высоты
        out = []
        nb = int(p["blades"])
        for i in range(nb):
            a = self.bang + i * TAU / max(1, nb)
            out.append([(C[0] + math.cos(a - half) * Rb, C[1] + math.sin(a - half) * Rb),
                        (C[0] + math.cos(a + half) * Rb, C[1] + math.sin(a + half) * Rb),
                        (C[0] + math.cos(a) * (Rb - h), C[1] + math.sin(a) * (Rb - h))])
        return out

    @staticmethod
    def tri_dist(x, y, tri):
        """Расстояние от точки до треугольника (0 — внутри)."""
        (ax, ay), (bx, by), (cx, cy) = tri

        def side(px, py, qx, qy):
            return (qx - px) * (y - py) - (qy - py) * (x - px)
        s1, s2, s3 = side(ax, ay, bx, by), side(bx, by, cx, cy), side(cx, cy, ax, ay)
        if (s1 >= 0 and s2 >= 0 and s3 >= 0) or (s1 <= 0 and s2 <= 0 and s3 <= 0):
            return 0.0
        best = 1e18
        for (px, py), (qx, qy) in (((ax, ay), (bx, by)), ((bx, by), (cx, cy)), ((cx, cy), (ax, ay))):
            ex, ey = qx - px, qy - py
            u = max(0.0, min(1.0, ((x - px) * ex + (y - py) * ey) / (ex * ex + ey * ey or 1)))
            best = min(best, math.hypot(x - px - ex * u, y - py - ey * u))
        return best

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        n = int(p["shape"])
        self.ang += math.radians(p["arot"]) * dt
        self.bang += math.radians(p["bspeed"]) * dt
        blades = self.blades() if int(p["blades"]) else []
        born = []
        lim = R * (math.cos(math.pi / n) if n else 1) - 6 * k
        for b in self.balls:
            self.move(b, dt)
            hit = False
            if n == 0:
                hit = self.inside_circle(b, C[0], C[1], R)
            else:
                pts = [(C[0] + math.cos(self.ang + i * TAU / n - math.pi / 2) * R,
                        C[1] + math.sin(self.ang + i * TAU / n - math.pi / 2) * R) for i in range(n + 1)]
                for i in range(n):
                    hit |= self.segment(b, *pts[i], *pts[i + 1])
                if math.hypot(b["x"] - C[0], b["y"] - C[1]) > R:  # на всякий случай: не дать вылететь
                    b["x"], b["y"] = C[0], C[1]
            if hit:
                self.ping()
                b["r"] = min(lim * 0.97, b["r"] * (1 + p["grow"] / 100))
                self.burst(b["x"], b["y"], self.col(b["r"] / R), 6, 120)
            if b["cd"] <= 0:
                for tri in blades:
                    if self.tri_dist(b["x"], b["y"], tri) < b["r"]:
                        self.cut(b, born)
                        break
            if b["r"] >= lim * 0.97 and self.reset_at is None:
                self.reset_at = self.t + 1.5
                self.burst(C[0], C[1], self.col(0.5), 120, 500)
        self.balls += born

    def cut(self, b, born):
        """Лезвие задело шар: он снова начального размера, и шаров становится вдвое больше."""
        p, k, C = self.p, self.k, self.C
        self.burst(b["x"], b["y"], (1, 1, 1), 18, 260, kind=1)
        self.events.append((self.t, 880))
        self.score += 1
        b["r"] = p["ball"] * k
        b["cd"] = 0.5
        to_c = math.atan2(C[1] - b["y"], C[0] - b["x"])  # отбрасываем к центру, подальше от лезвия
        sp = max(math.hypot(b["vx"], b["vy"]), p["speed"] * k)
        b["vx"], b["vy"] = math.cos(to_c - 0.4) * sp, math.sin(to_c - 0.4) * sp
        if len(self.balls) + len(born) < min(self.MAXB, int(p["maxballs"])):
            nb = dict(b)
            nb["tr"] = []
            nb["c"] = b["c"] + 0.15
            nb["vx"], nb["vy"] = math.cos(to_c + 0.4) * sp, math.sin(to_c + 0.4) * sp
            born.append(nb)

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k + 3 * k
        n = int(p["shape"])
        ctx.new_path()
        if n == 0:
            ctx.arc(C[0], C[1], R, 0, TAU)
        else:
            for i in range(n + 1):
                a = self.ang + i * TAU / n - math.pi / 2
                ctx.line_to(C[0] + math.cos(a) * R, C[1] + math.sin(a) * R)
        self.stroke_glow(ctx, self.col(0.6), 6 * k)
        if int(p["blades"]):
            chroma = p["palette"] == "chroma"
            for tri in self.blades():
                ctx.new_path()
                for x, y in tri:
                    ctx.line_to(x, y)
                ctx.close_path()
                if chroma:
                    ctx.set_source_rgb(*self.col(0))
                    ctx.fill()
                    continue
                g = cairo.LinearGradient(*tri[2], (tri[0][0] + tri[1][0]) / 2, (tri[0][1] + tri[1][1]) / 2)
                g.add_color_stop_rgb(0, 0.97, 0.97, 1)
                g.add_color_stop_rgb(1, 0.45, 0.48, 0.55)
                ctx.set_source(g)
                ctx.fill_preserve()
                ctx.set_source_rgb(*self.col(self.t * 0.1))
                ctx.set_line_width(2.5 * k)
                ctx.stroke()

    def ball_rgb(self, b):
        if self.p["ball_color"] == "white":
            return self.col(b["r"] / (self.p["arena"] * self.k))
        return super().ball_rgb(b)

    def info(self):
        if not self.balls:
            return ""
        big = max(b["r"] for b in self.balls)
        return f"Размер: {round(big / self.k)} · шаров: {len(self.balls)}"


class Breaker(Base):
    ID = "breaker"
    NAME = "Разбивалка"
    DESC = "Шарики разбивают мозаику из ячеек внутри круга"
    PARAMS = [
        P("arena", "Размер арены", "int", 240, 150, 290),
        P("cell", "Размер ячейки", "float", 18, 8, 40, 1),
        P("cshape", "Форма ячеек", "select", "hex",
          options=[["hex", "Шестиугольники"], ["square", "Квадраты"], ["circle", "Кружки"]]),
        P("pattern", "Узор", "select", "0",
          options=[["0", "Полосы"], ["1", "Спираль"], ["2", "Кольца"], ["3", "Радуга по кругу"]]),
        P("balls", "Шариков", "int", 2, 1, 8),
        P("ball", "Размер шарика", "float", 10, 4, 24, 0.5),
        P("grav", "Гравитация", "int", 0, 0, 1500, 10),
        P("speed", "Скорость шарика", "int", 500, 150, 900, 10),
        P("pierce", "Прожигают насквозь", "bool", True),
    ]
    MAXB = 24

    def reset(self):
        p, k, C = self.p, self.k, self.C
        s = p["cell"] * k
        R = p["arena"] * k
        pat = int(p["pattern"])
        hexg = p["cshape"] == "hex"
        self.cells = []
        j, y = 0, -R
        while y <= R:
            xx = -R + ((j % 2) * s / 2 if hexg else 0)
            while xx <= R:
                d = math.hypot(xx, y)
                if d <= R - s * 0.7:
                    if pat == 0:
                        t = math.floor((y + R) / (2 * R) * 7) / 7
                    elif pat == 1:
                        t = math.atan2(y, xx) / TAU + d / R * 0.8
                    elif pat == 2:
                        t = math.floor(d / R * 6) / 6
                    else:
                        t = math.atan2(y, xx) / TAU + 0.5
                    self.cells.append([C[0] + xx, C[1] + y, t, True, -1.0])
                xx += s
            j += 1
            y += s * (0.866 if hexg else 1)
        for _ in range(int(p["balls"])):
            b = self.new_ball(x=C[0] + (self.rng.random() - 0.5) * 20 * k, y=C[1] - R + 5 * k + p["ball"] * k)
            self.cells = [c for c in self.cells if math.hypot(c[0] - b["x"], c[1] - b["y"]) > b["r"] + s]
            self.balls.append(b)
        self.gs = s * 2  # сетка корзин — чтобы не перебирать все ячейки для каждого шарика
        self.grid = {}
        for c in self.cells:
            self.grid.setdefault((int(c[0] // self.gs), int(c[1] // self.gs)), []).append(c)

    def near(self, x, y, rad):
        g = self.gs
        for gx in range(int((x - rad) // g), int((x + rad) // g) + 1):
            for gy in range(int((y - rad) // g), int((y + rad) // g) + 1):
                yield from self.grid.get((gx, gy), ())

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        pierce = p["pierce"]
        for b in self.balls:
            self.move(b, dt)
            if self.inside_circle(b, C[0], C[1], R):
                self.ping()
            lim = b["r"] + p["cell"] * k * 0.48
            for c in self.near(b["x"], b["y"], lim):
                if not c[3]:
                    continue
                ex, ey = b["x"] - c[0], b["y"] - c[1]
                if ex * ex + ey * ey < lim * lim:
                    c[3] = False
                    c[4] = self.t
                    self.count += 1
                    if pierce:  # летит дальше и выжигает всё на пути
                        if self.rng.random() < 0.35:
                            self.burst(c[0], c[1], (1, 0.55 + 0.3 * self.fx.random(), 0.15), 2, 90)
                    else:
                        e = math.hypot(ex, ey) or 1
                        self.reflect(b, -ex / e, -ey / e)
                        self.burst(c[0], c[1], self.col(c[2]), 4, 140)
                    self.ping()
        if self.reset_at is None and self.count >= len(self.cells):
            self.reset_at = self.t + 2

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        self.arc(ctx, C[0], C[1], p["arena"] * k + 3 * k, 0, TAU, self.col(0.6), 6 * k)
        s = p["cell"] * k * 0.5 * 0.98
        sh = p["cshape"]
        chroma = p["palette"] == "chroma"
        for c in self.cells:
            burn = self.t - c[4] if not c[3] and c[4] >= 0 else None
            if c[3] or (burn is not None and burn < 0.7 and not chroma):
                if c[3]:
                    ctx.set_source_rgb(*self.col(c[2]))
                else:  # выгорает: белое → оранжевое → тёмно-красное → гаснет
                    q = burn / 0.7
                    ctx.set_source_rgba(1, max(0.0, 0.9 - q * 1.1), max(0.0, 0.5 - q * 1.5), 1 - q)
                ctx.new_path()
                if sh == "hex":
                    for i in range(6):
                        a = i / 6 * TAU + math.pi / 6
                        ctx.line_to(c[0] + math.cos(a) * s, c[1] + math.sin(a) * s)
                    ctx.close_path()
                elif sh == "square":
                    ctx.rectangle(c[0] - s * 0.95, c[1] - s * 0.95, s * 1.9, s * 1.9)
                else:
                    ctx.arc(c[0], c[1], s * 0.9, 0, TAU)
                ctx.fill()

    def info(self):
        return f"Разбито: {self.count} / {len(self.cells)}"


class Multiply(Base):
    ID = "multiply"
    NAME = "Размножайки"
    DESC = "Шарик вылетел из кольца через проход — вместо него появляются новые"
    PARAMS = [
        P("arena", "Радиус кольца", "int", 240, 120, 290),
        P("gap", "Размер прохода, °", "int", 35, 10, 120),
        P("rot", "Вращение, °/с", "int", 50, 0, 240),
        P("thick", "Толщина кольца", "float", 8, 2, 20, 0.5),
        P("spawn", "Сколько новых за вылет", "int", 2, 1, 4),
        P("start", "Шариков в начале", "int", 3, 1, 10),
        P("max", "Максимум шариков", "int", 400, 30, 800, 10),
        P("ball", "Размер шарика", "float", 8, 3, 20, 0.5),
        P("grav", "Гравитация", "int", 500, 0, 2000, 10),
        P("speed", "Скорость шарика", "int", 350, 150, 900, 10),
    ]

    def reset(self):
        self.ring = {"a": 0.0, "g": self.rng.random() * TAU}
        for _ in range(int(self.p["start"])):
            self.balls.append(self.new_ball())

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        R, TH = p["arena"] * k, p["thick"] * k
        self.ring["a"] += math.radians(p["rot"]) * dt
        keep = []
        for b in self.balls:
            self.move(b, dt)
            dx, dy = b["x"] - C[0], b["y"] - C[1]
            d = math.hypot(dx, dy) or 1
            nx, ny = dx / d, dy / d
            if d - b["r"] > R + TH / 2 or b["y"] > self.H + b["r"]:
                self.count += 1
                self.fly_away(b)  # не лопается — улетает за кадр
                self.ping()
                for _ in range(int(p["spawn"])):
                    if len(keep) + len(self.balls) < p["max"]:
                        keep.append(self.new_ball(c=self.count * 0.07))
                continue
            inner = R - TH / 2
            if d + b["r"] > inner:
                a = (math.atan2(dy, dx) - self.ring["a"] - self.ring["g"]) % TAU
                a = abs(a - TAU if a > math.pi else a)
                half = p["gap"] * math.pi / 360 - b["r"] / R * 0.8
                if a >= half:
                    if d < R:
                        if self.reflect(b, nx, ny):
                            self.ping()
                        kk = inner - b["r"]
                    else:
                        kk = R + TH + b["r"] + 1
                    b["x"], b["y"] = C[0] + nx * kk, C[1] + ny * kk
            keep.append(b)
        self.balls = keep[: int(p["max"])]
        if not self.balls and self.reset_at is None:
            self.reset_at = self.t + 1

    def tension_targets(self):
        R = self.p["arena"] * self.k
        half = self.p["gap"] * math.pi / 360
        a0 = self.ring["a"] + self.ring["g"]
        C = self.C
        return [(C[0] + math.cos(a0 + s * half) * R, C[1] + math.sin(a0 + s * half) * R, "exit") for s in (-1, 1)]

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        half = p["gap"] * math.pi / 360
        a0 = self.ring["a"] + self.ring["g"]
        self.arc(ctx, C[0], C[1], p["arena"] * k, a0 + half, a0 - half + TAU, self.col(self.t * 0.05), p["thick"] * k)

    def ball_rgb(self, b):
        if self.p["ball_color"] == "white" and len(self.balls) > 20:
            return self.col(b["c"])
        return super().ball_rgb(b)

    def info(self):
        return f"Шариков: {len(self.balls)}"


class Traps(Base):
    ID = "traps"
    NAME = "Ловушки-размножители"
    DESC = ("Квадрат, на углах крутятся дуги-ловушки: заходят внутрь и выходят наружу. "
            "Задела дуга шарик — он вспыхивает, меняет цвет и делится на два, пока квадрат не забьётся")
    PARAMS = [
        P("side", "Размер квадрата", "int", 520, 300, 700, 10),
        P("hook", "Размер дуг", "float", 0.27, 0.15, 0.45, 0.01),
        P("rot", "Скорость дуг, °/с", "int", 220, 40, 600, 10),
        P("thick", "Толщина дуг", "float", 7, 2, 16, 0.5),
        P("max", "Максимум шариков", "int", 450, 20, 900, 10),
        P("ball", "Размер шарика", "float", 6, 3, 14, 0.5),
        P("speed", "Скорость шарика", "int", 260, 80, 700, 10),
        P("cool", "Пауза между делениями шарика, с", "float", 0.8, 0.1, 3, 0.1),
        P("fill", "За сколько секунд квадрат заполнится", "int", 35, 10, 120, 1),
    ]
    VIVID = [(1, .2, .35), (1, .3, .8), (.65, .25, 1), (.2, .45, 1), (.2, .9, 1), (1, .9, .15), (1, .55, .1),
             (.35, 1, .3)]

    def reset(self):
        self.hooks = []
        for i in range(4):
            w = math.radians(self.p["rot"]) * self.rng.uniform(0.6, 1.3) * self.rng.choice((-1, 1))
            self.hooks.append({"th": self.rng.random() * TAU, "w": w, "flip": self.rng.uniform(2, 6)})
        self.balls.append(self.new_ball(x=self.C[0] + self.rng.uniform(-60, 60) * self.k,
                                        y=self.C[1] + self.rng.uniform(-60, 60) * self.k, c=0))
        self.full_at = None
        self.flashes = []
        self.t0 = self.t

    def cap(self):
        """Сколько шариков можно сейчас: растёт как в образце — сначала 1–2, к концу сотни."""
        fill = (getattr(self, "dur", None) or self.p["fill"]) * 0.92
        x = min(1.0, (self.t - self.t0) / max(1.0, fill))
        return max(1, min(self.p["max"], int(round(self.p["max"] ** (x ** 1.15)))))

    def box(self):
        h = self.p["side"] * self.k / 2
        C = self.C
        return C[0] - h, C[1] - h, C[0] + h, C[1] + h

    def corners(self):
        x0, y0, x1, y1 = self.box()
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    def hook_geo(self):
        """(центр дуги, радиус, угол начала) — полукруг от шарнира в углу до дальнего конца."""
        r = self.p["side"] * self.k * self.p["hook"]
        out = []
        for (px, py), h in zip(self.corners(), self.hooks):
            cx, cy = px + math.cos(h["th"]) * r, py + math.sin(h["th"]) * r
            out.append((cx, cy, r, h["th"] + math.pi, (px, py), h["w"]))
        return out

    def ball_rgb(self, b):
        cols = self.VIVID[:-1] if self.p.get("palette") == "chroma" else self.VIVID
        return cols[int(b["c"]) % len(cols)]

    def tension_targets(self):
        return [(cx + math.cos(a0 + math.pi) * r, cy + math.sin(a0 + math.pi) * r, "exit")
                for cx, cy, r, a0, _pv, _w in self.hook_geo()]

    def update(self, dt):
        p, k = self.p, self.k
        for h in self.hooks:
            h["th"] += h["w"] * dt
            h["flip"] -= dt
            if h["flip"] <= 0:  # иногда дуга разворачивается и меняет скорость
                h["w"] = -h["w"] * self.rng.uniform(0.8, 1.25)
                h["flip"] = self.rng.uniform(2, 7)
        geo = self.hook_geo()
        x0, y0, x1, y1 = self.box()
        TH = p["thick"] * k
        new = []
        room = self.cap() - len(self.balls)
        for b in self.balls:
            self.move(b, dt, g=0)
            for cx, cy, r, a0, (px, py), w in geo:
                dx, dy = b["x"] - cx, b["y"] - cy
                d = math.hypot(dx, dy) or 1
                if abs(d - r) > b["r"] + TH / 2:
                    continue
                if (math.atan2(dy, dx) - a0) % TAU > math.pi:  # вторая половина круга — дуги там нет
                    continue
                ux, uy = dx / d, dy / d
                side = 1 if d > r else -1
                kk = r + side * (TH / 2 + b["r"])
                b["x"], b["y"] = cx + ux * kk, cy + uy * kk
                nx, ny = -side * ux, -side * uy
                self.reflect(b, nx, ny, jitter=60)
                # дуга толкает шарик: скорость точки дуги вокруг шарнира
                tx, ty = -(b["y"] - py) * w, (b["x"] - px) * w
                push = tx * -nx + ty * -ny
                if push > 0:
                    b["vx"] += -nx * push * 0.6
                    b["vy"] += -ny * push * 0.6
                if b["cd"] <= 0:
                    b["cd"] = p["cool"]
                    b["c"] = int(b["c"]) + 1
                    if room > len(new):
                        self.flashes.append([b["x"], b["y"], self.t, self.ball_rgb(b)])
                        nb = self.new_ball(x=b["x"] + nx * b["r"], y=b["y"] + ny * b["r"], c=b["c"],
                                           angle=math.atan2(b["vy"], b["vx"]) + self.rng.uniform(0.5, 1.2))
                        nb["cd"] = p["cool"]
                        new.append(nb)
                        self.count += 1
                        self.ping(idx=self.count)
            # стенки квадрата
            if b["x"] < x0 + b["r"]:
                b["x"], b["vx"] = x0 + b["r"], abs(b["vx"])
            if b["x"] > x1 - b["r"]:
                b["x"], b["vx"] = x1 - b["r"], -abs(b["vx"])
            if b["y"] < y0 + b["r"]:
                b["y"], b["vy"] = y0 + b["r"], abs(b["vy"])
            if b["y"] > y1 - b["r"]:
                b["y"], b["vy"] = y1 - b["r"], -abs(b["vy"])
            sp = math.hypot(b["vx"], b["vy"]) or 1
            want = p["speed"] * k
            f = 1 + (want / sp - 1) * min(1.0, dt * 1.5)  # скорость плавно возвращается к обычной
            b["vx"] *= f
            b["vy"] *= f
        self.balls.extend(new)
        self.collide_balls()
        if len(self.balls) >= p["max"]:
            if self.full_at is None:
                self.full_at = self.t
            if self.t - self.full_at > 3 and self.reset_at is None:
                self.reset_at = self.t + 1

    def collide_balls(self):
        """Шарики толкаются друг с другом — к концу квадрат плотно забит."""
        if len(self.balls) < 2:
            return
        cell = self.p["ball"] * self.k * 2.2
        grid = {}
        for i, b in enumerate(self.balls):
            grid.setdefault((int(b["x"] // cell), int(b["y"] // cell)), []).append(i)
        B = self.balls
        for (gx, gy), idx in grid.items():
            for ox, oy in ((0, 0), (1, 0), (0, 1), (1, 1), (-1, 1)):
                other = grid.get((gx + ox, gy + oy))
                if not other:
                    continue
                for i in idx:
                    a = B[i]
                    for j in other:
                        if (ox, oy) == (0, 0) and j <= i:
                            continue
                        c = B[j]
                        dx, dy = c["x"] - a["x"], c["y"] - a["y"]
                        rr = a["r"] + c["r"]
                        d2 = dx * dx + dy * dy
                        if d2 >= rr * rr or d2 == 0:
                            continue
                        d = math.sqrt(d2)
                        nx, ny = dx / d, dy / d
                        o = (rr - d) / 2
                        a["x"] -= nx * o
                        a["y"] -= ny * o
                        c["x"] += nx * o
                        c["y"] += ny * o
                        vn = (c["vx"] - a["vx"]) * nx + (c["vy"] - a["vy"]) * ny
                        if vn < 0:
                            a["vx"] += vn * nx
                            a["vy"] += vn * ny
                            c["vx"] -= vn * nx
                            c["vy"] -= vn * ny

    def paint(self, ctx):
        p, k = self.p, self.k
        x0, y0, x1, y1 = self.box()
        wall = (0.88, 0.88, 0.9) if p.get("palette") != "chroma" else self.col(0.5)
        hook = (0.55, 0.55, 0.58) if p.get("palette") != "chroma" else self.col(0.5)
        ctx.new_path()
        ctx.rectangle(x0, y0, x1 - x0, y1 - y0)
        ctx.set_source_rgb(*wall)
        ctx.set_line_width(3 * k)
        ctx.stroke()
        for cx, cy, r, a0, _pv, _w in self.hook_geo():
            ctx.new_path()
            ctx.arc(cx, cy, r, a0, a0 + math.pi)
            ctx.set_source_rgb(*hook)
            ctx.set_line_width(p["thick"] * k)
            ctx.set_line_cap(cairo.LINE_CAP_ROUND)
            ctx.stroke()
        self.flashes = [f for f in self.flashes if self.t - f[2] < 0.4][-60:]
        for x, y, t0, c in self.flashes:  # вспышка-кольцо на месте деления
            a = (self.t - t0) / 0.4
            ctx.new_path()
            ctx.arc(x, y, p["ball"] * k * (1.5 + 2.5 * a), 0, TAU)
            ctx.set_source_rgba(*c, 0.8 * (1 - a))
            ctx.set_line_width(2 * k)
            ctx.stroke()
        for x, y in self.corners():
            ctx.new_path()
            ctx.arc(x, y, 6 * k, 0, TAU)
            ctx.set_source_rgb(*wall)
            ctx.fill()
            ctx.new_path()
            ctx.arc(x, y, 3.5 * k, 0, TAU)
            ctx.set_source_rgb(*self.bgc)
            ctx.fill()

    def info(self):
        return f"Шариков: {len(self.balls)}"


class Gears(Base):
    ID = "gears"
    NAME = "Шестерёнки-размножители"
    DESC = ("Планетарная передача: три шестерёнки на спицах катятся по зубчатому кольцу. "
            "Кубики падают вниз; задела шестерёнка — кубик вспыхивает, меняет цвет и делится")
    PARAMS = [
        P("arena", "Размер кольца", "int", 235, 160, 285, 5),
        P("planets", "Шестерёнок", "int", 3, 2, 5),
        P("planet", "Размер шестерёнок", "float", 0.24, 0.14, 0.32, 0.01),
        P("rot", "Скорость вращения, °/с", "int", 35, 5, 150, 1),
        P("max", "Максимум кубиков", "int", 60, 5, 300, 5),
        P("ball", "Размер кубика", "float", 8, 4, 16, 0.5),
        P("grav", "Гравитация", "int", 500, 0, 1500, 10),
        P("speed", "Скорость отскока", "int", 300, 100, 800, 10),
        P("cool", "Пауза между делениями кубика, с", "float", 1.0, 0.2, 4, 0.1),
        P("fill", "За сколько секунд кубиков станет максимум", "int", 35, 10, 120, 1),
    ]
    VIVID = Traps.VIVID
    ball_rgb = Traps.ball_rgb
    cap = Traps.cap

    def reset(self):
        self.car = self.rng.random() * TAU  # поворот спиц
        self.spin = 0.0                      # поворот самих шестерёнок
        self.dirn = self.rng.choice((-1, 1))
        self.flashes = []
        self.full_at = None
        self.t0 = self.t
        for _ in range(3):
            b = self.new_ball(x=self.C[0] + self.rng.uniform(-150, 150) * self.k,
                              y=self.C[1] + self.rng.uniform(80, 200) * self.k, c=self.rng.randrange(8))
            b["va"] = self.rng.uniform(-4, 4)
            self.balls.append(b)

    def geo(self):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        rp = R * p["planet"]
        L = R - rp - 14 * k
        n = int(p["planets"])
        pl = [(C[0] + math.cos(self.car + i * TAU / n) * L, C[1] + math.sin(self.car + i * TAU / n) * L)
              for i in range(n)]
        return R, rp, L, R * 0.085, pl

    def tension_targets(self):
        R, rp, L, rs, pl = self.geo()
        C = self.C
        out = []
        for x, y in pl:  # где шестерёнка ближе всего к кольцу — там давит
            a = math.atan2(y - C[1], x - C[0])
            out.append((C[0] + math.cos(a) * (L + rp), C[1] + math.sin(a) * (L + rp), "spike"))
        return out

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        w = math.radians(p["rot"]) * self.dirn
        self.car += w * dt
        R, rp, L, rs, pl = self.geo()
        self.spin += w * (1 - R / rp) * dt  # шестерёнка катится по внутренним зубцам кольца
        room = self.cap() - len(self.balls)
        new = []
        for b in self.balls:
            self.move(b, dt)
            if self.inside_circle(b, C[0], C[1], R - 9 * k, jitter=40):
                self.ping()
            self.outside_circle(b, C[0], C[1], rs + 6 * k, jitter=40)
            for x, y in pl:
                self.segment(b, C[0], C[1], x, y, jitter=40)
            for x, y in pl:
                dx, dy = b["x"] - x, b["y"] - y
                d = math.hypot(dx, dy) or 1
                if d >= rp + 7 * k + b["r"]:
                    continue
                nx, ny = dx / d, dy / d
                b["x"], b["y"] = x + nx * (rp + 7 * k + b["r"]), y + ny * (rp + 7 * k + b["r"])
                self.reflect(b, -nx, -ny, jitter=80)
                # шестерёнка подбрасывает кубик: скорость её края
                vx = -(b["y"] - C[1]) * w
                vy = (b["x"] - C[0]) * w
                b["vx"] += vx * 0.5 + nx * 60 * k
                b["vy"] += vy * 0.5 + ny * 60 * k
                b["va"] = self.rng.uniform(-8, 8)
                if b["cd"] <= 0:
                    b["cd"] = p["cool"]
                    b["c"] = int(b["c"]) + 1
                    self.flashes.append([b["x"], b["y"], self.t, self.ball_rgb(b)])
                    if room > len(new):
                        nb = self.new_ball(x=b["x"] + nx * b["r"], y=b["y"] + ny * b["r"], c=b["c"] + 3,
                                           angle=math.atan2(ny, nx) + self.rng.uniform(-0.8, 0.8))
                        nb["cd"] = p["cool"]
                        nb["va"] = self.rng.uniform(-8, 8)
                        new.append(nb)
                        self.count += 1
                        self.ping(idx=self.count)
            s = math.hypot(b["vx"], b["vy"])
            mx = 1400 * k
            if s > mx:
                b["vx"] *= mx / s
                b["vy"] *= mx / s
        self.balls.extend(new)
        Traps.collide_balls(self)
        if len(self.balls) >= p["max"]:
            if self.full_at is None:
                self.full_at = self.t
            if self.t - self.full_at > 4 and self.reset_at is None:
                self.reset_at = self.t + 1

    def keep_speed(self, b):  # отскок под гравитацией — без разгона до постоянной скорости
        s = math.hypot(b["vx"], b["vy"])
        mn = self.p["speed"] * self.k * 0.5
        if s < mn:
            f = mn / (s or 1)
            b["vx"] *= f
            b["vy"] *= f

    def gear(self, ctx, x, y, r, teeth, ang, tooth):
        metal = self.metal
        ctx.save()
        ctx.translate(x, y)
        ctx.rotate(ang)
        for i in range(teeth):
            ctx.save()
            ctx.rotate(i * TAU / teeth)
            ctx.rectangle(r - 2 * self.k, -tooth * 0.55, tooth + 2 * self.k, tooth * 1.1)
            ctx.restore()
        ctx.set_source_rgb(*[c * 0.8 for c in metal])
        ctx.fill()
        g = cairo.RadialGradient(-r * 0.3, -r * 0.3, r * 0.1, 0, 0, r)
        g.add_color_stop_rgb(0, *[min(1, c * 1.15) for c in metal])
        g.add_color_stop_rgb(1, *[c * 0.75 for c in metal])
        ctx.new_path()
        ctx.arc(0, 0, r, 0, TAU)
        ctx.set_source(g)
        ctx.fill()
        ctx.new_path()
        ctx.arc(0, 0, r * 0.72, 0, TAU)
        ctx.set_source_rgba(1, 1, 1, 0.25)
        ctx.set_line_width(1.5 * self.k)
        ctx.stroke()
        ctx.set_source_rgba(0.2, 0.2, 0.22, 0.8)
        for i in range(5):  # заклёпки
            a = i * TAU / 5
            ctx.new_path()
            ctx.arc(math.cos(a) * r * 0.45, math.sin(a) * r * 0.45, 1.6 * self.k, 0, TAU)
            ctx.fill()
        ctx.new_path()
        ctx.arc(0, 0, 3 * self.k, 0, TAU)
        ctx.set_source_rgb(0.25, 0.25, 0.28)
        ctx.fill()
        ctx.restore()

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        chroma = p.get("palette") == "chroma"
        self.metal = self.col(0.5) if chroma else (0.7, 0.71, 0.74)
        R, rp, L, rs, pl = self.geo()
        band = R * 0.14
        # толстое кольцо
        g = cairo.LinearGradient(C[0] - R, C[1] - R, C[0] + R, C[1] + R)
        g.add_color_stop_rgb(0, *[min(1, c * 1.2) for c in self.metal])
        g.add_color_stop_rgb(1, *[c * 0.8 for c in self.metal])
        ctx.new_path()
        ctx.arc(C[0], C[1], R + band / 2, 0, TAU)
        ctx.set_source(g)
        ctx.set_line_width(band)
        ctx.stroke()
        ctx.new_path()
        ctx.arc(C[0], C[1], R + band, 0, TAU)
        ctx.set_source_rgba(1, 1, 1, 0.6)
        ctx.set_line_width(2 * k)
        ctx.stroke()
        # внутренние зубцы кольца
        n = int(R / (4.2 * k))
        ctx.save()
        ctx.translate(*C)
        ctx.rotate(0)
        for i in range(n):
            ctx.save()
            ctx.rotate(i * TAU / n)
            ctx.rectangle(R - 8 * k, -1.6 * k, 8 * k, 3.2 * k)
            ctx.restore()
        ctx.set_source_rgb(*[c * 0.85 for c in self.metal])
        ctx.fill()
        ctx.restore()
        # спицы и шестерёнки
        for x, y in pl:
            ctx.new_path()
            ctx.move_to(*C)
            ctx.line_to(x, y)
            ctx.set_source_rgb(*[c * 0.9 for c in self.metal])
            ctx.set_line_width(11 * k)
            ctx.stroke()
        tooth = 9 * k
        nt = max(8, int(rp / (7 * k)))
        for i, (x, y) in enumerate(pl):
            self.gear(ctx, x, y, rp, nt, self.spin, tooth)
        self.gear(ctx, C[0], C[1], rs, 10, -self.car * 2, 6 * k)
        # вспышки
        self.flashes = [f for f in self.flashes if self.t - f[2] < 0.4][-40:]
        for x, y, t0, c in self.flashes:
            a = (self.t - t0) / 0.4
            ctx.new_path()
            ctx.arc(x, y, p["ball"] * k * (1.6 + 2.2 * a), 0, TAU)
            ctx.set_source_rgba(1, 1, 1, 0.85 * (1 - a))
            ctx.set_line_width(2 * k)
            ctx.stroke()

    def draw_balls(self, ctx, balls=None):
        """Кубики вместо шариков."""
        for b in (self.balls + self.flyers if balls is None else balls):
            c = self.ball_rgb(b)
            s = b["r"] * 1.5
            ctx.save()
            ctx.translate(b["x"], b["y"])
            ctx.rotate(b["a"])
            if self.p["glow"] > 0 and len(self.balls) < 80:
                ctx.rectangle(-s * 0.9, -s * 0.9, s * 1.8, s * 1.8)
                ctx.set_source_rgba(*c, 0.25 * self.p["glow"])
                ctx.fill()
            ctx.rectangle(-s / 2, -s / 2, s, s)
            ctx.set_source_rgb(*c)
            ctx.fill()
            ctx.rectangle(-s / 2, -s / 2, s, s * 0.35)
            ctx.set_source_rgba(1, 1, 1, 0.3)
            ctx.fill()
            ctx.restore()

    def info(self):
        return f"Кубиков: {len(self.balls)}"


class Crusher(Base):
    ID = "crusher"
    NAME = "Жернова-размножители"
    DESC = ("Изогнутые ковши и прямые лопасти крутятся навстречу друг другу. Шарик попался между ними — "
            "его раздавило, и вылетает горсть новых, уже другого цвета")
    PARAMS = [
        P("arena", "Размер круга", "int", 285, 180, 295, 5),
        P("rotor", "Размер жерновов", "float", 0.5, 0.3, 0.7, 0.01),
        P("scoops", "Ковшей", "int", 4, 2, 6),
        P("blades", "Лопастей", "int", 3, 1, 5),
        P("rot", "Скорость вращения, °/с", "int", 38, 10, 160, 1),
        P("mult", "Новых шариков из одного", "int", 5, 2, 8),
        P("max", "Максимум шариков", "int", 260, 20, 500, 10),
        P("ball", "Размер шарика", "float", 7.5, 4, 14, 0.5),
        P("grav", "Гравитация", "int", 420, 0, 1500, 10),
        P("speed", "Скорость отскока", "int", 260, 80, 700, 10),
        P("fill", "За сколько секунд станет максимум", "int", 35, 10, 120, 1),
    ]
    VIVID = [(1, .12, .3), (.1, .4, 1), (1, .8, .1), (.1, .85, .3), (1, .45, .05), (.5, .15, .95), (.1, .85, .75)]

    def cap(self):
        """Сколько шариков можно сейчас: быстро до первой горсти, дальше плавно до максимума к концу ролика."""
        x = min(1.0, (self.t - self.t0) / max(1.0, (self.dur or self.p["fill"]) * 0.9))
        return max(1 + int(self.p["mult"]), min(self.p["max"], int(round(self.p["max"] ** (x ** 0.8)))))

    def reset(self):
        self.dirn = self.rng.choice((-1, 1))
        self.th = self.rng.random() * TAU   # ковши
        self.bl = self.rng.random() * TAU   # лопасти
        self.flashes = []
        self.full_at = None
        self.t0 = self.t
        self.last = self.t
        self.balls.append(self.new_ball(x=self.C[0] - self.dirn * 40 * self.k, y=self.C[1] - 200 * self.k, speed=40,
                                        angle=math.pi / 2, c=0))

    def ball_rgb(self, b):
        cols = [c for c in self.VIVID if not (self.p.get("palette") == "chroma" and c[1] > .8 and c[0] < .5)]
        return cols[int(b["c"]) % len(cols)]

    def geo(self):
        """Ковши — полукруги от оси: (центр, радиус, угол начала); лопасти — концы отрезков от оси."""
        p, C = self.p, self.C
        L = p["arena"] * self.k * p["rotor"]
        r = L / 2
        sc = []
        for i in range(int(p["scoops"])):
            a = self.th + i * TAU / int(p["scoops"])
            a0 = a + math.pi if self.dirn > 0 else a
            sc.append((C[0] + math.cos(a) * r, C[1] + math.sin(a) * r, r, a0))
        bl = [(C[0] + math.cos(self.bl + i * TAU / int(p["blades"])) * L,
               C[1] + math.sin(self.bl + i * TAU / int(p["blades"])) * L) for i in range(int(p["blades"]))]
        return L, sc, bl

    def tension_targets(self):
        _L, sc, bl = self.geo()
        return [((cx + x) / 2, (cy + y) / 2, "spike") for cx, cy, _r, _a in sc for x, y in bl
                if math.hypot(cx - x, cy - y) < _r * 1.3]

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        w = math.radians(p["rot"]) * self.dirn
        self.th += w * dt
        self.bl -= w * 0.75 * dt
        L, sc, bl = self.geo()
        R, TH = p["arena"] * k, 6.5 * k
        room = self.cap() - len(self.balls)
        stale = self.t - self.last > 7  # давно никого не раздавило — ближайший к жерновам подтягивается
        new, dead = [], set()
        for b in self.balls:
            self.move(b, dt)
            if self.inside_circle(b, C[0], C[1], R - 2 * k, jitter=60):
                if len(self.balls) < 12:
                    self.ping()
            dx, dy = b["x"] - C[0], b["y"] - C[1]
            dc = math.hypot(dx, dy) or 1
            if stale and dc > L * 0.6:
                b["vx"] -= dx / dc * 900 * k * dt
                b["vy"] -= dy / dc * 900 * k * dt
            if b.get("gh", 0) > 0:  # только что из жерновов — пролетает сквозь них
                b["gh"] -= dt
                continue
            if dc > L + b["r"] + TH:
                continue
            hs = hb = False
            for cx, cy, r, a0 in sc:
                ex, ey = b["x"] - cx, b["y"] - cy
                d = math.hypot(ex, ey) or 1
                gap = abs(d - r) - TH / 2 - b["r"]
                if gap > 2 * k or (math.atan2(ey, ex) - a0) % TAU > math.pi:
                    continue
                hs = True
                if gap > 0:
                    continue
                side = 1 if d > r else -1
                ux, uy = ex / d, ey / d
                kk = r + side * (TH / 2 + b["r"])
                b["x"], b["y"] = cx + ux * kk, cy + uy * kk
                self.shove(b, side * ux, side * uy, w)
            for x, y in bl:
                u = max(0.0, min(1.0, ((b["x"] - C[0]) * (x - C[0]) + (b["y"] - C[1]) * (y - C[1])) / (L * L)))
                qx, qy = C[0] + (x - C[0]) * u, C[1] + (y - C[1]) * u
                ex, ey = b["x"] - qx, b["y"] - qy
                d = math.hypot(ex, ey) or 1
                gap = d - TH / 2 - b["r"]
                if gap > 2 * k:
                    continue
                hb = True
                if gap <= 0:
                    kk = TH / 2 + b["r"]
                    b["x"], b["y"] = qx + ex / d * kk, qy + ey / d * kk
                    self.shove(b, ex / d, ey / d, -w * 0.75)
            if hs and hb and b["cd"] <= 0:  # зажало с двух сторон
                self.last = self.t
                a = math.atan2(b["y"] - C[1], b["x"] - C[0])
                n = min(int(p["mult"]), 1 + max(0, room - len(new)))
                rgb = self.ball_rgb(b)
                self.burst(b["x"], b["y"], rgb, 14, 260)
                self.flashes.append([b["x"], b["y"], self.t, rgb])
                if n < 2:  # уже максимум — просто проскакивает, меняя цвет
                    b["c"] = int(b["c"]) + 1
                    b["gh"], b["cd"] = 0.6, 2.0
                    b["vx"], b["vy"] = math.cos(a) * 200 * k, math.sin(a) * 200 * k
                    continue
                dead.add(id(b))
                rr = min(L + 3 * b["r"], R - 4 * b["r"])
                for i in range(n):
                    off = (i - (n - 1) / 2) * 2.1 * b["r"] / rr
                    nb = self.new_ball(x=C[0] + math.cos(a + off) * rr, y=C[1] + math.sin(a + off) * rr,
                                       c=int(b["c"]) + 1, angle=a + off + self.rng.uniform(-0.3, 0.3),
                                       speed=self.rng.uniform(0.2, 0.7) * p["speed"])
                    nb["cd"] = 0.8
                    new.append(nb)
                self.flashes.append([C[0] + math.cos(a) * rr, C[1] + math.sin(a) * rr, self.t,
                                     self.ball_rgb({"c": int(b["c"]) + 1})])
                self.count += 1
                self.ping(idx=self.count)
        self.balls = [b for b in self.balls if id(b) not in dead] + new
        Traps.collide_balls(self)
        if len(self.balls) >= p["max"] * 0.98:
            if self.full_at is None:
                self.full_at = self.t
            if self.t - self.full_at > 4 and self.reset_at is None:
                self.reset_at = self.t + 1

    def shove(self, b, nx, ny, w):
        """Подвижная стенка: шарик отскакивает и получает её скорость."""
        self.reflect(b, -nx, -ny, rest=0.35, keep=False, jitter=0)
        vx, vy = -(b["y"] - self.C[1]) * w, (b["x"] - self.C[0]) * w
        push = vx * nx + vy * ny - (b["vx"] * nx + b["vy"] * ny)
        if push > 0:
            b["vx"] += nx * push
            b["vy"] += ny * push

    def keep_speed(self, b):
        s = math.hypot(b["vx"], b["vy"])
        mn = self.p["speed"] * self.k
        if s < mn:
            b["vx"] *= mn / (s or 1)
            b["vy"] *= mn / (s or 1)

    def bar(self, ctx, path, width, light):
        """Металлическая деталь: тёмный край, светлая середина, блик."""
        chroma = self.p.get("palette") == "chroma"
        base = self.col(0.5) if chroma else light
        for w_, f in ((width + 2.5 * self.k, 0.35), (width, 0.85), (width * 0.45, 1.15)):
            ctx.new_path()
            path(ctx)
            ctx.set_line_width(w_)
            ctx.set_line_cap(cairo.LINE_CAP_ROUND)
            ctx.set_source_rgb(*[min(1, c * (1 if chroma else f)) for c in base])
            ctx.stroke()

    def rings_fx(self, ctx):
        k = self.k
        self.flashes = [f for f in self.flashes if self.t - f[2] < 0.4][-60:]
        for x, y, t0, c in self.flashes:
            a = (self.t - t0) / 0.4
            ctx.new_path()
            ctx.arc(x, y, self.p["ball"] * k * (1.5 + 3 * a), 0, TAU)
            ctx.set_source_rgba(*c, 0.8 * (1 - a))
            ctx.set_line_width(2 * k)
            ctx.stroke()

    def hub(self, ctx, r):
        k = self.k
        for rr, c in ((r, .15), (r * 0.8, .92), (r * 0.4, .1), (r * 0.18, .9)):
            ctx.new_path()
            ctx.arc(self.C[0], self.C[1], rr * k, 0, TAU)
            ctx.set_source_rgb(c, c, c)
            ctx.fill()

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        L, sc, bl = self.geo()
        ctx.new_path()
        ctx.arc(C[0], C[1], p["arena"] * k, 0, TAU)
        ctx.set_source_rgb(*((0.93, 0.93, 0.94) if p.get("palette") != "chroma" else self.col(0.5)))
        ctx.set_line_width(4 * k)
        ctx.stroke()
        for x, y in bl:
            self.bar(ctx, lambda c, x=x, y=y: (c.move_to(*C), c.line_to(x, y)), 8 * k, (0.72, 0.76, 0.75))
        for cx, cy, r, a0 in sc:
            self.bar(ctx, lambda c, g=(cx, cy, r, a0): c.arc(g[0], g[1], g[2], g[3], g[3] + math.pi), 9 * k,
                     (0.58, 0.64, 0.74))
        self.hub(ctx, 9)
        self.rings_fx(ctx)

    def info(self):
        return f"Шариков: {len(self.balls)}"


class Sweeper(Crusher):
    ID = "sweeper"
    NAME = "Рычаг и спираль"
    DESC = ("Рычаг гонит шарики по узкому каналу вдоль стенки. В конце канала шип: каждый шарик разлетается "
            "на горсть новых. Когда круг забит — стенки лопаются, и всё разлетается")
    PARAMS = [
        P("arena", "Размер круга", "int", 280, 180, 295, 5),
        P("rot", "Скорость рычага, °/с", "int", 100, 20, 220, 1),
        P("mult", "Новых шариков из одного", "int", 7, 2, 12),
        P("max", "Максимум шариков", "int", 480, 30, 700, 10),
        P("ball", "Размер шарика", "float", 9, 6, 14, 0.5),
        P("grav", "Гравитация", "int", 160, 20, 1000, 10),
        P("speed", "Сила разлёта", "int", 170, 40, 600, 10),
        P("hue", "Как быстро меняются цвета", "float", 1.0, 0.2, 5, 0.1),
        P("boom", "Взрыв, когда круг забит", "bool", True),
        P("fill", "За сколько секунд круг заполнится", "int", 40, 10, 120, 1),
    ]
    A0, A1 = math.radians(186), math.radians(438)  # канал: от входа слева через верх до шипа внизу
    CURL = [(-.76, .47), (-.6, .575), (-.45, .61), (-.3, .585), (-.19, .52)]

    def reset(self):
        self.arm = math.radians(300)
        self.flashes = []
        self.t0 = self.last = self.t
        self.boomed = None
        self.born = 0
        R, Ri = self.radii()
        a = self.A0
        pts = [(math.cos(a) * Ri, math.sin(a) * Ri), (-Ri * .955, .3 * Ri)] + [(x * R, y * R) for x, y in self.CURL]
        lead = (math.cos(a + 0.35) * Ri, math.sin(a + 0.35) * Ri)  # чтобы завиток плавно выходил из дуги
        self.curl = self.smooth([(self.C[0] + x, self.C[1] + y) for x, y in [lead] + pts])[4:]
        self.balls.append(self.make(self.C[0], self.C[1] + 0.35 * R, 0, 0))

    @staticmethod
    def smooth(p):
        """Плавная кривая через точки (Кэтмелл — Ром)."""
        q = [p[0]] + p + [p[-1]]
        out = []
        for i in range(1, len(q) - 2):
            for j in range(4):
                t = j / 4
                out.append(tuple(0.5 * (2 * q[i][n] + (q[i + 1][n] - q[i - 1][n]) * t
                                        + (2 * q[i - 1][n] - 5 * q[i][n] + 4 * q[i + 1][n] - q[i + 2][n]) * t * t
                                        + (3 * q[i][n] - q[i - 1][n] - 3 * q[i + 1][n] + q[i + 2][n]) * t ** 3)
                                 for n in (0, 1)))
        return out + [p[-1]]

    def radii(self):
        R = self.p["arena"] * self.k
        return R, R - self.p["ball"] * self.k * 2.5

    def cap(self):
        if self.dur:  # взрыв — за несколько секунд до конца ролика
            fill = max(6.0, self.dur - 7)
        else:
            fill = self.p["fill"]
        x = min(1.0, (self.t - self.t0) / fill)
        return max(1 + int(self.p["mult"]), min(self.p["max"], int(round(self.p["max"] ** (x ** 0.6)))))

    def make(self, x, y, vx, vy):
        b = self.new_ball(x=x, y=y, speed=0, angle=0, c=self.born)
        b["vx"], b["vy"], b["ch"] = vx, vy, False
        self.born += 1
        return b

    def ball_rgb(self, b):
        h = (b["c"] * 0.0045 * self.p["hue"]) % 1.0
        if self.p.get("palette") == "chroma":  # без зелёного — его вырежет хромакей
            h = (0.55 + h * 0.6) % 1.0
        return colorsys.hsv_to_rgb(h, 0.78, 0.97)

    def nose(self):
        R, Ri = self.radii()
        a, r = self.A1, (R + Ri) / 2
        return self.C[0] + math.cos(a) * r, self.C[1] + math.sin(a) * r

    def tension_targets(self):
        return [] if self.boomed else [(*self.nose(), "spike")]

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        w = math.radians(p["rot"])
        self.arm += w * dt
        if self.boomed is not None:
            if self.t - self.boomed > 3.5 and self.reset_at is None:
                self.reset_at = self.t
            return
        R, Ri = self.radii()
        TH = 9 * k
        ca, sa = math.cos(self.arm), math.sin(self.arm)
        room = self.cap() - len(self.balls)
        new, dead = [], set()
        A0, A1 = self.A0, self.A1
        drag = max(0.0, 1 - 0.35 * dt)
        cx0, cx1 = C[0] - R, C[0] - .12 * R
        cy0, cy1 = C[1] - .1 * R, C[1] + .7 * R
        for b in self.balls:
            self.move(b, dt)
            b["vx"] *= drag
            b["vy"] *= drag
            r = b["r"]
            # рычаг: толкает только вперёд, по ходу вращения
            dx, dy = b["x"] - C[0], b["y"] - C[1]
            along, side = dx * ca + dy * sa, -dx * sa + dy * ca
            if -r < along < R - 2 * k and abs(side) < TH / 2 + r:
                f = 1 if side >= -r * 0.3 else -1
                sh = f * (TH / 2 + r) - side
                b["x"] += -sa * sh
                b["y"] += ca * sh
                vn = -b["vx"] * sa + b["vy"] * ca
                want = w * max(0.0, along)
                if f > 0 and vn < want:
                    b["vx"] += -sa * (want - vn)
                    b["vy"] += ca * (want - vn)
                elif f < 0 and vn > 0:
                    b["vx"] -= -sa * vn
                    b["vy"] -= ca * vn
                dx, dy = b["x"] - C[0], b["y"] - C[1]
            d = math.hypot(dx, dy) or 1
            ux, uy = dx / d, dy / d
            a = math.atan2(uy, ux) % TAU
            if a < math.radians(120):
                a += TAU  # 120°…480°: непрерывно вдоль всего канала
            hi, lo = R - r - k, 0.0
            if b["ch"]:
                if a < A0:
                    b["ch"] = False  # скатился обратно ко входу
                else:
                    lo = Ri + r
                    vt = -b["vx"] * uy + b["vy"] * ux
                    lim = w * d * 1.02  # в канале не обгоняет рычаг
                    if vt > lim:
                        b["vx"] -= -uy * (vt - lim)
                        b["vy"] -= ux * (vt - lim)
                    if a > A1 - (r + 3 * k) / R:  # шип
                        dead.add(id(b))
                        self.pop(b, new, room)
                        continue
            elif a >= A0 and a < A1:
                if d > Ri and a < A0 + 0.25:
                    b["ch"] = True
                    lo = Ri + r
                elif d > Ri and a > A1 - 0.3:  # снизу упёрся в торец канала
                    a2 = A1 + (r + 2 * k) / R
                    b["x"], b["y"] = C[0] + math.cos(a2) * d, C[1] + math.sin(a2) * d
                    b["vx"] *= 0.3
                    ux, uy = math.cos(a2), math.sin(a2)
                else:
                    hi = Ri - r
            if d > hi or d < lo:
                t = hi if d > hi else lo
                b["x"], b["y"] = C[0] + ux * t, C[1] + uy * t
                vn = b["vx"] * ux + b["vy"] * uy
                if (vn > 0) == (d > hi):
                    b["vx"] -= 1.25 * vn * ux
                    b["vy"] -= 1.25 * vn * uy
            if not b["ch"] and cx0 < b["x"] < cx1 and cy0 < b["y"] < cy1:
                q = self.curl
                for i in range(len(q) - 1):
                    if abs(b["x"] - q[i][0]) < r + 40 * k and abs(b["y"] - q[i][1]) < r + 40 * k:
                        self.segment(b, *q[i], *q[i + 1], rest=0.2, keep=False, jitter=0)
        self.balls = [b for b in self.balls if id(b) not in dead] + new
        for _ in range(2 if len(self.balls) > 150 else 1):  # плотная куча: давим аккуратнее
            Traps.collide_balls(self)
        late = self.dur and self.t - self.t0 > self.dur - 3.2
        if p["boom"] and (late or (not self.dur and len(self.balls) >= p["max"] * 0.97)):
            self.boom()
        elif not p["boom"] and len(self.balls) >= p["max"] * 0.97 and self.reset_at is None and not self.dur:
            self.reset_at = self.t + 4

    def pop(self, b, new, room):
        """Шарик налетел на шип: вспышка и горсть новых внутри круга."""
        R, Ri = self.radii()
        k, r = self.k, b["r"]
        x, y = self.nose()
        rgb = self.ball_rgb({"c": self.born})
        self.burst(x, y, rgb, 6, 200)
        n = max(1, min(int(self.p["mult"]), 1 + room - len(new)))
        a = self.A1 - 0.24
        ax, ay = self.C[0] + math.cos(a) * (Ri - 3.4 * r), self.C[1] + math.sin(a) * (Ri - 3.4 * r)
        for i in range(n):
            q = self.rng.random() * TAU
            rr = r * (0 if i == 0 else 1.9)
            up = self.rng.uniform(0.4, 1.0) * self.p["speed"] * k
            new.append(self.make(ax + math.cos(q) * rr, ay + math.sin(q) * rr,
                                 -math.cos(a) * up * 0.5 + math.cos(q) * 30 * k, -math.sin(a) * up + math.sin(q) * 30 * k))
        self.flashes.append([ax, ay, self.t, rgb])
        self.count += 1
        self.last = self.t
        self.ping(idx=self.count)

    def boom(self):
        """Круг переполнен: стенки разлетаются осколками, шарики — во все стороны, за кадр."""
        C, k = self.C, self.k
        R, _Ri = self.radii()
        self.boomed = self.t
        self.break_fx(C[0], C[1], R, (1, 1, 1), "shards")
        self.break_fx(C[0], C[1], R * 0.9, (1, 1, 1), "shards")
        self.ghosts.append([C[0], C[1], R, 1.0, (1, 1, 1)])
        for b in self.balls:
            dx, dy = b["x"] - C[0], b["y"] - C[1]
            d = math.hypot(dx, dy) or 1
            v = (60 + 420 * d / R) * k * self.rng.uniform(0.7, 1.3)
            b["vx"], b["vy"] = dx / d * v, dy / d * v
            self.fly_away(b)
        self.balls = []

    def paint(self, ctx):
        k, C = self.k, self.C
        R, Ri = self.radii()
        chroma = self.p.get("palette") == "chroma"
        wall = self.col(0.5) if chroma else (0.95, 0.95, 0.96)
        if self.boomed is None:
            ctx.set_source_rgb(*wall)
            ctx.set_line_width(2.6 * k)
            ctx.set_line_cap(cairo.LINE_CAP_ROUND)
            ctx.set_line_join(cairo.LINE_JOIN_ROUND)
            ctx.new_path()
            ctx.arc(C[0], C[1], R, 0, TAU)
            ctx.stroke()
            ctx.new_path()
            for i, q in enumerate(reversed(self.curl)):
                (ctx.move_to if i == 0 else ctx.line_to)(*q)
            ctx.arc(C[0], C[1], Ri, self.A0, self.A1)
            nx, ny = self.nose()
            ctx.arc_negative(nx, ny, (R - Ri) / 2, self.A1 + math.pi, self.A1)
            ctx.stroke()
            # шип навстречу шарикам
            h = (R - Ri) * 0.42
            tx, ty = math.sin(self.A1), -math.cos(self.A1)
            ux, uy = math.cos(self.A1), math.sin(self.A1)
            ctx.new_path()
            ctx.move_to(nx + ux * h, ny + uy * h)
            ctx.line_to(nx + tx * h * 4, ny + ty * h * 4)
            ctx.line_to(nx - ux * h, ny - uy * h)
            ctx.close_path()
            ctx.set_source_rgb(*(wall if chroma else (0.62, 0.65, 0.7)))
            ctx.fill()
        e = (C[0] + math.cos(self.arm) * (R - 5 * k), C[1] + math.sin(self.arm) * (R - 5 * k))
        self.bar(ctx, lambda c: (c.move_to(*C), c.line_to(*e)), 9 * k, (0.6, 0.62, 0.66))
        ctx.set_source_rgb(0.25, 0.26, 0.29)
        for u in (0.55, 0.7, 0.85):
            ctx.new_path()
            ctx.arc(C[0] + (e[0] - C[0]) * u, C[1] + (e[1] - C[1]) * u, 1.6 * k, 0, TAU)
            ctx.fill()
        self.hub(ctx, 7)
        self.rings_fx(ctx)


class StarIris(Sweeper):
    ID = "star"
    NAME = "Звезда Давида"
    DESC = ("Шесть лучей закреплены на круге и складываются в шестиконечную звезду. Потом они закручиваются "
            "внутрь и сжимают шарики: вспышка — и каждый превращается в несколько новых")
    PARAMS = [
        P("arena", "Размер круга", "int", 280, 180, 290, 5),
        P("period", "Одно закручивание, с", "float", 2.8, 1.2, 8, 0.1),
        P("thick", "Толщина лучей", "float", 10, 4, 20, 0.5),
        P("mult", "Новых шариков из одного", "int", 6, 2, 10),
        P("max", "Максимум шариков", "int", 460, 30, 700, 10),
        P("ball", "Размер шарика", "float", 7.5, 4, 14, 0.5),
        P("speed", "Сила разлёта", "int", 330, 60, 900, 10),
        P("grav", "Гравитация", "int", 0, 0, 1500, 10),
        P("bounce", "Упругость отскока", "float", 0.95, 0.3, 1.0, 0.05),
        P("boom", "Взрыв, когда круг забит", "bool", True),
        P("fill", "За сколько секунд круг заполнится", "int", 35, 10, 120, 1),
    ]
    ball_rgb = Crusher.ball_rgb
    OPEN = math.pi / 6  # угол луча к радиусу, при котором шесть лучей дают ровную звезду

    def reset(self):
        self.flashes = []
        self.t0 = self.last = self.t
        self.boomed = None
        self.dirn = self.rng.choice((-1, 1))
        self.phi, self.dphi = self.OPEN, 0.0
        self.solid, self.ph, self.glow = True, 0.0, 0.0
        b = self.new_ball(x=self.C[0] - 60 * self.k, y=self.C[1] + 30 * self.k, c=0, speed=self.p["speed"] * 0.5)
        b["in"] = True
        self.balls.append(b)

    def tension_targets(self):
        return [(self.C[0], self.C[1], "spike")] if self.solid and self.boomed is None else []

    def arms(self):
        """Лучи: (шарнир x, y, направление x, y, нормаль наружу x, y) — координаты от центра круга."""
        R, s_, out = self.p["arena"] * self.k, self.dirn, []
        for i in range(6):
            a = math.pi / 2 + i * TAU / 6
            d, n = a + math.pi - s_ * self.phi, a + s_ * (math.pi / 2 - self.phi)
            out.append((math.cos(a) * R, math.sin(a) * R, math.cos(d), math.sin(d), math.cos(n), math.sin(n)))
        return out

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        self.glow = max(0.0, self.glow - dt * 2.5)
        if self.boomed is not None:
            if self.t - self.boomed > 3.5 and self.reset_at is None:
                self.reset_at = self.t
            return
        T1, T2 = p["period"] * 0.68, p["period"] * 0.32
        old = self.phi
        if self.solid:
            inn = [b for b in self.balls if b.get("in")]
            self.ph += dt / T1
            x = min(1.0, max(0.0, self.ph - 0.12) / 0.88)  # миг стоит ровной звездой, потом закручивается
            self.phi = self.OPEN + (0.02 - self.OPEN) * x * x * (3 - 2 * x)
            if self.ph >= 1:  # всегда до самого конца: шарики лучи не останавливают
                if inn:
                    self.crush(inn)
                else:
                    self.release()
        else:
            self.ph += dt / T2
            x = min(1.0, self.ph)
            self.phi = self.p0 + (self.OPEN - self.p0) * (1 - (1 - x) ** 2)
            if self.ph >= 1:  # снова звезда: лучи твёрдые, всё, что в середине, поймано
                self.solid, self.ph = True, 0.0
                h, ar = R * math.sin(self.phi), self.arms()
                for b in self.balls:
                    dx, dy = b["x"] - C[0], b["y"] - C[1]
                    b["in"] = all(dx * a[4] + dy * a[5] < h for a in ar)
        self.dphi = (self.phi - old) / dt if dt else 0.0
        ar, h, L = self.arms(), R * math.sin(self.phi), R * math.sqrt(3)
        th = p["thick"] * k / 2
        top, el = 1300 * k, float(p["bounce"])
        for b in self.balls:
            self.move(b, dt)  # только инерция и гравитация: ничего никуда не притягивает
            r = b["r"]
            if self.solid:
                for px, py, ux, uy, nx, ny in ar:
                    dx, dy = b["x"] - C[0], b["y"] - C[1]
                    q = dx * nx + dy * ny - h
                    if b.get("in"):
                        sgn, u = -1, R  # пойман: сжимается вместе с шестиугольником, в конце — почти в точку
                        lim = max(0.0, h - th - r)
                        if q + h <= lim:
                            continue
                        b["x"] -= nx * (q + h - lim)
                        b["y"] -= ny * (q + h - lim)
                        q = -th - r
                    else:
                        if abs(q) > th + r:
                            continue
                        u = (dx - px) * ux + (dy - py) * uy
                        if u < 0 or u > L:
                            continue
                        sgn = 1 if q > 0 else -1
                    sh = sgn * (th + r) - q
                    b["x"] += nx * sh
                    b["y"] += ny * sh
                    wall = self.dphi * u  # скорость луча в этой точке: вращается вокруг шарнира
                    vn = b["vx"] * nx + b["vy"] * ny
                    if (vn - wall) * sgn < 0:
                        # отскок от движущейся стенки: относительная скорость меняет знак
                        b["vx"] += nx * (wall - vn) * (1 + el)
                        b["vy"] += ny * (wall - vn) * (1 + el)
            self.inside_circle(b, C[0], C[1], R - 2 * k, keep=False, jitter=0, rest=el)
            sp = math.hypot(b["vx"], b["vy"])
            if sp > top:
                b["vx"] *= top / sp
                b["vy"] *= top / sp
        for _ in range(2 if len(self.balls) > 150 else 1):
            Traps.collide_balls(self)
        if self.solid:  # шарики расталкивают друг друга, но не лучи
            lim = max(0.0, h - th - p["ball"] * k)
            for b in self.balls:
                if b.get("in"):
                    for a in ar + ar:
                        q = (b["x"] - C[0]) * a[4] + (b["y"] - C[1]) * a[5] - lim
                        if q > 0:
                            b["x"] -= a[4] * q
                            b["y"] -= a[5] * q
        full = len(self.balls) >= p["max"] * 0.97
        late = self.dur and self.t - self.t0 > self.dur - 3.2
        if p["boom"] and (late or (not self.dur and full)):
            self.boom()
        elif not p["boom"] and full and not self.dur and self.reset_at is None:
            self.reset_at = self.t + 4

    def release(self):
        self.solid, self.ph, self.p0 = False, 0.0, self.phi
        for b in self.balls:
            b["in"] = False

    def crush(self, inn):
        """Скрутило до конца: вспышка в центре, каждый шарик — в горсть новых, шестью кучками между шарнирами."""
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        self.last = self.t
        self.glow = 1.0
        room = max(0, self.cap() - len(self.balls))
        total = min(len(inn) * int(p["mult"]), len(inn) + room)
        c = max(int(b["c"]) for b in inn) + 1
        ids = {id(b) for b in inn}
        self.balls = [b for b in self.balls if id(b) not in ids]
        rgb = self.ball_rgb({"c": c - 1})
        self.burst(C[0], C[1], rgb, 40, 420)
        self.ghosts.append([C[0], C[1], 0.05 * R, 0.9, rgb])
        r = p["ball"] * k
        for i in range(total):
            a = (i % 6) * TAU / 6
            j = i // 6  # спиралью вокруг центра кучки
            q, rr = j * 2.39996, 1.9 * r * math.sqrt(j)
            x = C[0] + math.cos(a) * R * 0.6 + math.cos(q + a) * rr
            y = C[1] + math.sin(a) * R * 0.6 + math.sin(q + a) * rr
            # взрывом отбрасывает от центра; к середине вернутся сами, отскочив от круга
            b = self.new_ball(x=x, y=y, c=c, angle=math.atan2(y - C[1], x - C[0]) + self.rng.uniform(-0.12, 0.12),
                              speed=p["speed"] * self.rng.uniform(0.75, 1.25))
            b["in"] = False
            self.balls.append(b)
        self.count += 1
        self.ping(idx=self.count)
        self.release()

    def paint(self, ctx):
        k, C = self.k, self.C
        R = self.p["arena"] * k
        chroma = self.p.get("palette") == "chroma"
        if self.boomed is None:
            ctx.new_path()
            ctx.arc(C[0], C[1], R, 0, TAU)
            ctx.set_source_rgb(*(self.col(0.5) if chroma else (0.95, 0.95, 0.96)))
            ctx.set_line_width(3 * k)
            ctx.stroke()
        if self.glow > 0 and not chroma:
            g = cairo.RadialGradient(C[0], C[1], 0, C[0], C[1], R * 0.5)
            g.add_color_stop_rgba(0, 1, 1, 0.9, 0.55 * self.glow)
            g.add_color_stop_rgba(1, 1, 1, 0.9, 0)
            ctx.new_path()
            ctx.arc(C[0], C[1], R * 0.5, 0, TAU)
            ctx.set_source(g)
            ctx.fill()
        f = 1.0 if self.solid or chroma else 0.42  # раскрывается — тусклая, шарики проходят насквозь
        metal = tuple(c * f for c in (0.66, 0.68, 0.73))
        L = R * math.sqrt(3)
        ar = [(C[0] + a[0], C[1] + a[1], a[2], a[3]) for a in self.arms()]

        def arm(a, u0, u1):
            self.bar(ctx, lambda c: (c.move_to(a[0] + a[2] * u0, a[1] + a[3] * u0),
                                     c.line_to(a[0] + a[2] * u1, a[1] + a[3] * u1)), self.p["thick"] * k, metal)
        for a in ar:
            arm(a, 0, L)
        arm(ar[0], 0, L * 0.5)  # чтобы лучи лежали по кругу внахлёст: первый — тоже поверх последнего
        for i, a in enumerate(ar):  # шарниры-шестерёнки на круге
            ctx.save()
            ctx.translate(a[0], a[1])
            ctx.rotate(self.phi * 6 * self.dirn)
            ctx.new_path()
            for j in range(16):
                rr = (11 if j % 4 in (0, 1) else 8) * k
                q = j * TAU / 16
                (ctx.move_to if j == 0 else ctx.line_to)(math.cos(q) * rr, math.sin(q) * rr)
            ctx.close_path()
            ctx.set_source_rgb(*(self.col(0.5) if chroma else (0.86, 0.87, 0.9)))
            ctx.fill()
            ctx.new_path()
            ctx.arc(0, 0, 3 * k, 0, TAU)
            ctx.set_source_rgb(0.15, 0.15, 0.17)
            ctx.fill()
            ctx.restore()


class Layers(Base):
    ID = "layers"
    NAME = "Кольца-слои"
    DESC = ("Колечко скачет по кругу и с каждым ударом растёт. Заполнило весь круг — прилипло цветным слоем к стенке, "
            "и внутри появляется новое. Так слой за слоем, пока в середине не останется места")
    PARAMS = [
        P("arena", "Размер круга", "int", 270, 180, 290, 5),
        P("layers", "Сколько слоёв", "int", 18, 5, 40, 1),
        P("core", "Сколько останется в середине", "float", 0.14, 0.05, 0.5, 0.01),
        P("line", "Толщина летящего колечка", "float", 0.5, 0.2, 1.0, 0.05),
        P("ball", "Начальный размер колечка", "float", 9, 4, 30, 1),
        P("speed", "Скорость колечка", "int", 380, 100, 1000, 10),
        P("grav", "Гравитация", "int", 200, 0, 1500, 10),
        P("fill", "За сколько секунд заполнится", "int", 40, 10, 120, 1),
    ]
    STOPS = [(1, .8, .22), (.97, .55, .18), (.93, .38, .3), (.8, .26, .47), (.56, .24, .6), (.27, .38, .78),
             (.08, .6, .62)]

    def reset(self):
        self.t0 = self.t
        self.done = []       # (внешний радиус, номер слоя, когда прилип)
        self.end = None
        self.fx_hit = []
        R = self.p["arena"] * self.k
        n = int(self.p["layers"])
        self.step_r = R * (1 - self.p["core"]) / n
        # время слоя — по размеру круга: чем меньше места, тем быстрее
        w = [R - i * self.step_r for i in range(n)]
        self.share = [x / sum(w) for x in w]
        self.spawn()

    def total(self):
        return max(4.0, self.dur - 1.8 if self.dur else float(self.p["fill"]))

    def room(self):
        return self.p["arena"] * self.k - len(self.done) * self.step_r

    def spawn(self):
        k = self.k
        R = self.room()
        b = self.new_ball(x=self.C[0] + self.rng.uniform(-.3, .3) * R, y=self.C[1] - self.rng.uniform(0, .3) * R, c=0,
                          angle=self.rng.uniform(0.15, 0.85) * math.pi)
        b["r"] = b["to"] = min(self.p["ball"] * k, R * 0.3)
        b["t"] = self.t
        self.balls = [b]
        self.until = self.t0 + self.total() * sum(self.share[:len(self.done) + 1])

    def layer_rgb(self, i):
        u = i / max(1, int(self.p["layers"]) - 1)
        st = self.STOPS[:-1] if self.p.get("palette") == "chroma" else self.STOPS
        if self.p.get("palette") not in ("rainbow", "chroma", None):  # своя палитра из настроек
            return self.col(u * 0.95)
        x = u * (len(st) - 1)
        j = min(len(st) - 2, int(x))
        return tuple(a + (b - a) * (x - j) for a, b in zip(st[j], st[j + 1]))

    def ball_rgb(self, b):
        return self.layer_rgb(len(self.done))

    def tension_targets(self):
        """Колечко почти заполнило круг — вот-вот прилипнет."""
        if not self.balls:
            return []
        b, R = self.balls[0], self.room()
        if b["r"] < R * 0.72:
            return []
        a = math.atan2(b["y"] - self.C[1], b["x"] - self.C[0])
        return [(self.C[0] + math.cos(a) * R, self.C[1] + math.sin(a) * R, "exit")]

    def update(self, dt):
        k, C = self.k, self.C
        if self.end is not None:
            if self.t - self.end > 2.5 and self.reset_at is None and not self.dur:
                self.reset_at = self.t
            return
        b, R = self.balls[0], self.room()
        self.move(b, dt)
        b["r"] += (b["to"] - b["r"]) * min(1.0, dt * 16)  # растёт пружинисто, а не рывком
        if self.inside_circle(b, C[0], C[1], R, rest=1.0, jitter=50):
            a = math.atan2(b["y"] - C[1], b["x"] - C[0])
            left = max(0.02, self.until - self.t)
            gone = self.t - b["t"]
            b["t"] = self.t
            # с каждым ударом — столько, чтобы заполнить круг ровно к своему сроку
            b["to"] = min(R, b["to"] + max((R - b["to"]) * min(1.0, gone / left), 0.35 * k))
            self.ping()
            self.burst(C[0] + math.cos(a) * R, C[1] + math.sin(a) * R, self.ball_rgb(b), 5, 120)
        if b["r"] >= R - 1.2 * k or self.t > self.until + 0.4:
            i = len(self.done)
            self.done.append((R, i, self.t))
            self.burst(C[0], C[1], self.layer_rgb(i), 24, 320)
            self.count += 1
            self.ping(idx=self.count)
            if len(self.done) >= int(self.p["layers"]):  # места больше нет — финал
                self.end = self.t
                self.balls = []
                self.ghosts.append([C[0], C[1], self.room(), 1.0, self.layer_rgb(i)])
                self.break_fx(C[0], C[1], self.p["arena"] * k, self.layer_rgb(0), "dots")
            else:
                self.spawn()

    def draw_balls(self, ctx):
        """Летит не шарик, а колечко — внутри пусто."""
        for b in self.balls:
            w = max(1.6 * self.k, min(self.step_r * self.p["line"], b["r"] * 0.6))
            c = self.ball_rgb(b)
            for lw, al in ((w + 2 * self.k, 0.55), (w, 1.0)):
                ctx.new_path()
                ctx.arc(b["x"], b["y"], max(0.5, b["r"] - w / 2), 0, TAU)
                ctx.set_source_rgba(*((.08, .06, .1) if al < 1 else c), al)
                ctx.set_line_width(lw)
                ctx.stroke()

    def paint(self, ctx):
        k, C = self.k, self.C
        R = self.p["arena"] * k
        chroma = self.p.get("palette") == "chroma"
        for r, i, t in self.done:
            age = min(1.0, (self.t - t) / 0.35)
            w = self.step_r
            c = self.layer_rgb(i)
            if age < 1:  # только что прилип — вспыхивает
                c = tuple(x + (1 - x) * 0.7 * (1 - age) for x in c)
            ctx.new_path()
            ctx.arc(C[0], C[1], r - w / 2, 0, TAU)
            ctx.set_source_rgb(*c)
            ctx.set_line_width(w + 0.5 * k)
            ctx.stroke()
            ctx.new_path()
            ctx.arc(C[0], C[1], r, 0, TAU)
            ctx.set_source_rgba(.1, .06, .08, .55)
            ctx.set_line_width(1.1 * k)
            ctx.stroke()
        ctx.new_path()
        ctx.arc(C[0], C[1], R + 1 * k, 0, TAU)
        ctx.set_source_rgb(*(self.col(0.5) if chroma else (0.62, 0.6, 0.55)))
        ctx.set_line_width(2 * k)
        ctx.stroke()
        if self.end is not None:
            pulse = 0.5 + 0.5 * math.sin((self.t - self.end) * 6)
            ctx.new_path()
            ctx.arc(C[0], C[1], self.room() * (0.55 + 0.3 * pulse), 0, TAU)
            ctx.set_source_rgba(*self.layer_rgb(len(self.done) - 1), 0.9)
            ctx.fill()

    def info(self):
        return f"Слоёв: {len(self.done)} из {int(self.p['layers'])}"


class Spikes(Base):
    ID = "spikes"
    NAME = "Шахта с шипами"
    DESC = "Фигуры падают между шипами; вылетела через выход — сверху две новые"
    PARAMS = [
        P("width", "Ширина шахты", "int", 300, 160, 440, 5),
        P("length", "Длина шахты", "int", 470, 280, 560, 5),
        P("teeth", "Шипов на стене", "int", 5, 2, 10),
        P("depth", "Глубина шипов", "int", 45, 10, 90),
        P("hole", "Ширина выхода", "int", 60, 30, 140),
        P("figure", "Фигуры", "select", "triangle",
          options=[["triangle", "Треугольники"], ["square", "Квадраты"], ["circle", "Кружки"], ["star", "Звёзды"],
                   ["mix", "Вперемешку"]]),
        P("ball", "Размер фигур", "float", 11, 5, 26, 0.5),
        P("spawn", "Сколько новых за вылет", "int", 2, 1, 4),
        P("max", "Максимум фигур", "int", 60, 5, 250, 5),
        P("bounce", "Упругость", "float", 0.75, 0.3, 1.0, 0.05),
        P("grav", "Гравитация", "int", 700, 100, 2000, 10),
        P("speed", "Начальный толчок", "int", 250, 0, 700, 10),
    ]

    FIGS = ["triangle", "square", "circle", "star"]

    def tension_targets(self):
        left, right, top, yexit, hole = self.g
        out = [(x, y, "spike") for pts in (left, right) for x, y in pts[1:-1:2]]
        return out + [(left[-1][0], left[-1][1], "exit"), (right[-1][0], right[-1][1], "exit")]

    def geo(self):
        p, k, C = self.p, self.k, self.C
        w, L, n, dep = p["width"] * k, p["length"] * k, int(p["teeth"]), p["depth"] * k
        hole = min(max(p["hole"], p["ball"] * 3) * k, w * 0.8)
        top = C[1] - L / 2
        fh = min(90 * k, L * 0.25)
        body = L - fh
        h = body / n
        x0, x1 = C[0] - w / 2, C[0] + w / 2
        left = [(x0, top)]
        right = [(x1, top)]
        for i in range(n):
            left += [(x0 + dep, top + h * (i + 0.5)), (x0, top + h * (i + 1))]
            right += [(x1 - dep, top + h * (i + 0.5)), (x1, top + h * (i + 1))]
        ybot = top + body
        left.append((C[0] - hole / 2, ybot + fh))
        right.append((C[0] + hole / 2, ybot + fh))
        return left, right, top, ybot + fh, hole

    def reset(self):
        self.g = self.geo()
        self.spawn_fig()

    def spawn_fig(self):
        p, k, C = self.p, self.k, self.C
        fig = p["figure"] if p["figure"] != "mix" else self.rng.choice(self.FIGS)
        b = self.new_ball(x=C[0] + (self.rng.random() - 0.5) * p["width"] * k * 0.35, y=self.g[2] + (p["ball"] + 6) * k,
                          angle=self.rng.uniform(0, math.pi), speed=p["speed"] * self.rng.uniform(0.5, 1))
        b["fig"] = fig
        b["va"] = self.rng.uniform(-4, 4)
        self.balls.append(b)

    def update(self, dt):
        p = self.p
        left, right, top, yexit, hole = self.g
        segs = [(left[i], left[i + 1]) for i in range(len(left) - 1)] + \
               [(right[i], right[i + 1]) for i in range(len(right) - 1)] + [((left[0]), (right[0]))]
        keep = []
        spawn = 0
        for b in self.balls:
            self.move(b, dt)
            for (ax, ay), (bx, by) in segs:
                if self.segment(b, ax, ay, bx, by, rest=p["bounce"], keep=False, jitter=20):
                    b["va"] = self.rng.uniform(-6, 6)
                    if abs(b["vx"]) + abs(b["vy"]) > 150 * self.k:
                        self.ping()
            if b["y"] - b["r"] > yexit:
                self.count += 1
                self.fly_away(b)  # не лопается — падает дальше за кадр
                self.events.append((self.t, 1568))
                spawn += int(p["spawn"])
                continue
            keep.append(b)
        self.balls = keep
        for _ in range(spawn):
            if len(self.balls) < p["max"]:
                self.spawn_fig()
        if not self.balls:
            self.spawn_fig()

    def paint(self, ctx):
        k = self.k
        left, right, top, yexit, hole = self.g
        for pts in (left, right):
            ctx.new_path()
            for x, y in pts:
                ctx.line_to(x, y)
            self.stroke_glow(ctx, self.col(0.15), 4 * k)
        ctx.set_source_rgb(0.25, 0.95, 0.45)
        ctx.rectangle(self.C[0] - hole / 2, yexit - 3 * k, hole, 7 * k)
        ctx.fill()

    def draw_ball_shape(self, ctx, b, c):
        fig, r = b.get("fig", "circle"), b["r"]
        ctx.save()
        ctx.translate(b["x"], b["y"])
        ctx.rotate(b["a"])
        ctx.new_path()
        if fig == "triangle":
            for i in range(3):
                a = i * TAU / 3 - math.pi / 2
                ctx.line_to(math.cos(a) * r * 1.25, math.sin(a) * r * 1.25)
            ctx.close_path()
        elif fig == "square":
            ctx.rectangle(-r * 0.9, -r * 0.9, r * 1.8, r * 1.8)
        elif fig == "star":
            for i in range(10):
                a = i * TAU / 10 - math.pi / 2
                rr = r * (1.3 if i % 2 == 0 else 0.55)
                ctx.line_to(math.cos(a) * rr, math.sin(a) * rr)
            ctx.close_path()
        else:
            ctx.arc(0, 0, r, 0, TAU)
        ctx.restore()
        ctx.set_source_rgb(*c)
        ctx.fill()

    def ball_rgb(self, b):
        if self.p["ball_color"] == "white":
            return self.col(b["c"])
        return super().ball_rgb(b)

    def info(self):
        return f"Фигур: {len(self.balls)}"


class Plinko(Base):
    ID = "plinko"
    NAME = "Множители x1–x4"
    DESC = "Шарики падают сквозь гвоздики в лунки ×N — каждая лунка выпускает столько же новых сверху"
    PARAMS = [
        P("width", "Ширина поля", "int", 420, 260, 520, 5),
        P("rows", "Рядов гвоздиков", "int", 9, 4, 16),
        P("peg", "Размер гвоздиков", "float", 5, 2, 10, 0.5),
        P("bins", "Лунок", "int", 7, 3, 11),
        P("mult", "Множители", "select", "edges",
          options=[["edges", "×4 по краям, ×1 в центре"], ["center", "×4 в центре, ×0 по краям"],
                   ["random", "Случайные ×0…×4"]]),
        P("max", "Максимум шариков", "int", 150, 10, 400, 5),
        P("ball", "Размер шарика", "float", 7, 3, 14, 0.5),
        P("bounce", "Упругость", "float", 0.55, 0.2, 0.95, 0.05),
        P("grav", "Гравитация", "int", 900, 200, 2000, 10),
        P("speed", "Начальная скорость", "int", 120, 0, 500, 10),
    ]

    def reset(self):
        p, k, C = self.p, self.k, self.C
        self.wB = p["width"] * k
        self.x0, self.x1 = C[0] - self.wB / 2, C[0] + self.wB / 2
        self.top = C[1] - 270 * k
        self.binh = 70 * k
        self.bottom = C[1] + 280 * k
        nb = int(p["bins"])
        m = p["mult"]
        mid = (nb - 1) / 2
        if m == "edges":
            self.mults = [min(4, 1 + round(abs(i - mid) / max(1, mid) * 3)) for i in range(nb)]
        elif m == "center":
            self.mults = [max(0, 4 - round(abs(i - mid) / max(1, mid) * 4)) for i in range(nb)]
        else:
            self.mults = [self.rng.randint(0, 4) for _ in range(nb)]
        rows = int(p["rows"])
        self.py0 = self.top + 70 * k
        self.dy = (self.bottom - self.binh - 30 * k - self.py0) / max(1, rows - 1)
        need = (p["ball"] * 2 + p["peg"] * 2 + 8) * k  # просвет между гвоздиками больше шарика
        dxmin = max(need, 2 * math.sqrt(max(0.0, need * need - self.dy * self.dy)))
        self.cols = max(2, int(self.wB / dxmin))
        self.dx = self.wB / self.cols
        self.pegs = {}
        for j in range(rows):
            off = 0.5 if j % 2 else 0.0
            for i in range(self.cols + 1):
                x = self.x0 + (i + off) * self.dx
                if self.x0 + 4 * k < x < self.x1 - 4 * k:
                    self.pegs[(j, i)] = (x, self.py0 + j * self.dy)
        self.lit = {}
        self.balls.append(self.drop())

    def tension_targets(self):
        """Шарик над лучшей лузой (×max) — заветно, над лузой ×0 — опасно."""
        nb = len(self.mults)
        bw = self.wB / nb
        hi, lo = max(self.mults), min(self.mults)
        y = self.bottom - self.binh
        out = []
        for q, m in enumerate(self.mults):
            if m == hi and hi > lo:
                out.append((self.x0 + (q + 0.5) * bw, y, "exit"))
            elif m == 0:
                out.append((self.x0 + (q + 0.5) * bw, y, "spike"))
        return out

    def drop(self):
        p, k = self.p, self.k
        b = self.new_ball(x=self.C[0] + self.rng.uniform(-0.15, 0.15) * self.wB, y=self.top + 20 * k,
                          angle=self.rng.uniform(0.2, math.pi - 0.2), speed=p["speed"])
        return b

    def update(self, dt):
        p, k = self.p, self.k
        nb = len(self.mults)
        bw = self.wB / nb
        ybin = self.bottom - self.binh
        rest = p["bounce"]
        add = 0
        keep = []
        for b in self.balls:
            self.move(b, dt)
            j = round((b["y"] - self.py0) / self.dy)
            for jj in (j - 1, j, j + 1):
                off = 0.5 if jj % 2 else 0.0
                i = round((b["x"] - self.x0) / self.dx - off)
                for ii in (i - 1, i, i + 1):
                    pg = self.pegs.get((jj, ii))
                    if pg and self.outside_circle(b, pg[0], pg[1], p["peg"] * k, rest=rest, keep=False, jitter=40):
                        self.lit[(jj, ii)] = self.t
                        if abs(b["vy"]) > 120 * k:
                            self.ping(idx=jj)
            if abs(b["vx"]) + abs(b["vy"]) < 40 * k:  # не даём замереть на макушке гвоздика
                b["vx"] += self.rng.choice((-1, 1)) * 60 * k
            if b["x"] < self.x0 + b["r"]:
                b["x"], b["vx"] = self.x0 + b["r"], abs(b["vx"]) * rest
            if b["x"] > self.x1 - b["r"]:
                b["x"], b["vx"] = self.x1 - b["r"], -abs(b["vx"]) * rest
            if b["y"] > ybin:
                for q in range(1, nb):
                    self.segment(b, self.x0 + q * bw, ybin, self.x0 + q * bw, self.bottom, rest=rest, keep=False,
                                 jitter=0)
            if b["y"] + b["r"] > self.bottom - 4 * k:
                q = max(0, min(nb - 1, int((b["x"] - self.x0) / bw)))
                n = self.mults[q]
                self.count += 1
                self.burst(b["x"], self.bottom - 6 * k, self.col(q / nb), 6, 120)
                self.events.append((self.t, SCALES["penta"][min(8, n * 2)]))
                add += n
                continue
            keep.append(b)
        self.balls = keep
        for _ in range(add):
            if len(self.balls) < p["max"]:
                self.balls.append(self.drop())
        if not self.balls:
            if self.reset_at is None:
                self.reset_at = self.t + 1.5

    def paint(self, ctx):
        p, k = self.p, self.k
        for key, (x, y) in self.pegs.items():
            lit = self.t - self.lit.get(key, -9) < 0.25
            ctx.set_source_rgb(*(self.col(key[0] / 12) if lit else (0.75, 0.75, 0.85)))
            ctx.new_path()
            ctx.arc(x, y, p["peg"] * k * (1.4 if lit else 1), 0, TAU)
            ctx.fill()
        nb = len(self.mults)
        bw = self.wB / nb
        ybin = self.bottom - self.binh
        fsz = min(26 * k, bw * 0.45)
        for q, m in enumerate(self.mults):
            c = self.col(q / nb)
            ctx.set_source_rgba(*c, 0.25)
            ctx.rectangle(self.x0 + q * bw + 2 * k, ybin, bw - 4 * k, self.binh)
            ctx.fill()
            ctx.new_path()
            fonts.draw(ctx, f"×{m}", self.x0 + q * bw + bw / 2, self.bottom - 12 * k, fsz, c)
        ctx.new_path()
        for q in range(nb + 1):
            ctx.move_to(self.x0 + q * bw, ybin)
            ctx.line_to(self.x0 + q * bw, self.bottom)
        ctx.move_to(self.x0, self.bottom)
        ctx.line_to(self.x1, self.bottom)
        ctx.move_to(self.x0, self.top)
        ctx.line_to(self.x0, ybin)
        ctx.move_to(self.x1, self.top)
        ctx.line_to(self.x1, ybin)
        self.stroke_glow(ctx, self.col(0.6), 3 * k)

    def ball_rgb(self, b):
        if self.p["ball_color"] == "white" and len(self.balls) > 20:
            return self.col(b["c"])
        return super().ball_rgb(b)

    def info(self):
        return f"Шариков: {len(self.balls)}"


class Pendulum(Base):
    ID = "pendulum"
    DRAMA = False
    NAME = "Маятниковая волна"
    DESC = "Шарики качаются по дугам с чуть разной скоростью и складываются в волны и узоры"
    PARAMS = [
        P("n", "Шариков", "int", 15, 5, 36),
        P("cycle", "Полный цикл, сек", "int", 45, 15, 120),
        P("base", "Колебаний у первого", "int", 20, 5, 40),
        P("amp", "Размах, °", "int", 120, 20, 175),
        P("layout", "Вид", "select", "arcs",
          options=[["arcs", "Дуги (полукруги)"], ["circle", "Полные круги"], ["line", "Классика: нити сверху"]]),
        P("rmin", "Внутренний радиус", "int", 50, 20, 150),
        P("rmax", "Внешний радиус", "int", 280, 160, 290),
        P("lanes", "Рисовать дорожки", "bool", True),
        P("ball", "Размер шарика", "float", 9, 3, 20, 0.5),
    ]

    def reset(self):
        n = int(self.p["n"])
        self.balls = [self.new_ball(c=i / n) for i in range(n)]
        self.prev = [None] * n

    def pos(self, i):
        p, k, C = self.p, self.k, self.C
        n = len(self.balls)
        w = TAU * (p["base"] + i) / p["cycle"]
        r = (p["rmin"] + (p["rmax"] - p["rmin"]) * i / max(1, n - 1)) * k
        if p["layout"] == "circle":
            th = w * self.t / 4 + math.pi / 2
            return C[0] + math.cos(th) * r, C[1] + math.sin(th) * r, math.sin(th * 2)
        th = math.radians(p["amp"]) / 2 * math.cos(w * self.t)
        if p["layout"] == "line":
            top = C[1] - 280 * k
            L = (p["rmin"] + (p["rmax"] - p["rmin"]) * (n - 1 - i) / max(1, n - 1)) * k * 1.9
            return C[0] + math.sin(th) * L, top + math.cos(th) * L, th
        return C[0] + math.sin(th) * r, self.arc_cy() + math.cos(th) * r, th

    def arc_cy(self):
        p, k = self.p, self.k
        a = math.radians(p["amp"]) / 2
        lo = math.cos(a) * p["rmin"] if a < math.pi / 2 else math.cos(a) * p["rmax"]
        return self.C[1] - (p["rmax"] + lo) / 2 * k  # вся фигура по центру по высоте

    def update(self, dt):
        for i, b in enumerate(self.balls):
            b["x"], b["y"], s = self.pos(i)
            pv = self.prev[i]
            if pv is not None and (pv < 0) != (s < 0):
                self.ping(idx=i)
                if self.p["glow"] > 0:
                    self.burst(b["x"], b["y"], self.col(b["c"]), 2, 60)
            self.prev[i] = s

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        n = len(self.balls)
        if not p["lanes"]:
            return
        ctx.set_line_width(2 * k)
        for i in range(n):
            r = (p["rmin"] + (p["rmax"] - p["rmin"]) * i / max(1, n - 1)) * k
            ctx.set_source_rgba(*self.col(i / n), 0.35)
            ctx.new_path()
            if p["layout"] == "circle":
                ctx.arc(C[0], C[1], r, 0, TAU)
            elif p["layout"] == "line":
                b = self.balls[i]
                ctx.move_to(C[0], C[1] - 280 * k)
                ctx.line_to(b["x"], b["y"])
            else:
                a = math.radians(p["amp"]) / 2
                ctx.arc(C[0], self.arc_cy(), r, math.pi / 2 - a, math.pi / 2 + a)
            ctx.stroke()

    def ball_rgb(self, b):
        if self.p["ball_color"] == "white":
            return self.col(b["c"])
        return super().ball_rgb(b)


class PaintWar(Base):
    ID = "paintwar"
    DRAMA = False
    NAME = "Битва красок"
    DESC = "Шарики-команды отбивают клетки и перекрашивают поле в свой цвет — кто захватит больше"
    PARAMS = [
        P("teams", "Команд", "select", "2", options=[["2", "Две"], ["3", "Три"], ["4", "Четыре"]]),
        P("grid", "Клеток по стороне", "int", 24, 8, 50),
        P("arena", "Размер поля", "int", 440, 280, 520, 5),
        P("per", "Шариков у команды", "int", 1, 1, 4),
        P("ball", "Размер шарика", "float", 9, 4, 20, 0.5),
        P("speed", "Скорость шарика", "int", 420, 150, 900, 10),
        P("round", "Скруглённые клетки", "bool", True),
        P("score", "Показывать счёт", "bool", True),
        P("pierce", "Прожигают насквозь", "bool", True),
    ]
    MAXB = 24

    def reset(self):
        p, k, C = self.p, self.k, self.C
        self.flash = {}
        n = int(p["grid"])
        self.n = n
        self.S = p["arena"] * k
        self.x0, self.y0 = C[0] - self.S / 2, C[1] - self.S / 2
        self.cs = self.S / n
        T = int(p["teams"])
        self.T = T
        self.cells = []
        for j in range(n):
            row = []
            for i in range(n):
                if T == 2:
                    t = 0 if i < n / 2 else 1
                elif T == 3:
                    a = (math.atan2(j - n / 2 + 0.5, i - n / 2 + 0.5) + math.pi) / TAU
                    t = int(a * 3) % 3
                else:
                    t = (0 if i < n / 2 else 1) + (0 if j < n / 2 else 2)
                row.append(t)
            self.cells.append(row)
        self.tc = [self.team_color(t) for t in range(T)]
        centers = {2: [(0.25, 0.5), (0.75, 0.5)], 3: [(0.3, 0.3), (0.75, 0.5), (0.3, 0.75)],
                   4: [(0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)]}[T]
        for t in range(T):
            for q in range(int(p["per"])):
                cx, cy = centers[t]
                b = self.new_ball(x=self.x0 + self.S * cx + q * 5, y=self.y0 + self.S * cy + q * 5)
                b["team"] = t
                self.balls.append(b)

    def team_color(self, t):
        pal = self.p["palette"]
        if pal == "custom" and self.T == 2:
            return [self.c1, self.c2][t]
        if pal in ("rainbow", "pastel"):
            return self.col(t / self.T + 0.05)
        # узкие палитры: берём их оттенок за основу и разносим команды по кругу цветов — чтобы различались
        import colorsys
        r, g, b = self.col(0.3)
        h, l, sat = colorsys.rgb_to_hls(r, g, b)
        return colorsys.hls_to_rgb((h + t / self.T) % 1, max(0.45, min(0.65, l)), max(0.7, sat))

    def cell_at(self, x, y):
        i, j = int((x - self.x0) / self.cs), int((y - self.y0) / self.cs)
        if 0 <= i < self.n and 0 <= j < self.n:
            return i, j
        return None

    def update(self, dt):
        pierce = self.p["pierce"]
        cs = self.cs
        for b in self.balls:
            self.move(b, dt, g=0)
            r = b["r"]
            if pierce:  # летит насквозь и перекрашивает (выжигает) всё под собой
                i0, i1 = int((b["x"] - r - self.x0) // cs), int((b["x"] + r - self.x0) // cs)
                j0, j1 = int((b["y"] - r - self.y0) // cs), int((b["y"] + r - self.y0) // cs)
                lim = (r + cs * 0.35) ** 2
                for j in range(max(0, j0), min(self.n, j1 + 1)):
                    for i in range(max(0, i0), min(self.n, i1 + 1)):
                        if self.cells[j][i] == b["team"]:
                            continue
                        ex = self.x0 + (i + 0.5) * cs - b["x"]
                        ey = self.y0 + (j + 0.5) * cs - b["y"]
                        if ex * ex + ey * ey < lim:
                            self.cells[j][i] = b["team"]
                            self.flash[(i, j)] = self.t
                            self.count += 1
                            self.ping(idx=b["team"] * 2 + (self.count % 2))
            for dx, dy in (() if pierce else ((1, 0), (-1, 0), (0, 1), (0, -1))):
                c = self.cell_at(b["x"] + dx * r, b["y"] + dy * r)
                if c and self.cells[c[1]][c[0]] != b["team"]:
                    self.cells[c[1]][c[0]] = b["team"]
                    self.count += 1
                    if dx and dx * b["vx"] > 0:
                        b["vx"] = -b["vx"]
                    if dy and dy * b["vy"] > 0:
                        b["vy"] = -b["vy"]
                    self.ping(idx=b["team"] * 2 + (self.count % 2))
            if b["x"] - r < self.x0:
                b["x"], b["vx"] = self.x0 + r, abs(b["vx"])
            if b["x"] + r > self.x0 + self.S:
                b["x"], b["vx"] = self.x0 + self.S - r, -abs(b["vx"])
            if b["y"] - r < self.y0:
                b["y"], b["vy"] = self.y0 + r, abs(b["vy"])
            if b["y"] + r > self.y0 + self.S:
                b["y"], b["vy"] = self.y0 + self.S - r, -abs(b["vy"])
            # чуть-чуть случайности, чтобы не застревали в одном ритме
            if self.rng.random() < (0.01 if pierce else 0.002):
                b["vx"] += (self.rng.random() - 0.5) * (120 if pierce else 40) * self.k
            self.keep_speed(b)

    def paint(self, ctx):
        cs = self.cs
        rnd = self.p["round"]
        for j, row in enumerate(self.cells):
            for i, t in enumerate(row):
                ctx.set_source_rgb(*self.tc[t])
                x, y = self.x0 + i * cs, self.y0 + j * cs
                if rnd:
                    ctx.new_path()
                    ctx.arc(x + cs / 2, y + cs / 2, cs * 0.46, 0, TAU)
                    ctx.fill()
                else:
                    ctx.rectangle(x + 0.5, y + 0.5, cs - 1, cs - 1)
                    ctx.fill()
        if self.flash and self.p["palette"] != "chroma":  # свежевыжженные клетки вспыхивают
            for (i, j), t0 in list(self.flash.items()):
                q = (self.t - t0) / 0.45
                if q >= 1:
                    del self.flash[(i, j)]
                    continue
                ctx.set_source_rgba(1, 0.95 - 0.4 * q, 0.7 - 0.6 * q, 0.75 * (1 - q))
                x, y = self.x0 + i * cs, self.y0 + j * cs
                ctx.rectangle(x, y, cs, cs)
                ctx.fill()
        if self.p["score"]:
            cnt = [0] * self.T
            for row in self.cells:
                for t in row:
                    cnt[t] += 1
            fsz = 28 * self.k
            parts = [str(c) for c in cnt]
            total_w = sum(fonts.width(fonts.DEFAULT, fsz, x) for x in parts) + 30 * self.k * (len(parts) - 1)
            x = (self.W - total_w) / 2
            y = self.y0 + self.S + 36 * self.k
            ctx.new_path()
            for t, txt in enumerate(parts):
                x += fonts.draw(ctx, txt, x, y, fsz, self.tc[t], align="left") + 30 * self.k

    def draw_ball_shape(self, ctx, b, c):
        ctx.new_path()
        ctx.arc(b["x"], b["y"], b["r"], 0, TAU)
        ctx.set_source_rgb(*self.tc[b["team"]])
        ctx.fill_preserve()
        ctx.set_source_rgb(1, 1, 1)
        ctx.set_line_width(2.5 * self.k)
        ctx.stroke()

    def ball_rgb(self, b):
        return self.tc[b["team"]]

    def info(self):
        return ""


class Strings(Base):
    ID = "strings"
    NAME = "Струнная паутина"
    DESC = "Шарик отскакивает от стенок, а точки ударов соединяются цветными нитями"
    PARAMS = [
        P("arena", "Размер арены", "int", 250, 150, 290),
        P("mode", "Как соединять", "select", "prev",
          options=[["prev", "С предыдущим ударом"], ["star", "С 6 последними"], ["center", "С центром"],
                   ["ball", "Нити тянутся к шарику"]]),
        P("lines", "Сколько нитей держать", "int", 120, 20, 600, 5),
        P("width", "Толщина нитей", "float", 1.6, 0.5, 5, 0.1),
        P("balls", "Шариков", "int", 1, 1, 4),
        P("ball", "Размер шарика", "float", 10, 4, 24, 0.5),
        P("grav", "Гравитация", "int", 700, 0, 2000, 10),
        P("speed", "Скорость шарика", "int", 450, 150, 900, 10),
    ]

    def reset(self):
        self.hits = []
        for i in range(int(self.p["balls"])):
            self.balls.append(self.new_ball(c=i / max(1, self.p["balls"])))

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        for b in self.balls:
            self.move(b, dt)
            if self.inside_circle(b, C[0], C[1], R):
                dx, dy = b["x"] - C[0], b["y"] - C[1]
                d = math.hypot(dx, dy) or 1
                self.hits.append((C[0] + dx / d * R, C[1] + dy / d * R, self.count * 0.013, b))
                self.count += 1
                self.ping()
                del self.hits[:-int(p["lines"])]

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        self.arc(ctx, C[0], C[1], R + 3 * k, 0, TAU, self.col(self.count * 0.013), 4 * k)
        ctx.set_line_width(p["width"] * k)
        n = len(self.hits)
        mode = p["mode"]
        for i, (x, y, t, b) in enumerate(self.hits):
            a = 0.25 + 0.75 * (i + 1) / n
            ctx.set_source_rgba(*self.col(t), a)
            ctx.new_path()
            if mode == "center":
                ctx.move_to(C[0], C[1])
                ctx.line_to(x, y)
            elif mode == "ball":
                ctx.move_to(x, y)
                ctx.line_to(b["x"], b["y"])
            elif mode == "star":
                for q in range(max(0, i - 6), i):
                    ctx.move_to(self.hits[q][0], self.hits[q][1])
                    ctx.line_to(x, y)
            elif i:
                ctx.move_to(self.hits[i - 1][0], self.hits[i - 1][1])
                ctx.line_to(x, y)
            ctx.stroke()

    def info(self):
        return f"Ударов: {self.count}"


class Bubbles(Base):
    ID = "bubbles"
    NAME = "Деление пузырей"
    DESC = "Шарик бьёт пузыри: большой делится на маленькие, самые маленькие лопаются"
    PARAMS = [
        P("arena", "Размер арены", "int", 250, 150, 290),
        P("start", "Пузырей в начале", "int", 2, 1, 6),
        P("size", "Размер первых пузырей", "int", 70, 30, 120),
        P("minr", "Лопаются, если меньше", "int", 14, 6, 40),
        P("split", "Делится на", "int", 2, 2, 4),
        P("bspeed", "Скорость пузырей", "int", 90, 0, 300),
        P("ball", "Размер шарика", "float", 9, 4, 20, 0.5),
        P("grav", "Гравитация", "int", 600, 0, 2000, 10),
        P("speed", "Скорость шарика", "int", 450, 150, 900, 10),
    ]

    def reset(self):
        p, k, C = self.p, self.k, self.C
        self.bub = []
        R = p["arena"] * k
        for i in range(int(p["start"])):
            a = i / max(1, p["start"]) * TAU + 0.3
            self.add_bubble(C[0] + math.cos(a) * R * 0.45, C[1] + math.sin(a) * R * 0.45, p["size"] * k, i * 0.2)
        self.balls.append(self.new_ball(x=C[0], y=C[1] - R * 0.8))

    def add_bubble(self, x, y, r, t):
        a = self.rng.random() * TAU
        v = self.p["bspeed"] * self.k
        self.bub.append({"x": x, "y": y, "r": r, "vx": math.cos(a) * v, "vy": math.sin(a) * v, "t": t, "hit": 0.0})

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        for q in self.bub:
            q["x"] += q["vx"] * dt
            q["y"] += q["vy"] * dt
            q["hit"] = max(0.0, q["hit"] - dt)
            dx, dy = q["x"] - C[0], q["y"] - C[1]
            d = math.hypot(dx, dy) or 1
            if d + q["r"] > R:
                nx, ny = dx / d, dy / d
                vn = q["vx"] * nx + q["vy"] * ny
                if vn > 0:
                    q["vx"] -= 2 * vn * nx
                    q["vy"] -= 2 * vn * ny
                kk = max(0, R - q["r"])
                q["x"], q["y"] = C[0] + nx * kk, C[1] + ny * kk
        for b in self.balls:
            self.move(b, dt)
            if self.inside_circle(b, C[0], C[1], R):
                self.ping()
            for q in list(self.bub):
                if q["hit"] > 0:
                    continue
                if self.outside_circle(b, q["x"], q["y"], q["r"]):
                    self.count += 1
                    self.bub.remove(q)
                    nr = q["r"] * (0.75 if p["split"] == 2 else 0.62)
                    if nr < p["minr"] * k:
                        self.burst(q["x"], q["y"], self.col(q["t"]), 24, 220)
                        self.events.append((self.t, 1568))
                    else:
                        self.burst(q["x"], q["y"], self.col(q["t"]), 8, 120)
                        self.ping()
                        for i in range(int(p["split"])):
                            a = i / p["split"] * TAU + self.rng.random()
                            self.add_bubble(q["x"] + math.cos(a) * nr * 0.6, q["y"] + math.sin(a) * nr * 0.6, nr,
                                            q["t"] + 0.12)
                            self.bub[-1]["hit"] = 0.25
                            self.bub[-1]["vx"] += math.cos(a) * 120 * k
                            self.bub[-1]["vy"] += math.sin(a) * 120 * k
                    break
        if not self.bub and self.reset_at is None:
            self.reset_at = self.t + 2

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        self.arc(ctx, C[0], C[1], p["arena"] * k + 3 * k, 0, TAU, self.col(0.6), 5 * k)
        for q in self.bub:
            c = self.col(q["t"])
            ctx.new_path()
            ctx.arc(q["x"], q["y"], q["r"], 0, TAU)
            ctx.set_source_rgba(*c, 0.25)
            ctx.fill_preserve()
            ctx.set_source_rgb(*c)
            ctx.set_line_width(3 * k)
            ctx.stroke()
            ctx.set_source_rgba(1, 1, 1, 0.6)
            ctx.new_path()
            ctx.arc(q["x"] - q["r"] * 0.35, q["y"] - q["r"] * 0.35, q["r"] * 0.18, 0, TAU)
            ctx.fill()

    def info(self):
        return f"Пузырей: {len(self.bub)}"


class Spiro(Base):
    ID = "spiro"
    DRAMA = False
    NAME = "Спирограф"
    DESC = "Вращающиеся рычаги рисуют светящийся узор, который никогда не повторяется"
    PARAMS = [
        P("arms", "Рычагов", "int", 3, 2, 4),
        P("l1", "Длина 1", "int", 130, 40, 200),
        P("l2", "Длина 2", "int", 80, 20, 160),
        P("l3", "Длина 3", "int", 40, 10, 120),
        P("s1", "Скорость 1", "float", 1.0, -3, 3, 0.05),
        P("s2", "Скорость 2", "float", -2.3, -8, 8, 0.05),
        P("s3", "Скорость 3", "float", 5.1, -12, 12, 0.05),
        P("tail", "Длина следа, сек", "float", 8, 1, 30, 0.5),
        P("width", "Толщина линии", "float", 3, 1, 8, 0.5),
        P("showarms", "Показывать рычаги", "bool", True),
    ]

    def reset(self):
        self.pts = []
        self.lastturn = 0

    def arms_pts(self):
        p, k, C = self.p, self.k, self.C
        ls = [p["l1"], p["l2"], p["l3"], p["l3"] * 0.6][: int(p["arms"])]
        ss = [p["s1"], p["s2"], p["s3"], -p["s3"] * 1.7][: int(p["arms"])]
        x, y = C
        out = [(x, y)]
        for L, sp in zip(ls, ss):
            a = self.t * sp - math.pi / 2
            x += math.cos(a) * L * k
            y += math.sin(a) * L * k
            out.append((x, y))
        return out

    def update(self, dt):
        pts = self.arms_pts()
        self.pts.append((pts[-1][0], pts[-1][1], self.t))
        cut = self.t - self.p["tail"]
        while self.pts and self.pts[0][2] < cut:
            self.pts.pop(0)
        turn = int(self.t * abs(self.p["s1"]) / TAU * 4)
        if turn != self.lastturn:
            self.lastturn = turn
            self.ping()

    def paint(self, ctx):
        p, k = self.p, self.k
        n = len(self.pts)
        step = max(1, n // 900)
        ctx.set_line_width(p["width"] * k)
        for i in range(step, n, step):
            x0, y0, t0 = self.pts[i - step]
            x1, y1, t1 = self.pts[i]
            ctx.set_source_rgba(*self.col(t1 * 0.05), 0.15 + 0.85 * i / n)
            ctx.new_path()
            ctx.move_to(x0, y0)
            ctx.line_to(x1, y1)
            ctx.stroke()
        pts = self.arms_pts()
        if p["showarms"]:
            ctx.set_source_rgba(1, 1, 1, 0.45)
            ctx.set_line_width(2 * k)
            ctx.new_path()
            for x, y in pts:
                ctx.line_to(x, y)
            ctx.stroke()
            for x, y in pts[:-1]:
                ctx.new_path()
                ctx.arc(x, y, 4 * k, 0, TAU)
                ctx.fill()
        x, y = pts[-1]
        c = self.col(self.t * 0.05)
        if p["glow"] > 0:
            ctx.set_source_rgba(*c, 0.3 * p["glow"])
            ctx.new_path()
            ctx.arc(x, y, 14 * k, 0, TAU)
            ctx.fill()
        ctx.set_source_rgb(1, 1, 1)
        ctx.new_path()
        ctx.arc(x, y, 6 * k, 0, TAU)
        ctx.fill()


class Shapes(Traps):
    ID = "shapes"
    NAME = "Фигуры-размножители"
    DESC = ("В круге вращается фигура: двойной крюк, шестерёнка с крюками, две спирали или рамка с "
            "перекладинами. Задела шарик — он вспыхивает, меняет цвет и делится; к концу круг забит, "
            "и шарики высыпаются наружу")
    SHAPES = [["random", "Случайная"], ["double", "Двойной крюк"], ["gear", "Шестерёнка с крюками"],
              ["spiral", "Две спирали"], ["frame", "Рамка с перекладинами"]]
    PARAMS = [
        P("shape", "Фигура", "select", "random", options=SHAPES),
        P("arena", "Размер круга", "int", 255, 180, 285, 5),
        P("size", "Размер фигуры", "float", 0.5, 0.3, 0.8, 0.02),
        P("rot", "Скорость вращения, °/с", "int", 150, 30, 500, 10),
        P("drift", "Фигура плавает по кругу", "bool", True),
        P("thick", "Толщина фигуры", "float", 8, 3, 16, 0.5),
        P("max", "Максимум шариков", "int", 1300, 30, 2000, 10),
        P("ball", "Размер шарика", "float", 6, 3, 12, 0.5),
        P("speed", "Скорость шарика", "int", 230, 80, 600, 10),
        P("cool", "Пауза между делениями шарика, с", "float", 0.9, 0.1, 3, 0.1),
        P("fill", "За сколько секунд круг заполнится", "int", 40, 10, 120, 1),
    ]

    def reset(self):
        shape = self.p["shape"]
        if shape == "random":
            shape = self.rng.choice(["double", "gear", "spiral", "frame"])
        self.shape = shape
        R = self.p["arena"] * self.k
        s = R * self.p["size"]
        self.prims = []  # ("arc", cx, cy, r, a0, span) | ("seg", x0, y0, x1, y1) — в своих координатах фигуры
        if shape == "double":  # две дуги спиной к спине — как в образце
            r = s * 0.55
            self.prims += [("arc", -r, 0, r, -math.pi * 0.95, math.pi * 1.3), ("arc", r, 0, r, -math.pi * 0.35, math.pi * 1.3)]
        elif shape == "gear":  # шестерёнка в центре, от неё в разные стороны два крюка
            r = s * 0.5
            self.prims += [("arc", -r, 0, r, -math.pi * 0.05, math.pi * 1.25), ("arc", r, 0, r, math.pi * 0.95, math.pi * 1.25)]
        elif shape == "spiral":  # две спирали из полуокружностей, вложенные друг в друга
            for sgn in (1, -1):  # каждая спираль — полукруги растущего радиуса, концы сходятся
                r, cx = s * 0.16, s * 0.62
                for i in range(4):
                    a0 = (0 if i % 2 == 0 else math.pi) + (0 if sgn > 0 else math.pi)
                    self.prims.append(("arc", sgn * cx, 0, r, a0, math.pi))
                    cx = cx + r * 0.55 if i % 2 == 0 else cx - r * 0.55
                    r *= 1.55
        else:  # рамка: две длинные перекладины и две короткие стойки
            L, h = s * 1.15, s * 0.42
            self.prims += [("seg", -L, -h, L * 0.45, -h), ("seg", -L * 0.45, h, L, h),
                           ("seg", -L * 0.45, -h, -L * 0.45, h), ("seg", L * 0.45, -h, L * 0.45, h)]
        self.ext = max(self._extent(q) for q in self.prims) + self.p["thick"] * self.k
        self.ang = self.rng.random() * TAU
        self.w = math.radians(self.p["rot"]) * self.rng.choice((-1, 1))
        self.flip = self.rng.uniform(3, 7)
        self.pv = [self.C[0], self.C[1]]
        self.pvv = [0.0, 0.0]
        self.wander = self.rng.random() * TAU
        self.balls.append(self.new_ball(x=self.C[0] + R * 0.6, y=self.C[1], c=0))
        self.full_at = None
        self.spill = None
        self.flashes = []
        self.t0 = self.t

    @staticmethod
    def _extent(q):
        if q[0] == "arc":
            return math.hypot(q[1], q[2]) + q[3]
        return max(math.hypot(q[1], q[2]), math.hypot(q[3], q[4]))

    def world(self):
        """Примитивы фигуры в координатах кадра."""
        ca, sa = math.cos(self.ang), math.sin(self.ang)
        px, py = self.pv
        out = []
        for q in self.prims:
            if q[0] == "arc":
                _, x, y, r, a0, span = q
                out.append(("arc", px + x * ca - y * sa, py + x * sa + y * ca, r, a0 + self.ang, span))
            else:
                _, x0, y0, x1, y1 = q
                out.append(("seg", px + x0 * ca - y0 * sa, py + x0 * sa + y0 * ca,
                            px + x1 * ca - y1 * sa, py + x1 * sa + y1 * ca))
        return out

    @staticmethod
    def closest(q, x, y):
        """Ближайшая к (x, y) точка примитива."""
        if q[0] == "arc":
            _, cx, cy, r, a0, span = q
            a = (math.atan2(y - cy, x - cx) - a0) % TAU
            if a > span:  # за концом дуги — ближайший конец
                a = span if a - span < TAU - a else 0.0
            a += a0
            return cx + math.cos(a) * r, cy + math.sin(a) * r
        _, ax, ay, bx, by = q
        ex, ey = bx - ax, by - ay
        L2 = ex * ex + ey * ey or 1
        u = max(0.0, min(1.0, ((x - ax) * ex + (y - ay) * ey) / L2))
        return ax + ex * u, ay + ey * u

    def tension_targets(self):
        if self.spill is not None:
            return []
        out = []
        for q in self.world()[:4]:
            if q[0] == "arc":
                _, cx, cy, r, a0, span = q
                out.append((cx + math.cos(a0 + span) * r, cy + math.sin(a0 + span) * r, "exit"))
            else:
                out.append((q[3], q[4], "exit"))
        return out

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        self.flip -= dt
        if self.flip <= 0:  # иногда фигура разворачивается
            self.w = -self.w * self.rng.uniform(0.8, 1.2)
            self.flip = self.rng.uniform(3, 8)
        self.ang += self.w * dt
        if p["drift"] and self.shape != "frame":  # плавает по кругу, не вылезая за край
            self.wander += dt * 0.6
            lim = max(0.0, R - self.ext * 0.85)
            tx = C[0] + math.cos(self.wander) * lim * 0.8
            ty = C[1] + math.sin(self.wander * 1.3) * lim * 0.8
            self.pvv = [(tx - self.pv[0]) * 0.8, (ty - self.pv[1]) * 0.8]
            self.pv[0] += self.pvv[0] * dt
            self.pv[1] += self.pvv[1] * dt
        if self.spill is not None:  # финал: круг открылся, шарики высыпаются за кадр
            for b in self.balls:
                self.move(b, dt, g=900)
            if self.t - self.spill > 0.15:
                for b in self.balls:
                    self.fly_away(b)
                self.balls = []
            if not self.flyers and self.reset_at is None:
                self.reset_at = self.t + 0.3
            return
        geo = self.world()
        TH = p["thick"] * k
        new = []
        room = self.cap() - len(self.balls)
        reach2 = (self.ext + 20 * k) ** 2
        for b in self.balls:
            self.move(b, dt, g=0)
            if (b["x"] - self.pv[0]) ** 2 + (b["y"] - self.pv[1]) ** 2 < reach2:
                for q in geo:
                    qx, qy = self.closest(q, b["x"], b["y"])
                    dx, dy = b["x"] - qx, b["y"] - qy
                    d = math.hypot(dx, dy)
                    lim = b["r"] + TH / 2
                    if d >= lim:
                        continue
                    if d < 1e-6:
                        dx, dy, d = 1.0, 0.0, 1.0
                    nx, ny = dx / d, dy / d
                    b["x"], b["y"] = qx + nx * lim, qy + ny * lim
                    self.reflect(b, -nx, -ny, jitter=60)
                    # фигура толкает шарик: скорость её точки (вращение + движение)
                    vx = -(qy - self.pv[1]) * self.w + self.pvv[0]
                    vy = (qx - self.pv[0]) * self.w + self.pvv[1]
                    push = vx * nx + vy * ny
                    if push > 0:
                        b["vx"] += nx * push * 0.7
                        b["vy"] += ny * push * 0.7
                    if b["cd"] <= 0:
                        b["cd"] = p["cool"]
                        b["c"] = int(b["c"]) + 1
                        # отстаём от темпа — из шарика вылетает целая стайка того же цвета
                        lag = room / max(1.0, len(self.balls))
                        many = 1 + min(12, int(lag * 1.5))
                        if room > len(new):
                            self.flashes.append([b["x"], b["y"], self.t, self.ball_rgb(b)])
                        for _ in range(min(many, room - len(new))):
                            nb = self.new_ball(x=b["x"] + nx * b["r"] * 2, y=b["y"] + ny * b["r"] * 2, c=b["c"],
                                               angle=math.atan2(ny, nx) + self.rng.uniform(-1.1, 1.1))
                            nb["cd"] = p["cool"]
                            new.append(nb)
                            self.count += 1
                        if many:
                            self.ping(idx=self.count)
                    break
            self.inside_circle(b, C[0], C[1], R, jitter=0, keep=False)
            sp = math.hypot(b["vx"], b["vy"]) or 1
            f = 1 + (p["speed"] * k / sp - 1) * min(1.0, dt * 1.5)
            b["vx"] *= f
            b["vy"] *= f
        self.balls.extend(new)
        self.collide_balls()
        for b in self.balls:  # после толкотни — снова внутрь круга
            dx, dy = b["x"] - C[0], b["y"] - C[1]
            d = math.hypot(dx, dy) or 1
            if d + b["r"] > R:
                kk = R - b["r"]
                b["x"], b["y"] = C[0] + dx / d * kk, C[1] + dy / d * kk
        end = (self.dur or 0) and self.t - self.t0 > self.dur - 1.6
        if len(self.balls) >= p["max"] and self.full_at is None:
            self.full_at = self.t
        if end or (self.full_at is not None and self.t - self.full_at > 3 and not self.dur):
            self.spill = self.t
            for b in self.balls:  # круг лопается — шарики разлетаются наружу
                dx, dy = b["x"] - C[0], b["y"] - C[1]
                d = math.hypot(dx, dy) or 1
                v = (300 + self.fx.random() * 500) * k
                b["vx"], b["vy"] = dx / d * v, dy / d * v - 200 * k
            self.ghosts.append([C[0], C[1], R, 1.0, (1, 1, 1)])
            self.events.append((self.t, 196))

    def gear_path(self, ctx, x, y, r, a):
        n = 10
        ctx.new_path()
        for i in range(n * 2):
            rr = r if i % 2 == 0 else r * 0.75
            for j in (0, 1):
                aa = a + (i + j * 0.9) / (n * 2) * TAU
                ctx.line_to(x + math.cos(aa) * rr, y + math.sin(aa) * rr)
        ctx.close_path()

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        chroma = p.get("palette") == "chroma"
        wall = self.col(0.5) if chroma else (0.92, 0.92, 0.95)
        shape = self.col(0.5) if chroma else (0.62, 0.62, 0.66)
        if self.spill is None:
            ctx.new_path()
            ctx.arc(C[0], C[1], R, 0, TAU)
            ctx.set_source_rgb(*wall)
            ctx.set_line_width(2.5 * k)
            ctx.stroke()
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        for q in self.world():
            ctx.new_path()
            if q[0] == "arc":
                _, cx, cy, r, a0, span = q
                ctx.arc(cx, cy, r, a0, a0 + span)
            else:
                ctx.move_to(q[1], q[2])
                ctx.line_to(q[3], q[4])
            ctx.set_source_rgb(*shape)
            ctx.set_line_width(p["thick"] * k)
            ctx.stroke()
        if self.shape == "gear":
            self.gear_path(ctx, self.pv[0], self.pv[1], 15 * k, self.ang * 2)
            ctx.set_source_rgb(*(shape if chroma else (0.85, 0.85, 0.88)))
            ctx.fill()
            ctx.new_path()
            ctx.arc(self.pv[0], self.pv[1], 5 * k, 0, TAU)
            ctx.set_source_rgb(*self.bgc)
            ctx.fill()
        elif self.shape == "frame":  # шарниры на концах перекладин
            for q in self.world()[:2]:
                for x, y in ((q[1], q[2]), (q[3], q[4])):
                    ctx.new_path()
                    ctx.arc(x, y, 5 * k, 0, TAU)
                    ctx.set_source_rgb(*wall)
                    ctx.fill()
        self.flashes = [f for f in self.flashes if self.t - f[2] < 0.4][-60:]
        for x, y, t0, c in self.flashes:
            a = (self.t - t0) / 0.4
            ctx.new_path()
            ctx.arc(x, y, p["ball"] * k * (1.5 + 2.5 * a), 0, TAU)
            ctx.set_source_rgba(*c, 0.8 * (1 - a))
            ctx.set_line_width(2 * k)
            ctx.stroke()


class ThousandRings(Base):
    ID = "thousand"
    NAME = "Тысяча колец"
    DESC = ("Шарик мечется в маленьком круге, вокруг — сотни тонких колец с проходом. Попал в проход — "
            "кольцо исчезает, счётчик в центре уменьшается; к концу ролика колец почти не остаётся")
    PARAMS = [
        P("rings", "Колец (0 — подобрать под длину ролика)", "int", 0, 0, 5000, 10, rand=False),
        P("arena", "Размер круга с шариком", "int", 80, 50, 140, 5),
        P("step", "Расстояние между кольцами", "float", 3.2, 2, 8, 0.2),
        P("gap", "Ширина прохода, °", "int", 75, 30, 140, 5),
        P("rot", "Вращение колец, °/с", "int", 70, 10, 240, 5),
        P("jag", "Рваный край прохода", "float", 0.6, 0, 1, 0.05),
        P("ball", "Размер шарика", "float", 6, 3, 12, 0.5),
        P("speed", "Скорость шарика", "int", 700, 250, 1400, 10),
    ]

    def reset(self):
        p = self.p
        n = int(p["rings"])
        if n <= 0:  # без длины ролика (предпросмотр) — как в образце
            n = 900
        self.total = n
        self.left = n
        self.base = self.rng.random() * TAU
        self.w = math.radians(p["rot"]) * self.rng.choice((-1, 1))
        self.flip = self.rng.uniform(3, 7)
        self.off = []  # рваный край: смещение прохода каждого кольца (случайное блуждание)
        o = 0.0
        for _ in range(n + 1):
            o += self.rng.gauss(0, 0.05 * p["jag"])
            o *= 0.985
            self.off.append(o)
        self.shift = 0.0  # плавный сдвиг колец внутрь после каждого пробитого
        self.balls.append(self.new_ball(x=self.C[0], y=self.C[1]))
        self.done = False
        self.t0 = self.t
        self.sp_mul = 1.0

    def start_for(self, seconds):
        """Число колец под длину ролика (~22 в секунду, как в образце)."""
        self.dur = None
        if int(self.p["rings"]) <= 0:
            self.p["rings"] = max(60, int(seconds * 22))
        self.dur = seconds
        self.reset_full()

    def want(self, ahead=0.0):
        """Сколько колец должно остаться к моменту t+ahead (темп под длину ролика)."""
        if not self.dur:
            return None
        x = min(1.0, (self.t + ahead - self.t0) / max(1.0, self.dur * 0.97))
        end = 3 if self.drama else 0  # «почти победа»: к концу остаётся пара колец
        return end + (self.total - end) * (1 - x)

    def gap_at(self, j):
        return self.base + self.off[min(j, len(self.off) - 1)] + j * 0.004

    def tension_targets(self):
        if self.done:
            return []
        R = self.p["arena"] * self.k
        a = self.gap_at(self.total - self.left)
        return [(self.C[0] + math.cos(a) * R, self.C[1] + math.sin(a) * R, "exit")]

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        self.flip -= dt
        if self.flip <= 0:
            self.w = -self.w * self.rng.uniform(0.7, 1.3)
            self.flip = self.rng.uniform(3, 8)
        self.base += self.w * dt
        self.shift = max(0.0, self.shift - dt * (14 + self.shift * 6))
        half = math.radians(p["gap"]) / 2
        for b in self.balls:
            self.move(b, dt, g=0)
            dx, dy = b["x"] - C[0], b["y"] - C[1]
            d = math.hypot(dx, dy) or 1
            if self.done:
                continue
            if d + b["r"] > R:
                nx, ny = dx / d, dy / d
                j = self.total - self.left
                a = (math.atan2(dy, dx) - self.gap_at(j) + math.pi) % TAU - math.pi
                if abs(a) < half:  # попал в проход — пробивает все кольца, чьи проходы на этой линии
                    w = self.want(0.6)
                    if w is None:  # предпросмотр: пробивает несколько колец
                        n = min(self.left, self.rng.randint(4, 30))
                    else:  # в ролике — столько, чтобы идти точно по темпу
                        n = int(max(0, min(self.left, 120, self.left - w)))
                        if self.drama and self.left - n < 3 and self.t - self.t0 < self.dur - 0.3:
                            n = max(0, self.left - 3)
                    self.left -= n
                    self.shift = min(self.shift + n, 40)
                    if n:
                        self.ping(idx=self.left)
                    self.burst(b["x"], b["y"], self.col(j / max(1, self.total)), 3 + min(n, 12), 160)
                    if self.left <= 0:
                        self.done = True
                        self.fly_away(b)
                        b["gone"] = True
                        self.events.append((self.t, 523))
                        continue
                self.reflect(b, nx, ny, jitter=90)
                kk = R - b["r"]
                b["x"], b["y"] = C[0] + nx * kk, C[1] + ny * kk
                sp = math.hypot(b["vx"], b["vy"]) or 1
                f = p["speed"] * k * self.sp_mul / sp
                b["vx"] *= f
                b["vy"] *= f
        self.balls = [b for b in self.balls if not b.get("gone")]
        if self.done and not self.flyers and self.reset_at is None:
            self.reset_at = self.t + 1.0

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        step = p["step"] * k
        far = math.hypot(self.W, self.H) / 2 + step
        j0 = self.total - self.left
        half = math.radians(p["gap"]) / 2
        ctx.set_line_width(step * 0.62)
        ctx.set_line_cap(cairo.LINE_CAP_BUTT)
        i = 0
        while True:
            r = R + step * (i + 1 + self.shift)
            if r > far or j0 + i >= self.total:
                break
            j = j0 + i
            g = self.gap_at(j)
            t = (r - R) / (far - R)
            c = self.col(0.02 + t * 0.25 + j * 0.0004)
            ctx.new_path()
            ctx.arc(C[0], C[1], r, g + half, g - half + TAU)
            ctx.set_source_rgb(*c)
            ctx.stroke()
            i += 1
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.new_path()  # круг с шариком
        ctx.arc(C[0], C[1], R + step * 0.2, 0, TAU)
        ctx.set_source_rgb(*self.bgc)
        ctx.fill_preserve()
        ctx.set_source_rgb(1, 0.85, 0.9)
        ctx.set_line_width(2 * k)
        ctx.stroke()
        if not self.done:
            ctx.new_path()
            sz = (34 if self.left < 1000 else 27) * k
            fonts.draw(ctx, str(self.left), C[0], C[1] + sz * 0.36, sz)

    def info(self):
        return ""


class ThousandGlow(ThousandRings):
    ID = "thousandglow"
    NAME = "Тысяча колец: сияние"
    DESC = ("Как «Тысяча колец», но кольца одного цвета на весь экран, цвет плавно переливается; "
            "пробил кольца — край круга вспыхивает сиянием и внутрь летят искры, у шарика хвост-комета")
    PARAMS = [
        P("rings", "Колец (0 — подобрать под длину ролика)", "int", 0, 0, 5000, 10, rand=False),
        P("arena", "Размер круга с шариком", "int", 112, 70, 150, 5),
        P("step", "Расстояние между кольцами", "float", 2.4, 1.6, 6, 0.2),
        P("gap", "Ширина прохода, °", "int", 80, 30, 140, 5),
        P("rot", "Вращение колец, °/с", "int", 60, 10, 240, 5),
        P("jag", "Рваный край прохода", "float", 0.75, 0, 1, 0.05),
        P("ball", "Размер шарика", "float", 6, 3, 12, 0.5),
        P("speed", "Скорость шарика", "int", 650, 250, 1400, 10),
        P("hue", "Смена цвета, оборотов за ролик", "float", 1.0, 0, 4, 0.1),
    ]

    def reset(self):
        super().reset()
        self.prev_left = self.left
        self.halo = 0.0
        self.halo_c = (1, 1, 1)
        self.dust = []
        self.comet = []
        self.h0 = self.rng.random()

    def tint(self, shift=0.0):
        """Общий цвет колец: плавно переливается по кругу цветов за время ролика."""
        if self.p.get("palette") == "chroma":
            return self.col(0.5)
        span = (self.dur or 40)
        h = (self.h0 + self.p["hue"] * (self.t - self.t0) / span + shift) % 1.0
        return hsl(h * 360, 55, 52)

    def update(self, dt):
        super().update(dt)
        C, k = self.C, self.k
        R = self.p["arena"] * k
        hit = self.prev_left - self.left
        self.prev_left = self.left
        self.halo = max(0.0, self.halo - dt * 1.1)
        if hit > 0 and not self._twin:  # сияние по краю и искры внутрь
            self.halo = min(1.0, self.halo + 0.5 + hit * 0.04)
            self.halo_c = self.tint(0.05)
            for _ in range(min(220, 20 + hit * 6)):
                a = self.fx.random() * TAU
                r = R * (0.92 + self.fx.random() * 0.1)
                v = (20 + self.fx.random() * 90) * k
                self.dust.append([C[0] + math.cos(a) * r, C[1] + math.sin(a) * r,
                                  -math.cos(a) * v, -math.sin(a) * v, 0.6 + self.fx.random() * 0.9])
        for d in self.dust:
            d[0] += d[2] * dt
            d[1] += d[3] * dt
            d[4] -= dt
        self.dust = [d for d in self.dust if d[4] > 0][-2500:]
        for b in self.balls[:1]:
            self.comet.append((b["x"], b["y"]))
            del self.comet[:-14]

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        step = p["step"] * k
        far = math.hypot(self.W, self.H) / 2 + step
        j0 = self.total - self.left
        half = math.radians(p["gap"]) / 2
        base = self.tint()
        dark = tuple(c * 0.5 for c in base)
        grad = cairo.LinearGradient(0, 0, self.W, self.H)  # по диагонали — два соседних оттенка
        grad.add_color_stop_rgb(0, *base)
        grad.add_color_stop_rgb(1, *self.tint(0.12))
        ctx.set_source_rgb(*dark)  # фон под кольцами — тёмный тон того же цвета (тонкие линии мерцают)
        ctx.new_path()
        ctx.rectangle(0, 0, self.W, self.H)
        ctx.fill()
        ctx.set_line_width(step * 0.55)
        ctx.set_line_cap(cairo.LINE_CAP_BUTT)
        # там, где колец уже нет, — пустота: рисуем проход (рваный клин) фоном
        i = 0
        while True:
            r = R + step * (i + 1 + self.shift)
            if r > far:
                break
            j = j0 + i
            ctx.new_path()
            if j >= self.total:  # колец больше нет — дальше пусто
                ctx.arc(C[0], C[1], r, 0, TAU)
                ctx.set_source_rgb(*self.bgc)
                ctx.set_line_width(step * 1.05)
                ctx.stroke()
                ctx.set_line_width(step * 0.55)
                i += 1
                continue
            g = self.gap_at(j)
            ctx.arc(C[0], C[1], r, g + half, g - half + TAU)
            ctx.set_source(grad)
            ctx.stroke()
            ctx.new_path()  # проход — пустота (фон)
            ctx.arc(C[0], C[1], r, g - half, g + half)
            ctx.set_source_rgb(*self.bgc)
            ctx.set_line_width(step * 1.05)
            ctx.stroke()
            ctx.set_line_width(step * 0.55)
            i += 1
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.new_path()
        ctx.arc(C[0], C[1], R + step * 0.3, 0, TAU)
        ctx.set_source_rgb(*self.bgc)
        ctx.fill()
        if self.halo > 0.01:  # сияние по краю круга
            hc = (1, 1, 1) if p.get("palette") == "chroma" else tuple(min(1, c * 1.6 + 0.25) for c in self.halo_c)
            for w, a in ((22, 0.18), (12, 0.35), (5, 0.9)):
                ctx.new_path()
                ctx.arc(C[0], C[1], R, 0, TAU)
                ctx.set_source_rgba(*hc, a * self.halo)
                ctx.set_line_width(w * k)
                ctx.stroke()
        for x, y, _vx, _vy, life in self.dust:  # искры
            ctx.rectangle(x - 1.3 * k, y - 1.3 * k, 2.6 * k, 2.6 * k)
            ctx.set_source_rgba(0.95, 0.95, 1, min(1.0, life))
            ctx.fill()
        if not self.done:
            sz = (44 if self.left < 1000 else 38) * k
            fonts.draw(ctx, str(self.left), C[0], C[1] + sz * 0.36, sz)

    def draw_balls(self, ctx, balls=None):
        k = self.k
        L = len(self.comet)
        for i, (x, y) in enumerate(self.comet):  # хвост-комета
            a = (i + 1) / max(1, L)
            ctx.new_path()
            ctx.arc(x, y, self.p["ball"] * k * (0.3 + 0.7 * a), 0, TAU)
            ctx.set_source_rgba(1, 0.35, 0.6, 0.35 * a)
            ctx.fill()
        for b in (self.balls + self.flyers if balls is None else balls):
            ctx.new_path()
            ctx.arc(b["x"], b["y"], b["r"] * 1.8, 0, TAU)
            ctx.set_source_rgba(1, 0.4, 0.65, 0.35)
            ctx.fill()
            ctx.new_path()
            ctx.arc(b["x"], b["y"], b["r"], 0, TAU)
            ctx.set_source_rgb(1, 0.85, 0.9)
            ctx.fill()


class WallEater(Base):
    ID = "eater"
    NAME = "Пожиратели стены"
    DESC = ("Половина круга — цветная стена. Шарики бьются о неё и выгрызают по кусочку; за каждые "
            "несколько кусочков рождается новый шарик. К концу от стены остаются крохи")
    PARAMS = [
        P("arena", "Размер круга", "int", 255, 180, 285, 5),
        P("cell", "Размер кусочка стены", "float", 6, 4, 12, 0.5),
        P("arcs", "Дуги-препятствия", "int", 5, 0, 8),
        P("ball", "Размер шарика", "float", 7, 4, 14, 0.5),
        P("speed", "Скорость шарика", "int", 420, 120, 800, 10),
        P("grav", "Гравитация", "int", 200, 0, 1200, 10),
        P("max", "Максимум шариков", "int", 160, 5, 300, 1),
        P("eat", "Кусочков на новый шарик", "int", 12, 3, 200, 1),
        P("left", "Сколько стены оставить к концу, %", "float", 2, 0, 20, 0.5),
    ]

    def reset(self):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        cs = p["cell"] * k
        self.cs = cs
        self.cells = {}
        n = int(R / cs) + 1
        for gx in range(0, n):
            for gy in range(-n, n):
                x, y = C[0] + (gx + 0.5) * cs, C[1] + (gy + 0.5) * cs
                if math.hypot(x - C[0], y - C[1]) < R - cs * 0.5 and gx >= 0:
                    self.cells[(gx, gy)] = True
        self.total = len(self.cells)
        self.eaten = 0
        self.balls.append(self.new_ball(x=C[0] - R * 0.5, y=C[1] - R * 0.3))
        self.t0 = self.t
        self.need = p["eat"]
        self.hue = self.rng.random()

    def cell_at(self, x, y):
        return (int(math.floor((x - self.C[0]) / self.cs)), int(math.floor((y - self.C[1]) / self.cs)))

    def arcs(self):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        n = int(p["arcs"])
        out = []
        for i in range(n):  # полукольца в нижней левой четверти, как ступеньки
            r = R * (0.28 + 0.62 * (i + 1) / (n + 1))
            out.append((C[0], C[1], r, math.pi * 0.5 + 0.12, math.pi * 0.5 - 0.24))
        return out

    def tension_targets(self):
        if not self.cells or not self.balls:
            return []
        b = self.balls[0]
        gx, gy = min(self.cells, key=lambda c: (self.C[0] + (c[0] + 0.5) * self.cs - b["x"]) ** 2 +
                     (self.C[1] + (c[1] + 0.5) * self.cs - b["y"]) ** 2)
        return [(self.C[0] + (gx + 0.5) * self.cs, self.C[1] + (gy + 0.5) * self.cs, "exit")]

    def update(self, dt):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        TH = 4 * k
        dur = self.dur or 40
        x = min(1.0, (self.t - self.t0) / max(1.0, dur * 0.95))
        goal = self.total * (1 - p["left"] / 100) * (x ** 1.25)
        # темп: отстаём — шарики рождаются чаще, обгоняем — реже и медленнее
        lag = (goal - self.eaten) / max(20.0, self.total * 0.05)
        self.need = max(1, int(p["eat"] * (1 - 0.9 * max(-1.0, min(1.0, lag)))))
        # обгоняем темп — стена держится (шарики отскакивают), отстаём — грызут вовсю
        slow = max(0.0, min(1.0, (goal + self.total * 0.01 - self.eaten) / max(5.0, self.total * 0.01)))
        if self.eaten >= self.total * (1 - p["left"] / 100) and self.dur:
            slow = 0.0  # почти съели — дальше шарики стену не трогают (крохи остаются)
        new = []
        for b in self.balls:
            self.move(b, dt)
            for cx, cy, r, a0, span in self.arcs():
                dx, dy = b["x"] - cx, b["y"] - cy
                d = math.hypot(dx, dy) or 1
                if abs(d - r) < b["r"] + TH / 2 and (math.atan2(dy, dx) - a0) % TAU < span:
                    side = 1 if d > r else -1
                    kk = r + side * (TH / 2 + b["r"])
                    b["x"], b["y"] = cx + dx / d * kk, cy + dy / d * kk
                    if self.reflect(b, -side * dx / d, -side * dy / d, jitter=40):
                        self.ping()
            if self.inside_circle(b, C[0], C[1], R, jitter=40):
                pass
            if b["x"] + b["r"] > C[0] - self.cs:
                gx, gy = self.cell_at(b["x"], b["y"])
                hit = None
                for ox in (-1, 0, 1):
                    for oy in (-1, 0, 1):
                        key = (gx + ox, gy + oy)
                        if key in self.cells:
                            cx = C[0] + (key[0] + 0.5) * self.cs
                            cy = C[1] + (key[1] + 0.5) * self.cs
                            if abs(b["x"] - cx) < b["r"] + self.cs / 2 and abs(b["y"] - cy) < b["r"] + self.cs / 2:
                                hit = (key, cx, cy)
                                break
                    if hit:
                        break
                if hit and (slow >= 1 or self.rng.random() < slow):
                    key, cx, cy = hit
                    del self.cells[key]
                    self.eaten += 1
                    self.burst(cx, cy, self.wall_rgb(key), 2, 140)
                    dx, dy = b["x"] - cx, b["y"] - cy
                    d = math.hypot(dx, dy) or 1
                    self.reflect(b, -dx / d, -dy / d, jitter=80)
                    b["cd"] += 1
                    if b["cd"] >= self.need and len(self.balls) + len(new) < p["max"] and lag > -0.5:
                        b["cd"] = 0
                        nb = self.new_ball(x=b["x"], y=b["y"], angle=self.rng.random() * TAU)
                        new.append(nb)
                        self.count += 1
                        self.ping(idx=self.count)
                elif hit:  # стена держится — шарик отскакивает и не застревает внутри
                    key, cx, cy = hit
                    dx, dy = b["x"] - cx, b["y"] - cy
                    d = math.hypot(dx, dy) or 1
                    kk = b["r"] + self.cs * 0.75
                    if d < kk:
                        b["x"], b["y"] = cx + dx / d * kk, cy + dy / d * kk
                    self.reflect(b, -dx / d, -dy / d, jitter=80)
            sp = math.hypot(b["vx"], b["vy"]) or 1
            if sp < p["speed"] * k * 0.6:
                f = p["speed"] * k * 0.6 / sp
                b["vx"] *= f
                b["vy"] *= f
        self.balls.extend(new)
        if not self.cells and self.reset_at is None:
            self.reset_at = self.t + 1.5
        if not self.dur and len(self.cells) < self.total * 0.01 and self.reset_at is None:
            self.reset_at = self.t + 2

    def move(self, b, dt, g=None):  # счётчик кусочков хранится в cd — не убываем его
        g = (self.p.get("grav", 0) if g is None else g) * self.k
        b["vy"] += g * dt
        b["x"] += b["vx"] * dt
        b["y"] += b["vy"] * dt

    def wall_rgb(self, key):
        R = self.p["arena"] * self.k
        t = 0.5 + key[1] * self.cs / R * 0.5
        return self.col(self.hue + t * 0.45 + self.t * 0.03)

    def paint(self, ctx):
        p, k, C = self.p, self.k, self.C
        R = p["arena"] * k
        cs = self.cs
        chroma = p.get("palette") == "chroma"
        for key in self.cells:
            ctx.rectangle(C[0] + key[0] * cs - 0.3, C[1] + key[1] * cs - 0.3, cs + 0.6, cs + 0.6)
            if not chroma:
                ctx.set_source_rgb(*self.wall_rgb(key))
                ctx.fill()
        if chroma:
            ctx.set_source_rgb(*self.col(0.5))
            ctx.fill()
        rim = self.col(0.5) if chroma else (0.95, 0.95, 1)
        ctx.new_path()
        ctx.arc(C[0], C[1], R, 0, TAU)
        ctx.set_source_rgb(*rim)
        ctx.set_line_width(2.5 * k)
        ctx.stroke()
        for cx, cy, r, a0, span in self.arcs():
            self.arc(ctx, cx, cy, r, a0, a0 + span, rim if chroma else self.col(self.hue + r / R * 0.3), 4 * k)

    def ball_rgb(self, b):
        if self.p["ball_color"] == "white":
            return self.col(b["c"]) if self.p.get("palette") != "chroma" else (1, 1, 1)
        return super().ball_rgb(b)

    def info(self):
        return f"Стены осталось: {100 * len(self.cells) / max(1, self.total):.0f}%"


CLASSES = {c.ID: c for c in (Rings, Polygons, Grow, Breaker, Multiply, Traps, Gears, Crusher, Sweeper, StarIris, Layers, Shapes,
                              ThousandRings,
                              ThousandGlow, WallEater, Spikes, Plinko, Pendulum, PaintWar, Strings, Bubbles, Spiro)}
PRESET_NAMES = {k: c.NAME for k, c in CLASSES.items()}
PRESETS = {k: {d["id"]: d["default"] for d in c.PARAMS} for k, c in CLASSES.items()}  # совместимость


def schema(preset):
    c = CLASSES[preset]
    return {"id": preset, "name": c.NAME, "desc": c.DESC, "params": c.PARAMS, "common": COMMON,
            "dramap": DRAMA_PARAMS}


def defaults(preset):
    c = CLASSES[preset]
    return {d["id"]: d["default"] for d in c.PARAMS + COMMON + DRAMA_PARAMS}


def _coerce(d, v):
    t = d["type"]
    try:
        if t == "int":
            return int(round(float(v)))
        if t == "float":
            return float(v)
        if t == "bool":
            return v in (True, 1, "1", "true", "on", "True")
        return str(v)
    except (TypeError, ValueError):
        return d["default"]


def randomize(preset, rng=None, palettes=None):
    """Случайные значения всех настроек (кроме помеченных rand=False)."""
    rng = rng or random.Random()
    out = defaults(preset)
    for d in CLASSES[preset].PARAMS + COMMON:
        if not d.get("rand", True):
            continue
        t = d["type"]
        if t in ("int", "float"):
            lo, hi = d["min"], d["max"]
            v = rng.uniform(lo, hi)
            # чаще ближе к стандартному значению, чтобы не было совсем странных сочетаний
            v = (v + d["default"]) / 2 if rng.random() < 0.6 else v
            out[d["id"]] = int(round(v)) if t == "int" else round(v / d["step"]) * d["step"]
        elif t == "select":
            opts = [o[0] for o in d["options"]]
            if d["id"] == "palette":
                if palettes:
                    opts = [o for o in opts if o in palettes] or opts
                elif "chroma" in opts:  # хромакей — только когда выбран явно (нужны фото/видео для стенок)
                    opts.remove("chroma")
            out[d["id"]] = rng.choice(opts)
        elif t == "bool":
            out[d["id"]] = rng.random() < 0.5
        elif t == "color":
            out[d["id"]] = rgb2hex(hsl(rng.random() * 360, 85, 60))
    if preset in ("rings", "polygons") and out.get("inner", 0) > out.get("outer", 1) - 40:
        out["inner"] = max(25, out["outer"] - 150)
    out["trail"] = rng.choice(["none", "none", "short", "long", "rings"])
    return out


def jitter(preset, params, rng=None, amount=0.15):
    """Небольшие случайные отклонения числовых настроек шаблона — чтобы ролики не повторялись."""
    rng = rng or random.Random()
    out = dict(params)
    for d in CLASSES[preset].PARAMS:
        if d["type"] in ("int", "float") and d["id"] in out and d.get("rand", True):
            v = float(out[d["id"]]) * rng.uniform(1 - amount, 1 + amount)
            v = max(d["min"], min(d["max"], v))
            out[d["id"]] = int(round(v)) if d["type"] == "int" else v
    return out


def make(preset, W=1080, H=960, params=None, seed=None):
    return CLASSES[preset](W, H, params, seed)


# совместимость со старым кодом: Sim(preset, W, H, params, palette, seed)
def Sim(preset="rings", W=1080, H=960, params=None, palette=None, seed=None):
    params = dict(params or {})
    if palette:
        params.setdefault("palette", palette)
    return make(preset, W, H, params, seed)


def render(out_path, preset="rings", seconds=30, fps=30, W=1080, H=960, params=None,
           palette=None, seed=None, ffmpeg="ffmpeg", wav_path=None, progress=None, drama=False):
    """Рендерит залипалку в видеофайл (без звука). Если задан wav_path — пишет звук отскоков.
    drama=True — «Почти победа» ровно под длину seconds."""
    sim = Sim(preset, W, H, params, palette, seed)
    if drama:
        sim.enable_drama(seconds, fps)
    else:
        sim.dur = seconds  # темп «к концу ролика» (заполнение, счётчик) — под длину ролика
    if hasattr(sim, "start_for"):
        sim.start_for(seconds)
    surf = cairo.ImageSurface(cairo.FORMAT_RGB24, W, H)
    ctx = cairo.Context(surf)
    cmd = [ffmpeg, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{W}x{H}",
           "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", out_path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    sub = 6
    frames = int(seconds * fps)
    for f in range(frames):
        for _ in range(sub):
            sim.step(1 / fps / sub)
        sim.draw(ctx)
        surf.flush()
        proc.stdin.write(bytes(surf.get_data()))
        if progress and f % 30 == 0:
            progress(f / frames)
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg не смог записать залипалку")
    if wav_path:
        write_pings(wav_path, sim.events, seconds)
    return sim


def frame_png(sim, surf, ctx):
    """Один кадр в PNG (для живого предпросмотра в панели)."""
    import io
    sim.draw(ctx)
    surf.flush()
    buf = io.BytesIO()
    surf.write_to_png(buf)
    return buf.getvalue()


def write_pings(path, events, seconds, sr=44100):
    """Синтезирует звуки отскоков (треугольная волна с затуханием) в WAV."""
    n = int(seconds * sr)
    out = np.zeros(n, dtype=np.float32)
    L = int(0.2 * sr)
    tt = np.arange(L) / sr
    env = np.exp(-tt * 22)
    for t0, f in events:
        i = int(t0 * sr)
        if i >= n:
            continue
        wave_ = 2 * np.abs(2 * ((tt * f) % 1) - 1) - 1
        seg = (wave_ * env * 0.25).astype(np.float32)
        j = min(n, i + L)
        out[i:j] += seg[: j - i]
    out = np.clip(out, -1, 1)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((out * 32767).astype(np.int16).tobytes())
