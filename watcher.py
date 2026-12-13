"""PreSpool - watches the PreSpool printer's output file and forwards each job.
Created by rhshourav.

    app prints to "PreSpool"  ->  incoming.pdf appears  ->  claimed (renamed away)
    ->  imposed 2-up + flattened  ->  sent to the real printer  ->  temp files deleted
"""
import os
import shutil
import tempfile
import threading
import time
import uuid

import printer as prn
import settings
import winsetup
from processor import impose_and_flatten

TEMP_DIR = os.path.join(tempfile.gettempdir(), "PreSpool")  # processed sheets live here briefly
STABLE_SECONDS = 1.5   # file must stop changing this long before it is claimed
POLL_SECONDS = 0.5


def _remove(path: str, tries: int = 10) -> None:
    """Delete a file, retrying while the printing program still holds it."""
    for _ in range(tries):
        try:
            os.remove(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(1)


def _sweep(folder: str, max_age: float = 24 * 3600) -> None:
    """Clear leftovers from crashes or earlier runs."""
    now = time.time()
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if os.path.isfile(path) and now - os.path.getmtime(path) > max_age:
                _remove(path, tries=1)
    except OSError:
        pass


class SpoolWatcher(threading.Thread):
    def __init__(self, emit):
        """emit(level, text) is called from the worker thread; level is info, ok or error."""
        super().__init__(daemon=True, name="PreSpoolWatcher")
        self.emit = emit
        self._halt = threading.Event()  # not "_stop": Thread already uses that name

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        for folder in (winsetup.SPOOL_DIR, winsetup.JOBS_DIR, TEMP_DIR):
            os.makedirs(folder, exist_ok=True)
        _sweep(TEMP_DIR)
        _sweep(winsetup.JOBS_DIR)
        self.emit("info", f"Watching for jobs printed to '{prn.VIRTUAL_NAME}'.")
        if not prn.find_sumatra():
            self.emit("info", "SumatraPDF is not bundled, so printing uses the Windows 'print' command. "
                              "That needs Adobe Reader as the PDF app; Edge cannot print silently.")

        seen, stable_since = None, 0.0
        while not self._halt.wait(POLL_SECONDS):
            try:
                st = os.stat(winsetup.INCOMING)
            except OSError:
                seen = None
                continue
            sig, now = (st.st_size, st.st_mtime_ns), time.monotonic()
            if st.st_size == 0 or sig != seen:  # still being written
                seen, stable_since = sig, now
                continue
            if now - stable_since < STABLE_SECONDS:
                continue
            job = os.path.join(
                winsetup.JOBS_DIR, f"job_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.pdf"
            )
            try:
                os.replace(winsetup.INCOMING, job)  # fails while the spooler holds it, or if another PreSpool won
            except OSError:
                continue
            seen = None
            self._process(job)

    def _pick_printer(self, cfg: dict) -> str:
        names = prn.list_printers()  # real printers only
        wanted = cfg.get("printer")
        if wanted:
            if wanted in names:
                return wanted
            raise RuntimeError(f"Printer '{wanted}' was not found. Pick another one in Settings.")
        fallback = prn.real_default_printer()
        if fallback:
            return fallback
        raise RuntimeError("No printer chosen. Open PreSpool > Settings and pick the default printer.")

    def _process(self, job: str) -> None:
        cfg = settings.load()
        out = os.path.join(TEMP_DIR, os.path.splitext(os.path.basename(job))[0] + "_PreSpool.pdf")
        target = "the printer"
        try:
            target = self._pick_printer(cfg)
            self.emit("info", f"Job received. Preparing it for {target}...")
            impose_and_flatten(job, out, cfg["paper"], int(cfg["dpi"]), cfg["layout"] == "Booklet")
            keep = cfg.get("keep_folder")
            if keep:
                os.makedirs(keep, exist_ok=True)
                shutil.copy2(out, os.path.join(keep, f"PreSpool_{time.strftime('%Y%m%d_%H%M%S')}.pdf"))
            prn.print_pdf(out, target, lambda _msg: None)
        except Exception as exc:
            failed = os.path.join(winsetup.JOBS_DIR, "failed")
            kept = job
            try:
                os.makedirs(failed, exist_ok=True)
                kept = os.path.join(failed, os.path.basename(job))
                os.replace(job, kept)  # never lose the user's original print
            except OSError:
                kept = job
            _remove(out)
            self.emit("error", f"Job failed: {exc}  The original was kept at {kept}")
            return
        _remove(job)
        _remove(out)
        self.emit("ok", f"Sent to {target}. Temporary files removed.")
