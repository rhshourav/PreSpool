"""Build dist/PreSpool.exe with PyInstaller. Created by rhshourav.

Optional: drop a portable SumatraPDF.exe into assets/ before running this, and it
is embedded in the exe for silent printing. assets/icon.ico becomes the exe icon and the
window icon, and version_info.txt puts the author in the exe's file properties.
"""
import importlib.util
import os
import subprocess
import sys
import sysconfig

ROOT = os.path.dirname(os.path.abspath(__file__))
SUMATRA = os.path.join(ROOT, "assets", "SumatraPDF.exe")
ICON = os.path.join(ROOT, "assets", "icon.ico")
VERSION = os.path.join(ROOT, "version_info.txt")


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
    needed = {"pymupdf": "pymupdf", "customtkinter": "customtkinter",
              "pywin32": "win32print", "pyinstaller": "PyInstaller"}
    missing = [pkg for pkg, mod in needed.items() if importlib.util.find_spec(mod) is None]
    if missing:
        sys.exit(
            f"Missing packages for {sys.executable}: {', '.join(missing)}\n"
            "Install them with:\n    python -m pip install -r requirements.txt"
        )


def main():
    preflight()
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--windowed",
        "--name", "PreSpool",
        "--collect-all", "customtkinter",  # themes, fonts, json assets
        "--hidden-import", "win32print",
        "--hidden-import", "win32api",
    ]
    if os.path.isfile(SUMATRA):
        # "source;dest" on Windows. At runtime it lives in sys._MEIPASS/assets/
        cmd += ["--add-data", f"{SUMATRA}{os.pathsep}assets"]
        print("Bundling assets/SumatraPDF.exe for silent printing.")
    else:
        print("NOTE: assets/SumatraPDF.exe not found. The exe will fall back to the Windows 'print' verb.")
    if os.path.isfile(ICON):
        cmd += ["--icon", ICON, "--add-data", f"{ICON}{os.pathsep}assets"]
    if os.path.isfile(VERSION):
        cmd += ["--version-file", VERSION]
    cmd.append(os.path.join(ROOT, "app.py"))

    subprocess.check_call(cmd, cwd=ROOT)
    print("\nDone: dist/PreSpool.exe")


if __name__ == "__main__":
    main()
