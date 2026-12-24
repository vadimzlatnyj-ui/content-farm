"""Проверка сборки: ролики из «_Больше_9_МБ» ужимаются настоящим ffmpeg и возвращаются в свою папку."""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from farm import fitsize, store  # noqa: E402

for i, d in (("a", 20), ("b", 60)):
    store.add_clip({"id": i, "file": f"clips/_Больше_9_МБ/тест/{i}.mp4", "duration": d, "status": "ready", "kind": "video",
                    "streamer": "тест", "title": i, "created": "", "meta": {"video_title": "т"}, "description": "т"})
assert fitsize.redo_all(only_folder=True) == 2
while fitsize.status["running"]:
    time.sleep(1)
print(fitsize.status["msg"])
bad = [ln for ln in store.LOG if "не вышло" in ln or "не получилось ужать" in ln]
for c in store.state()["clips"]:
    size = os.path.getsize(os.path.join(store.ROOT, c["file"])) / 1e6
    print(c["file"], round(size, 2), "МБ")
    if size > 9 or size < 6 or "_Больше_" in c["file"]:
        bad.append(c["file"])
sys.exit(1 if bad else 0)
