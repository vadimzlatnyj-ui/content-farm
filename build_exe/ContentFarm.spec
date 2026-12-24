# -*- mode: python ; coding: utf-8 -*-
# Сборка: pyinstaller build_exe/ContentFarm.spec  (запускать из корня проекта на Windows)
import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

datas = [
    (os.path.join(ROOT, "config.yaml"), "."),
    (os.path.join(ROOT, ".env.example"), "."),
    (os.path.join(ROOT, "farm", "panel.html"), "farm"),
    (os.path.join(ROOT, "farm", "zalip.html"), "farm"),
    (os.path.join(ROOT, "fonts"), "fonts"),  # свободные шрифты (OFL) для надписей и субтитров
    (os.path.join(ROOT, "ad_default", "ad_midrolls"), os.path.join("ad_default", "ad_midrolls")),
    (os.path.join(ROOT, "ad_default", "ad_banners"), os.path.join("ad_default", "ad_banners")),
    (os.path.join(ROOT, "ad_default", "streamer_banners"), os.path.join("ad_default", "streamer_banners")),
]
binaries = []
hiddenimports = collect_submodules("uvicorn") + collect_submodules("farm") + ["tzdata"]

for pkg in ("faster_whisper", "ctranslate2", "onnxruntime", "av", "tokenizers", "streamlink", "yt_dlp",
            "cairo", "tzdata", "certifi", "segno", "PIL", "pystray", "webview", "clr_loader", "pythonnet"):
    try:
        d, b, h = collect_all(pkg)
    except Exception as e:  # пакет не установлен — пропускаем
        print("skip", pkg, e)
        continue
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    [os.path.join(ROOT, "run.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "torch"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ContentFarm",
    icon=os.path.join(SPECPATH, "icon.ico"),
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="ContentFarm")
