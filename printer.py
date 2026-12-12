"""PreSpool - Windows printer enumeration and silent printing."""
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


def resource_path(relative: str) -> str:
    """Resolve a bundled resource in dev mode and inside a PyInstaller exe."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)


def find_sumatra() -> str | None:
    """Look for SumatraPDF.exe inside the bundle, then next to the exe/script."""
    app_dir = os.path.dirname(
        sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
    )
    candidates = [
        resource_path(os.path.join("assets", "SumatraPDF.exe")),
        resource_path("SumatraPDF.exe"),
        os.path.join(app_dir, "assets", "SumatraPDF.exe"),
        os.path.join(app_dir, "SumatraPDF.exe"),
    ]
    return next((p for p in candidates if os.path.isfile(p)), None)


def list_printers() -> list[str]:
    """All local and network printers visible to this Windows account."""
    if not HAVE_WIN32:
        return []
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    return sorted({p[2] for p in win32print.EnumPrinters(flags)}, key=str.lower)


def default_printer() -> str | None:
    if not HAVE_WIN32:
        return None
    try:
        return win32print.GetDefaultPrinter()
    except Exception:
        return None


def _print_with_sumatra(exe: str, pdf_path: str, printer: str, log) -> None:
    log("Printing silently with bundled SumatraPDF...")
    result = subprocess.run(
        [exe, "-print-to", printer, "-print-settings", "landscape,fit", "-silent", pdf_path],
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
        win32api.ShellExecute(0, "print", pdf_path, None, ".", 0)
        # ShellExecute returns before the viewer has spooled the job, so keep the
        # temporary default printer in place until the job has had time to start.
        log(f"Waiting {wait_seconds}s for the PDF handler to spool the job...")
        time.sleep(wait_seconds)
    finally:
        if original and original != printer:
            win32print.SetDefaultPrinter(original)


def print_pdf(pdf_path: str, printer: str, log=print, fallback_wait: int = 20) -> None:
    if not HAVE_WIN32:
        raise RuntimeError("Printing needs Windows with pywin32 installed.")
    exe = find_sumatra()
    if exe:
        _print_with_sumatra(exe, pdf_path, printer, log)
    else:
        _print_with_shell(pdf_path, printer, log, fallback_wait)
