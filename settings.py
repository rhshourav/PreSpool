"""PreSpool - saved settings (%APPDATA%\\PreSpool\\settings.json).
Created by rhshourav.
"""
import json
import os

APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "PreSpool")
FILE = os.path.join(APP_DIR, "settings.json")

DEFAULTS = {
    "printer": "",                    # the real printer finished sheets are sent to
    "paper": "A4 Landscape",
    "layout": "2-Up Side-by-Side",    # or "Booklet"
    "dpi": 300,
    "watch": True,                    # watch for jobs printed to the PreSpool printer
    "autostart": False,
    "keep_folder": "",                # empty = delete processed files after printing
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(FILE, encoding="utf-8") as f:
            data = json.load(f)
        cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return cfg


def save(cfg: dict) -> None:
    os.makedirs(APP_DIR, exist_ok=True)
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, FILE)  # atomic, so the watcher never reads a half-written file
