"""PreSpool - watches the PreSpool printer's output file and forwards each job.
Created by rhshourav.

    app prints to "PreSpool"  ->  incoming.pdf appears  ->  claimed (renamed away)
    ->  imposed 2-up + flattened  ->  sent to the real printer  ->  temp files deleted

Three stages run on their own threads, so a job is picked up the moment it is
complete, whatever the previous job is still doing:

    claim (polls every 30 ms)  ->  prepare (impose + flatten)  ->  print (SumatraPDF)

While job N is being printed, job N+1 is already being prepared. Claiming
quickly also matters for correctness: the printer's port is one fixed file, so
a job that is not claimed before the next one is printed can be overwritten.
"""
import os
import queue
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
IDLE_POLL = 0.1        # nothing in the spool folder yet (the stat of a missing file is ~10 microseconds)
BUSY_POLL = 0.03       # a job is being written: look often, so it is claimed the moment it is complete
SETTLE_SECONDS = 0.75  # only for a file without a PDF end marker: how long it must stop changing
RETRY_SECONDS = 5      # how often temp files that were still in use are tried again


def remove_file(path: str, tries: int = 10, delay: float = 0.2) -> bool:
    """Delete a file, retrying while the printing program (or a virus scanner) still holds it.

    True if the file is gone (or was never there), False if something still has it open.
    """
    for attempt in range(tries):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt < tries - 1:
                time.sleep(delay)
    return False


def sweep_old(folder: str, max_age: float = 24 * 3600) -> None:
    """Clear leftovers from crashes or earlier runs."""
    now = time.time()
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if os.path.isfile(path) and now - os.path.getmtime(path) > max_age:
                remove_file(path, tries=1)
    except OSError:
        pass


