"""Build dist/PreSpool.exe with PyInstaller. Created by rhshourav.

Optional: drop a portable SumatraPDF.exe into assets/ before running this, and it
is embedded in the exe for silent printing. assets/icon.ico becomes the exe icon and the
window icon, and version_info.txt puts the author in the exe's file properties.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SUMATRA = os.path.join(ROOT, "assets", "SumatraPDF.exe")
ICON = os.path.join(ROOT, "assets", "icon.ico")
VERSION = os.path.join(ROOT, "version_info.txt")


def main():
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
