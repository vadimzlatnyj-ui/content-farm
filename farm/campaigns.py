"""Встроенные кампании (ТЗ заказчиков): стример, ТЗ для нейросети, свой баннер.
Каждая ставится один раз; если пользователь потом что-то поменял или удалил — не трогаем."""
import os
import shutil

from . import store

BRIEF_Q1NGVL = (
    "Стример q1ngvl, Valorant, рейтинговые матчи высокого уровня. Бери только скилловые моменты: "
    "клатчи, эйсы, мультикиллы, красивые фраги, а также яркие реакции стримера и живое общение с чатом. "
    "Момент должен быть законченным: начало ситуации и её итог. Нельзя: моменты, где стример выглядит "
    "глупо или его унижают, токсичность, ссоры, негатив, вырванные из контекста фразы, искажающие смысл. "
    "Название ролика — живое, без кликбейта и без насмешки над стримером."
)

BRIEF_ABRADIYA = (
    "Стример AbradiyA, развлекательные стримы: смешные моменты, реакции, фейлы, эпичные и громкие моменты. "
    "Ролик обязан начинаться с хука: в первые 3 секунды — реакция, крик, фейл или эпичный момент, без вступлений "
    "и раскачки; начало момента ставь прямо перед этим. Момент законченный, 30–60 секунд. "
    "Нельзя: моменты, где на экране или вслух личные данные зрителей (никнеймы в донатах, лица в чате, "
    "зачитывание имён донатеров), сравнение с другими стримерами и платформами, чужие видео и реклама других "
    "площадок, негатив и унижение стримера, вырванные из контекста фразы. Название — живое, без кликбейта."
)

CAMPAIGNS = [
    {
        "id": "q1ngvl",
        "streamer": {
            "channel": "q1ngvl",
            "enabled": True,
            "caption": "twitch: q1ngvl",
            "brief": BRIEF_Q1NGVL,
            # ТЗ: «источник — только видео стримера», абстрактные вставки запрещены → без залипалки
            "layout": "full",
            "ad": True,
            "clip_min": 15,
            "clip_max": 45,  # ТЗ: 10–60 с
            "hashtags": "#q1ngvl #valorant #валорант #клатч #эйс",
            "banner_pos": "top",
        },
        "banner": "q1ngvl.png",
    },
    {
        "id": "abradiya",
        "streamer": {
            "channel": "abradiya",
            "enabled": True,
            "caption": "twitch: abradiya",
            "brief": BRIEF_ABRADIYA,
            # ТЗ: «только видеоряд со стрима», без логотипов и оверлеев других платформ → без залипалки и рекламы
            "layout": "full",
            "ad": False,
            "clip_min": 30,
            "clip_max": 60,
            "bleep": True,      # ТЗ: запикивание ненормативной лексики
            "subtitles": True,  # ТЗ: субтитры обязательны
            "hashtags": "#AbradiyA #стриминг #хайлайт #смешноймомент #shorts #gaming #streamer #livestream #stream",
            "desc_extra": (
                "Ссылка на стрим: www.twitch.tv/abradiya\n"
                "Анонсы стримов: t.me/AbradiyA\n"
                "YouTube: www.youtube.com/@AbradiyA\n"
                "Инста: @abradiya_official\n"
                "ТикТок: www.tiktok.com/@abradiya_rofls\n"
                "Оригинал: @AbradiyA (Twitch)"
            ),
        },
    },
    # просто стримеры Twitch: запись эфиров и нарезка, без ТЗ и своего баннера
    {"id": "t2x2", "streamer": {"channel": "t2x2", "enabled": True, "caption": "twitch: t2x2"}},
    {"id": "stintik", "streamer": {"channel": "stintik", "enabled": True, "caption": "twitch: stintik"}},
    {"id": "lagoda1337", "streamer": {"channel": "lagoda1337", "enabled": True, "caption": "twitch: lagoda1337"}},
]


def apply():
    mark_dir = os.path.join(store.DATA, "campaigns")
    os.makedirs(mark_dir, exist_ok=True)
    for c in CAMPAIGNS:
        mark = os.path.join(mark_dir, c["id"] + ".done")
        if os.path.exists(mark):
            continue
        try:
            s = dict(c["streamer"])
            if c.get("banner"):
                src = os.path.join(store.RES, "ad_default", "streamer_banners", c["banner"])
                dst_dir = os.path.join(store.ROOT, "assets", "streamer_banners")
                dst = os.path.join(dst_dir, s["channel"] + os.path.splitext(c["banner"])[1])
                if os.path.exists(src):
                    os.makedirs(dst_dir, exist_ok=True)
                    if not os.path.exists(dst):
                        shutil.copyfile(src, dst)
                    s["banner"] = os.path.relpath(dst, store.ROOT).replace("\\", "/")
            lst = list(store.config().get("streamers") or [])
            cur = next((x for x in lst if x.get("channel") == s["channel"]), None)
            if cur is None:
                lst.append(s)
            else:  # уже добавлен вручную — дополняем только пустые поля
                for k, v in s.items():
                    if cur.get(k) in (None, ""):
                        cur[k] = v
            store.set_override({"streamers": lst})
            with open(mark, "w") as f:
                f.write("ok")
            extra = (" с ТЗ" if s.get("brief") else "") + (" и баннером" if c.get("banner") else "")
            store.log("Кампании", f"добавлен стример {s['channel']}{extra}")
        except Exception as e:  # noqa: BLE001
            store.log("Кампании", f"не удалось добавить {c['id']}: {e}")