def _has_eof(path: str) -> bool | None:
    """True if the file ends like a finished PDF, False if not, None if it cannot be read right now."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - 2048))
            return b"%%EOF" in f.read()
    except OSError:
        return None  # the spooler still has it open


def _link_or_copy(source: str, dest: str) -> None:
    """A hard link is instant; a copy is the fallback (other drive, FAT, share)."""
    try:
        os.link(source, dest)
    except OSError:
        shutil.copy2(source, dest)


def _keep_copy(pdf: str, folder: str) -> None:
    """Save a copy of the PDF that goes to the printer."""
    os.makedirs(folder, exist_ok=True)
    base = os.path.join(folder, f"PreSpool_{time.strftime('%Y%m%d_%H%M%S')}")
    dest, n = base + ".pdf", 1
    while os.path.exists(dest):  # two jobs in the same second must not overwrite each other
        n += 1
        dest = f"{base}_{n}.pdf"
    _link_or_copy(pdf, dest)


class SpoolWatcher(threading.Thread):
    def __init__(self, emit):
        """emit(level, text) is called from worker threads; level is info, ok or error."""
        super().__init__(daemon=True, name="PreSpoolWatcher")
        self.emit = emit
        self._halt = threading.Event()   # not "_stop": Thread already uses that name
        self._todo = queue.Queue()       # claimed originals waiting to be imposed
        self._ready = queue.Queue()      # flattened jobs waiting for the printer
        self._stuck = []                 # temp files that were still in use when we tried to delete them
        self._stuck_lock = threading.Lock()
        self._stuck_checked = 0.0

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        for folder in (winsetup.SPOOL_DIR, winsetup.JOBS_DIR, TEMP_DIR):
            os.makedirs(folder, exist_ok=True)
        sweep_old(TEMP_DIR)
        sweep_old(winsetup.JOBS_DIR)
        self.emit("info", f"Watching for jobs printed to '{prn.VIRTUAL_NAME}'.")
        if not prn.find_sumatra():
            self.emit("info", "SumatraPDF is not bundled, so printing uses the Windows 'print' command. "
                              "That needs Adobe Reader as the PDF app; Edge cannot print silently. "
                              "Paper size and booklet double-sided printing then come from the printer's preferences.")
        threading.Thread(target=self._prepare_loop, daemon=True, name="PreSpoolPrepare").start()
        threading.Thread(target=self._print_loop, daemon=True, name="PreSpoolPrint").start()
        try:
            self._claim_loop()
        finally:
            self._todo.put(None)  # the stages finish what they already have, then stop

    # ---------- stage 1: claim ----------
    def _claim_loop(self) -> None:
        incoming = winsetup.INCOMING
        seen, changed_at, wait, fails = None, 0.0, IDLE_POLL, 0
        while not self._halt.wait(wait):
            try:
                st = os.stat(incoming)
            except OSError:
                seen, wait, fails = None, IDLE_POLL, 0
                continue
            wait = BUSY_POLL
            sig, now = (st.st_size, st.st_mtime_ns), time.monotonic()
            if st.st_size == 0 or sig != seen:  # new, empty, or still growing
                seen, changed_at = sig, now
                continue
            finished = _has_eof(incoming)
            if finished is None or (not finished and now - changed_at < SETTLE_SECONDS):
                continue
            job = os.path.join(
                winsetup.JOBS_DIR, f"job_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.pdf"
            )
            try:
                os.replace(incoming, job)  # fails while the spooler holds it, or if another PreSpool won
            except OSError:
                fails += 1
                wait = min(BUSY_POLL * 2 ** fails, 1.0)  # back off if it keeps failing
                continue
            seen, wait, fails = None, BUSY_POLL, 0
            self._todo.put(job)

    # ---------- stage 2: impose + flatten ----------
    def _prepare_loop(self) -> None:
        while True:
            job = self._todo.get()
            if job is None:
                self._ready.put(None)
                return
            self._prepare(job)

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

    def _prepare(self, job: str) -> None:
        out = os.path.join(TEMP_DIR, os.path.splitext(os.path.basename(job))[0] + "_PreSpool.pdf")
        try:
            cfg = settings.load()
            os.makedirs(TEMP_DIR, exist_ok=True)  # Disk Cleanup can remove it while PreSpool is running
            target = self._pick_printer(cfg)
            layout = cfg["layout"]
            started = time.perf_counter()
            if layout == settings.PASS_THROUGH:
                self.emit("info", f"Job received. Passing it through to {target} as printed...")
                _link_or_copy(job, out)  # same pipeline as other jobs: print, clean up, keep on failure
            else:
                self.emit("info", f"Job received. Preparing {layout}, {cfg['paper']} "
                                  f"{cfg['orientation'].lower()} for {target}...")
                impose_and_flatten(job, out, cfg["paper"], int(cfg["dpi"]), layout == "Booklet",
                                   orientation=cfg["orientation"])
            seconds = time.perf_counter() - started
            keep = cfg.get("keep_folder")
            if keep:
                _keep_copy(out, keep)
        except Exception as exc:
            self._fail(job, out, exc)
            return
        # paper and layout travel with the job, so a settings change cannot split it from its sheets
        self._ready.put((job, out, target, seconds, cfg["paper"], layout))

    # ---------- stage 3: print + clean up ----------
    def _print_loop(self) -> None:
        while True:
            try:
                item = self._ready.get(timeout=RETRY_SECONDS)
            except queue.Empty:
                self._retry_stuck()
                continue
            if item is None:
                break
            self._send(*item)
            self._retry_stuck()
        self._retry_stuck(force=True)  # one last try before the watcher stops

    def _send(self, job: str, out: str, target: str, seconds: float, paper: str, layout: str) -> None:
        try:
            prn.print_pdf(out, target, lambda _msg: None, paper=paper, layout=layout)
        except Exception as exc:
            self._fail(job, out, exc)
            return
        if self._discard(job, out):
            self.emit("ok", f"Sent to {target} (prepared in {seconds:.1f} s). Temporary files removed.")
        else:
            self.emit("ok", f"Sent to {target} (prepared in {seconds:.1f} s). "
                            "A temporary file is still in use and will be removed shortly.")

    def _fail(self, job: str, out: str, exc: Exception) -> None:
        failed = os.path.join(winsetup.JOBS_DIR, "failed")
        try:
            os.makedirs(failed, exist_ok=True)
            kept = os.path.join(failed, os.path.basename(job))
            os.replace(job, kept)  # never lose the user's original print
        except OSError:
            kept = job
        self._discard(out)
        self.emit("error", f"Job failed: {exc}  The original was kept at {kept}")

    def _discard(self, *paths: str) -> bool:
        """Delete temp files. A short grace period for virus scanners; anything still in use is
        remembered and retried later, so the next job never waits for it."""
        done = True
        for path in paths:
            if not remove_file(path, tries=3, delay=0.1):
                with self._stuck_lock:
                    self._stuck.append(path)
                done = False
        return done

    def _retry_stuck(self, force: bool = False) -> None:
        with self._stuck_lock:
            now = time.monotonic()
            if not self._stuck or (not force and now - self._stuck_checked < RETRY_SECONDS):
                return
            self._stuck_checked = now
            self._stuck = [p for p in self._stuck if not remove_file(p, tries=1)]
