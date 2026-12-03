#!/usr/bin/env python3
"""
build.py - package Comment Collector as a double-clickable app for THIS computer's OS.

    pip install -r requirements.txt pyinstaller
    python build.py

PyInstaller can only build for the OS it runs on, so run this once on Windows
(-> CommentCollector-Windows.exe) and once on a Mac (-> CommentCollector-macOS.zip),
or let the GitHub Actions workflow in .github/workflows/build.yml build all three.
Results are copied into site/public/downloads/ for the Firebase download page.
"""
import os
import platform
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")
OUT = os.path.join(ROOT, "site", "public", "downloads")
NAME = "CommentCollector"
SEP = ";" if sys.platform == "win32" else ":"

subprocess.run([
    sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
    "--name", NAME,
    # Windows: no console window. The app quits from its "Quit app" button, or by itself
    # a few minutes after its browser tab is closed.
    *(["--noconsole"] if sys.platform == "win32" else []),
    "--add-data", f"{os.path.join(ROOT, 'ui.html')}{SEP}.",
    "--collect-data", "playwright",          # Playwright's driver (Node + JS), no browsers
    "--distpath", DIST, "--workpath", os.path.join(ROOT, "build"), "--specpath", os.path.join(ROOT, "build"),
    os.path.join(ROOT, "app.py"),
], check=True)

os.makedirs(OUT, exist_ok=True)
if sys.platform == "win32":
    dest = os.path.join(OUT, f"{NAME}-Windows.exe")
    shutil.copy2(os.path.join(DIST, f"{NAME}.exe"), dest)
else:
    label = "macOS" if sys.platform == "darwin" else "Linux"
    exe = os.path.join(DIST, NAME)
    os.chmod(exe, 0o755)
    dest = os.path.join(OUT, f"{NAME}-{label}.zip")
    # Zip keeps the "executable" permission so people can double-click it after unzipping.
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        info = zipfile.ZipInfo(NAME)
        info.external_attr = 0o755 << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        with open(exe, "rb") as f:
            z.writestr(info, f.read())
print(f"\nBuilt {dest} ({os.path.getsize(dest) / 1e6:.0f} MB) on {platform.system()}")
