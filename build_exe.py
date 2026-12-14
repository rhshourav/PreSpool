"""Build dist/PreSpool.exe with PyInstaller. Created by rhshourav.

Nothing has to be placed by hand. If assets\\ is missing, this script creates it:
  * icon.ico / icon.png are rebuilt from the icon embedded in icon_data.py
  * the official portable SumatraPDF is downloaded (it prints silently)
Files you put in assets\\ yourself (or next to this script) are used instead.
If the download is blocked, save the portable SumatraPDF .zip into assets\\ as it is
(no unzipping needed) and build again. Set SUMATRA_URL to download from another address.
Pass --offline to skip the download.

Startup speed: a --onefile exe unpacks itself to a temp folder on every launch (a few seconds with
PyMuPDF and customtkinter inside), and again each time it relaunches itself as administrator.
`python build_exe.py --onedir` builds dist\\PreSpool\\PreSpool.exe instead, which starts almost at once.
Ship the whole dist\\PreSpool folder. UPX is never used: compressed exes start slower and trip antivirus.
"""
import base64
import glob
import importlib.util
import io
import os
import subprocess
import sys
import sysconfig
import time
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(ROOT, "assets")
VERSION = os.path.join(ROOT, "version_info.txt")
SUMATRA_URL = "https://www.sumatrapdfreader.org/dl/rel/3.6.1/SumatraPDF-3.6.1-64.zip"  # official portable build
SUMATRA_PAGE = "https://www.sumatrapdfreader.org/download-free-pdf-viewer"
ONEDIR = "--onedir" in sys.argv
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def find(pattern):
    """First match in assets\\ then next to this script. Installers are skipped."""
    for folder in (ASSETS, ROOT):
        for path in sorted(glob.glob(os.path.join(folder, pattern))):
            if "install" not in os.path.basename(path).lower():
                return path
    return None


def preflight():
    """Stop early, with a fix, if this isn't a Python that can build PreSpool."""
    if "mingw" in sysconfig.get_platform().lower():
        sys.exit(
            "This is an MSYS2/MinGW Python. pywin32 and PyMuPDF don't ship wheels for it,\n"
            "so PreSpool can't be built with it. Install the official Python from python.org\n"
            "(3.11 - 3.14), then simply run build.bat, or by hand:\n"
            "    py -3.13 -m venv venv\n"
            "    .\\venv\\Scripts\\Activate.ps1\n"
            "    python -m pip install -r requirements.txt\n"
            "    python build_exe.py"
        )
    needed = {"pymupdf": "pymupdf", "customtkinter": "customtkinter", "pywin32": "win32print",
              "pystray": "pystray", "pillow": "PIL", "pyinstaller": "PyInstaller"}
    missing = [pkg for pkg, mod in needed.items() if importlib.util.find_spec(mod) is None]
    if missing:
        sys.exit(
            f"Missing packages for {sys.executable}: {', '.join(missing)}\n"
            "Install them with:\n    python -m pip install -r requirements.txt"
        )


def exe_path():
    parts = ("dist", "PreSpool", "PreSpool.exe") if ONEDIR else ("dist", "PreSpool.exe")
    return os.path.join(ROOT, *parts)


def free_output():
    """A running PreSpool.exe (it hides in the tray) stops PyInstaller from replacing it."""
    target = exe_path()
    for attempt in range(2):
        if not os.path.exists(target):
            return
        try:
            os.remove(target)
            return
        except PermissionError:
            if attempt == 0:
                print(os.path.relpath(target, ROOT) + " is in use (PreSpool keeps running in the tray). Closing it...")
                try:
                    subprocess.run(["taskkill", "/F", "/IM", "PreSpool.exe"], capture_output=True,
                                   stdin=subprocess.DEVNULL, timeout=30)
                except (OSError, subprocess.SubprocessError):
                    pass
                time.sleep(2)
    sys.exit(
        f"Could not replace {os.path.relpath(target, ROOT)} because something still has it open.\n"
        "Quit PreSpool (tray icon > right-click > Quit) or run:  taskkill /F /IM PreSpool.exe\n"
        "If it keeps happening, pause your antivirus scan of the dist folder, then build again."
    )


