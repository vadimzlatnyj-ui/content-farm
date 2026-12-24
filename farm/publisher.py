"""Публикация по расписанию: Blotato (TikTok + YouTube) или папка ready_to_upload."""
import os
import shutil
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from . import store

API = "https://backend.blotato.com/v2"
status = {"publish": "", "next": "", "last": ""}


def _headers():
    key = os.environ.get("BLOTATO_API_KEY", "")
    if not key:
        raise RuntimeError("нет BLOTATO_API_KEY в .env")
    return {"blotato-api-key": key, "Content-Type": "application/json"}


def accounts():
    r = requests.get(f"{API}/users/me/accounts", headers=_headers(), timeout=30)
    r.raise_for_status()
    return r.json().get("items", [])


def upload(path):
    h = _headers()
    r = requests.post(f"{API}/media/uploads", headers=h, json={"filename": f"{uuid.uuid4().hex}.mp4"}, timeout=30)
    r.raise_for_status()
    j = r.json()
    with open(path, "rb") as f:
        p = requests.put(j["presignedUrl"], data=f, headers={"Content-Type": "video/mp4"}, timeout=600)
    p.raise_for_status()
    return j["publicUrl"]


def post_blotato(clip, cfg):
    pc = cfg["publish"]
    url = upload(os.path.join(store.ROOT, clip["file"]))
    from . import describe
    text = describe.for_publish(clip.get("description")) or f"{clip['title']} {clip.get('caption', '')}".strip()
    ids = []
    if pc.get("tiktok_account_id"):
        body = {"post": {"accountId": str(pc["tiktok_account_id"]),
                         "content": {"text": text, "mediaUrls": [url], "platform": "tiktok"},
                         "target": {"targetType": "tiktok",
                                    "privacyLevel": "SELF_ONLY" if pc.get("privacy") == "private" else "PUBLIC_TO_EVERYONE",
                                    "disabledComments": False, "disabledDuet": False, "disabledStitch": False,
                                    "isBrandedContent": bool(cfg.get("ad", {}).get("enabled")),
                                    "isYourBrand": False, "isAiGenerated": False}}}
        r = requests.post(f"{API}/posts", headers=_headers(), json=body, timeout=60)
        r.raise_for_status()
        ids.append(("tiktok", r.json().get("postSubmissionId")))
    if pc.get("youtube_account_id"):
        body = {"post": {"accountId": str(pc["youtube_account_id"]),
                         "content": {"text": text, "mediaUrls": [url], "platform": "youtube"},
                         "target": {"targetType": "youtube", "title": clip["title"][:95],
                                    "privacyStatus": pc.get("privacy", "public"),
                                    "shouldNotifySubscribers": False, "isMadeForKids": False}}}
        r = requests.post(f"{API}/posts", headers=_headers(), json=body, timeout=60)
        r.raise_for_status()
        ids.append(("youtube", r.json().get("postSubmissionId")))
    if not ids:
        raise RuntimeError("не указан ни один аккаунт (youtube_account_id / tiktok_account_id)")
    return ids


def publish(clip, cfg=None):
    cfg = cfg or store.config()
    service = cfg["publish"].get("service", "folder")
    try:
        if service == "blotato":
            ids = post_blotato(clip, cfg)
            store.update_clip(clip["id"], status="published", published=time.strftime("%Y-%m-%d %H:%M"),
                              published_ts=time.time(), posts=ids, error="")
        else:
            src = os.path.join(store.ROOT, clip["file"])
            from . import clipname
            dst = clipname.path_for(store.READY, clip.get("title"), clip.get("kind"), clip.get("streamer"))
            shutil.copy2(src, dst)
            with open(dst[:-4] + ".txt", "w", encoding="utf-8") as f:
                f.write((clip.get("description") or f"{clip['title']}\n{clip.get('caption', '')}") + "\n")
            store.update_clip(clip["id"], status="published", published=time.strftime("%Y-%m-%d %H:%M"),
                              published_ts=time.time(), error="")
        store.log("Публикация", f"вышел: {clip['title']}")
        status["last"] = time.strftime("%H:%M")
        return True
    except Exception as e:  # noqa: BLE001
        store.update_clip(clip["id"], status="failed", error=str(e)[:300])
        store.log("Публикация", f"ошибка «{clip['title']}»: {e}")
        return False


def slots_for(day, pc):
    """Равномерные слоты публикаций на день."""
    n = max(1, int(pc.get("per_day", 2)))
    a, b = int(pc.get("hours_from", 10)), int(pc.get("hours_to", 22))
    step = (b - a) * 60 / n
    return [day.replace(hour=a, minute=0, second=0, microsecond=0) + timedelta(minutes=step * (i + 0.5)) for i in range(n)]


def loop():
    while True:
        cfg = store.config()
        pc = cfg["publish"]
        if not pc.get("enabled"):
            status["publish"] = "выключено"
            status["next"] = ""
            time.sleep(15)
            continue
        tz = ZoneInfo(pc.get("timezone", "Europe/Moscow"))
        now = datetime.now(tz)
        slots = slots_for(now, pc)
        done = set(store.state()["slots_done"])
        due = [s for s in slots if s <= now and s.isoformat() not in done]
        upcoming = [s for s in slots if s > now] or slots_for(now + timedelta(days=1), pc)[:1]
        status["next"] = upcoming[0].strftime("%d.%m %H:%M") if upcoming else ""
        queue = [c for c in store.state()["clips"] if c["status"] == "queued"]
        status["publish"] = f"в очереди {len(queue)}"
        if due and queue:
            clip = sorted(queue, key=lambda c: c["created"])[0]
            publish(clip, cfg)
            with store._lock:
                store.state()["slots_done"].append(due[0].isoformat())
                store.state()["slots_done"] = store.state()["slots_done"][-500:]
                store.save()
        time.sleep(30)
