"""PreSpool - saved settings (%APPDATA%\\PreSpool\\settings.json).
Created by rhshourav.
"""
import json
import os

APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "PreSpool")
FILE = os.path.join(APP_DIR, "settings.json")

PAPERS = ("A4", "Letter")
ORIENTATIONS = ("Landscape", "Portrait")
PASS_THROUGH = "Pass-through"         # print each job as the Print dialog set it up: no imposing or flattening
LAYOUTS = ("2-Up", "Booklet", PASS_THROUGH)

DEFAULTS = {
    "printer": "",                    # the real printer finished sheets are sent to
    "paper": "A4",                    # one of PAPERS
    "orientation": "Landscape",       # how the finished sheet is turned: one of ORIENTATIONS
    "layout": "2-Up",                 # one of LAYOUTS
    "dpi": 300,
    "watch": True,                    # watch for jobs printed to the PreSpool printer
    "autostart": False,
    "keep_folder": "",                # empty = delete processed files after printing
}


def _normalise(cfg: dict) -> dict:
    """Upgrade values saved by 1.0 ("A4 Landscape", "2-Up Side-by-Side") and drop unknown ones."""
    cfg["paper"] = str(cfg["paper"]).split(" ")[0]
    if cfg["layout"] == "2-Up Side-by-Side":
        cfg["layout"] = "2-Up"
    for key, allowed in (("paper", PAPERS), ("orientation", ORIENTATIONS), ("layout", LAYOUTS)):
        if cfg[key] not in allowed:
            cfg[key] = DEFAULTS[key]
    return cfg


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(FILE, encoding="utf-8") as f:
            data = json.load(f)
        cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return _normalise(cfg)


def save(cfg: dict) -> None:
    os.makedirs(APP_DIR, exist_ok=True)
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, FILE)  # atomic, so the watcher never reads a half-written file
