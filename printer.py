"""PreSpool - Windows printer enumeration and silent printing.
Created by rhshourav.
"""
import glob
import os
import subprocess
import sys
import time

try:
    import win32api
    import win32print

    HAVE_WIN32 = True
except ImportError:  # lets the engine be tested off Windows
    HAVE_WIN32 = False

VIRTUAL_NAME = "PreSpool"  # the Windows printer queue that other apps print to


def resource_path(relative: str) -> str:
    """Resolve a bundled resource in dev mode and inside a PyInstaller exe."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)


def find_asset(pattern: str) -> str | None:
    """Find a bundled file (icon, SumatraPDF) in assets\\ or beside the program. Installers are skipped."""
    app_dir = os.path.dirname(
        sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
    )
    for folder in (resource_path("assets"), resource_path(""), os.path.join(app_dir, "assets"), app_dir):
        for path in sorted(glob.glob(os.path.join(folder, pattern))):
            if "install" not in os.path.basename(path).lower():
                return path
    return None


def find_sumatra() -> str | None:
    return find_asset("SumatraPDF*.exe")


def all_printers() -> list[str]:
    """Every local and network printer visible to this Windows account."""
    if not HAVE_WIN32:
        return []
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    return sorted({p[2] for p in win32print.EnumPrinters(flags)}, key=str.lower)


def list_printers() -> list[str]:
    """Real printers only. The PreSpool queue is never a valid target (it would loop)."""
    return [n for n in all_printers() if n.lower() != VIRTUAL_NAME.lower()]


def real_default_printer() -> str | None:
    """The Windows default printer, unless that is PreSpool itself."""
    name = default_printer()
    return name if name and name.lower() != VIRTUAL_NAME.lower() else None


def set_default_printer(name: str) -> None:
    if not HAVE_WIN32:
        raise RuntimeError("Needs Windows with pywin32 installed.")
    win32print.SetDefaultPrinter(name)


def default_printer() -> str | None:
    if not HAVE_WIN32:
        return None
    try:
        return win32print.GetDefaultPrinter()
    except Exception:
        return None


def print_settings(paper: str, layout: str) -> str:
    """SumatraPDF -print-settings for one job.

    Pass-through prints at actual size and lets Sumatra take the paper size and orientation from the
    job itself. For sheets PreSpool made, orientation is deliberately not listed: the PDF already carries it (see processor.py), and
    Sumatra's "portrait"/"landscape" only rotate the content, never the paper. A booklet must be
    double-sided, flipped on the short edge; that is right for landscape and portrait sheets alike.
    2-Up keeps whatever single/double-sided preference the printer has.
    """
    if layout == "Pass-through":
        return "noscale"
    options = ["fit", f"paper={paper}"]
    if layout == "Booklet":
        options.append("duplexshort")
    return ",".join(options)


def _print_with_sumatra(exe: str, pdf_path: str, printer: str, settings: str, log) -> None:
    log("Printing silently with bundled SumatraPDF...")
    result = subprocess.run(
        [exe, "-print-to", printer, "-print-settings", settings, "-silent", pdf_path],
        stdin=subprocess.DEVNULL,  # a windowed exe has no valid stdin handle
        capture_output=True,
        text=True,
        timeout=300,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"SumatraPDF exited with code {result.returncode}. {detail}")


def _print_with_shell(pdf_path: str, printer: str, log, wait_seconds: int) -> None:
    log("SumatraPDF not bundled - using the Windows 'print' verb instead.")
    original = default_printer()
    try:
        win32print.SetDefaultPrinter(printer)
        try:
            win32api.ShellExecute(0, "print", pdf_path, None, ".", 0)
        except Exception as exc:
            raise RuntimeError(
                f"Windows could not print the PDF with its default PDF app ({exc}). "
                "Rebuild with SumatraPDF bundled (build.bat does this), or make Adobe Reader the default PDF app."
            ) from exc
        # ShellExecute returns before the viewer has spooled the job, so keep the
        # temporary default printer in place until the job has had time to start.
        log(f"Waiting {wait_seconds}s for the PDF handler to spool the job...")
        time.sleep(wait_seconds)
    finally:
        if original and original != printer:
            win32print.SetDefaultPrinter(original)


def print_pdf(pdf_path: str, printer: str, log=print, fallback_wait: int = 20,
              paper: str = "A4", layout: str = "2-Up") -> None:
    if not HAVE_WIN32:
        raise RuntimeError("Printing needs Windows with pywin32 installed.")
    if printer.lower() == VIRTUAL_NAME.lower():
        raise RuntimeError("The target printer cannot be PreSpool itself. Pick the real printer in Settings.")
    exe = find_sumatra()
    if exe:
        _print_with_sumatra(exe, pdf_path, printer, print_settings(paper, layout), log)
    else:
        if layout == "Booklet":
            log("Set the printer to double-sided, flip on short edge: the Windows print command cannot.")
        _print_with_shell(pdf_path, printer, log, fallback_wait)