def make_icons():
    if find("icon.ico") and find("icon.png"):
        return
    from PIL import Image

    import icon_data

    img = Image.open(io.BytesIO(base64.b64decode(icon_data.ICON_PNG_B64))).convert("RGBA")
    os.makedirs(ASSETS, exist_ok=True)
    if not find("icon.png"):
        img.save(os.path.join(ASSETS, "icon.png"), optimize=True)
    if not find("icon.ico"):
        img.save(os.path.join(ASSETS, "icon.ico"), sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    print("Created assets\\icon.ico and assets\\icon.png from the embedded icon.")


def sumatra_exe_from_zip(data):
    """The SumatraPDF .exe bytes inside a portable .zip. Raises if the zip is not the real thing."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        exes = [n for n in zf.namelist() if n.lower().endswith(".exe") and "install" not in n.lower()]
        if len(exes) != 1:
            raise ValueError(f"expected one .exe in the zip, found {len(exes)}")
        exe = zf.read(exes[0])
    if len(exe) < 1_000_000 or exe[:2] != b"MZ":
        raise ValueError("the file does not look like SumatraPDF")
    return exe


def save_sumatra(exe):
    os.makedirs(ASSETS, exist_ok=True)
    with open(os.path.join(ASSETS, "SumatraPDF.exe"), "wb") as f:
        f.write(exe)
    print(f"Saved assets\\SumatraPDF.exe ({len(exe) // 1024} KB).")


def unpack_local_zip():
    """Use a portable SumatraPDF .zip saved in assets\\ (or next to this script) as it is. True on success."""
    path = find("SumatraPDF*.zip")
    if not path:
        return False
    try:
        with open(path, "rb") as f:
            save_sumatra(sumatra_exe_from_zip(f.read()))
        return True
    except Exception as exc:
        print(f"Could not use {os.path.basename(path)}: {exc}")
        return False


def fetch_sumatra():
    """Download the official portable SumatraPDF into assets\\. Returns True on success."""
    for url in [u for u in (os.environ.get("SUMATRA_URL"), SUMATRA_URL) if u]:
        print(f"Downloading portable SumatraPDF from {url} ...")
        try:
            # urllib's default "Python-urllib" User-Agent is often answered with 403, so look like a browser.
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = resp.read()
            save_sumatra(sumatra_exe_from_zip(data))
            return True
        except Exception as exc:
            print(f"Could not download SumatraPDF: {exc}")
    os.makedirs(ASSETS, exist_ok=True)
    print(f"Get the 64-bit Portable (.zip) from {SUMATRA_PAGE}")
    print(f"and save it in {ASSETS} as it is (no need to unzip), then build again.")
    return False


def main():
    preflight()
    make_icons()
    if not find("SumatraPDF*.exe"):
        if not unpack_local_zip() and "--offline" not in sys.argv:
            fetch_sumatra()
    sumatra, icon, png = find("SumatraPDF*.exe"), find("icon.ico"), find("icon.png")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onedir" if ONEDIR else "--onefile", "--windowed", "--noupx",
        "--name", "PreSpool",
        "--collect-all", "customtkinter",  # themes, fonts, json assets
        "--hidden-import", "win32print",
        "--hidden-import", "win32api",
        "--hidden-import", "win32event",       # used by the "Install printer" elevation
        "--hidden-import", "win32process",
        "--hidden-import", "win32com.shell.shell",
        "--hidden-import", "pystray._win32",   # tray backend is chosen at runtime
    ]

    def bundle(path):  # "source;dest" on Windows. At runtime it lives in sys._MEIPASS/assets/
        cmd.extend(["--add-data", f"{path}{os.pathsep}assets"])

    if sumatra:
        bundle(sumatra)
        print(f"Bundling {os.path.basename(sumatra)} for silent printing.")
    else:
        print("WARNING: SumatraPDF is not bundled. Printing will fall back to the Windows 'print' command,")
        print("         which often fails (Edge cannot print silently). Save the SumatraPDF .zip into assets\\ and build again.")
    if icon:
        cmd.extend(["--icon", icon])
        bundle(icon)
    if png:
        bundle(png)
    if os.path.isfile(VERSION):
        cmd.extend(["--version-file", VERSION])
    cmd.append(os.path.join(ROOT, "app.py"))

    free_output()
    subprocess.check_call(cmd, cwd=ROOT)
    print("\nDone: " + os.path.relpath(exe_path(), ROOT))
    print("  icon:       " + ("yes" if icon else "NO"))
    print("  SumatraPDF: " + ("bundled (silent printing)" if sumatra else "NOT bundled - printing will probably fail"))


if __name__ == "__main__":
    main()
