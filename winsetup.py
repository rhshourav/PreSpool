"""PreSpool - Windows integration: the PreSpool printer queue, elevation, autostart.
Created by rhshourav.

The "PreSpool" printer is a normal Windows queue that uses the built-in
"Microsoft Print To PDF" driver, but its port is a fixed file path. Every job
printed to it is therefore written silently (no Save As box) to INCOMING,
where the watcher picks it up.
"""
import os
import subprocess
import sys

import printer as prn

try:
    import winreg
except ImportError:  # not Windows
    winreg = None

PROGRAMDATA = os.environ.get("ProgramData", r"C:\ProgramData")
ROOT_DIR = os.path.join(PROGRAMDATA, "PreSpool")
SPOOL_DIR = os.path.join(ROOT_DIR, "spool")
JOBS_DIR = os.path.join(ROOT_DIR, "jobs")          # same volume as SPOOL_DIR: renames are atomic
INCOMING = os.path.join(SPOOL_DIR, "incoming.pdf")  # also the port name of the PreSpool printer
INSTALL_LOG = os.path.join(ROOT_DIR, "install.log")
DRIVER = "Microsoft Print To PDF"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
INSTANCE_MUTEX = r"Local\rhshourav.PreSpool"  # "Local" = one per signed-in Windows user
_instance_handle = None

_INSTALL_PS = r"""
$ErrorActionPreference = 'Stop'
$name = '@NAME@'; $port = '@PORT@'; $driver = '@DRIVER@'
if (-not (Get-PrinterDriver -Name $driver -ErrorAction SilentlyContinue)) {
    Enable-WindowsOptionalFeature -Online -FeatureName 'Printing-PrintToPDFServices-Features' -NoRestart | Out-Null
    if (-not (Get-PrinterDriver -Name $driver -ErrorAction SilentlyContinue)) {
        throw ('The ' + $driver + ' driver is missing. Turn on Microsoft Print to PDF in Windows Features, restart, then try again.')
    }
}
if (-not (Get-PrinterPort -Name $port -ErrorAction SilentlyContinue)) { Add-PrinterPort -Name $port }
if (Get-Printer -Name $name -ErrorAction SilentlyContinue) { Set-Printer -Name $name -PortName $port } else { Add-Printer -Name $name -DriverName $driver -PortName $port }
"""

_UNINSTALL_PS = r"""
$ErrorActionPreference = 'Stop'
$name = '@NAME@'; $port = '@PORT@'
if (Get-Printer -Name $name -ErrorAction SilentlyContinue) { Remove-Printer -Name $name }
if (Get-PrinterPort -Name $port -ErrorAction SilentlyContinue) { Remove-PrinterPort -Name $port }
"""


def printer_exists() -> bool:
    return prn.VIRTUAL_NAME.lower() in (n.lower() for n in prn.all_printers())


def _write_log(text: str) -> None:
    try:
        with open(INSTALL_LOG, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass


def read_install_log() -> str:
    try:
        with open(INSTALL_LOG, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _powershell(script: str) -> None:
    script = (script.replace("@NAME@", prn.VIRTUAL_NAME)
                    .replace("@PORT@", INCOMING.replace("'", "''"))
                    .replace("@DRIVER@", DRIVER))
    path = os.path.join(ROOT_DIR, "vp_setup.ps1")
    try:
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write(script)
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", path],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300, creationflags=NO_WINDOW,
        )
    finally:
        try:
            os.remove(path)  # a throwaway script: never leave it behind, whatever happened
        except OSError:
            pass
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"PowerShell exited with code {r.returncode}")


def _admin_task(label: str, script: str) -> int:
    """Runs inside the elevated process. Returns the process exit code."""
    try:
        os.makedirs(SPOOL_DIR, exist_ok=True)
        os.makedirs(JOBS_DIR, exist_ok=True)
        # Let normal users create, rename and delete files here. The spooler writes
        # incoming.pdf, and the watcher (running as the user) has to move it away.
        subprocess.run(["icacls", ROOT_DIR, "/grant", "*S-1-5-32-545:(OI)(CI)M", "/T", "/C", "/Q"],
                       stdin=subprocess.DEVNULL, capture_output=True, creationflags=NO_WINDOW)
        _powershell(script)
        _write_log(f"{label}: OK")
        return 0
    except Exception as exc:
        _write_log(f"{label} failed: {exc}")
        return 1


def install_printer() -> int:
    return _admin_task("Install", _INSTALL_PS)


def uninstall_printer() -> int:
    return _admin_task("Remove", _UNINSTALL_PS)


def run_elevated(flag: str) -> int:
    """Relaunch this program as administrator with one flag and wait for it.

    Returns its exit code, or -1 if the user declined the UAC prompt.
    """
    import pywintypes
    import win32api
    import win32event
    import win32process
    from win32com.shell import shell, shellcon

    params = flag if getattr(sys, "frozen", False) else f'"{os.path.abspath(sys.argv[0])}" {flag}'
    try:
        info = shell.ShellExecuteEx(
            fMask=shellcon.SEE_MASK_NOCLOSEPROCESS, lpVerb="runas",
            lpFile=sys.executable, lpParameters=params, nShow=0,
        )
    except pywintypes.error as exc:
        if exc.winerror == 1223:  # ERROR_CANCELLED
            return -1
        raise
    handle = info["hProcess"]
    win32event.WaitForSingleObject(handle, 5 * 60 * 1000)
    code = win32process.GetExitCodeProcess(handle)
    win32api.CloseHandle(handle)
    return code


def send_test_page() -> None:
    """Windows' own test page, printed to the PreSpool queue."""
    subprocess.Popen(["rundll32.exe", "printui.dll,PrintUIEntry", "/k", f"/n{prn.VIRTUAL_NAME}"],
                     creationflags=NO_WINDOW)


# ---------- one instance at a time ----------
def claim_single_instance() -> bool:
    """True if no other PreSpool is running for this user (and this one now holds the claim).

    A named mutex rather than a lock file: Windows frees it when the process ends, however it
    ends, so a crash can never leave PreSpool locked out.
    """
    global _instance_handle
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    ctypes.set_last_error(0)
    _instance_handle = kernel32.CreateMutexW(None, False, INSTANCE_MUTEX)  # held until the process exits
    # 183 = ERROR_ALREADY_EXISTS. 5 = ERROR_ACCESS_DENIED: the other copy is running as administrator.
    return ctypes.get_last_error() not in (183, 5)


def tell_already_running() -> None:
    """A plain Windows message box: the refused copy never builds a window of its own."""
    import ctypes

    ctypes.windll.user32.MessageBoxW(
        None,
        "PreSpool is already running.\n\n"
        "Use the open window, or the icon next to the clock (it may be behind the ^ arrow).",
        "PreSpool",
        0x40 | 0x10000,  # information icon, brought to the front
    )


# ---------- start with Windows ----------
def _autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --tray'
    return f'"{sys.executable}" "{os.path.abspath(sys.argv[0])}" --tray'


def autostart_enabled() -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, "PreSpool")
        return True
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    if winreg is None:
        raise RuntimeError("Needs Windows.")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, "PreSpool", 0, winreg.REG_SZ, _autostart_command())
        else:
            try:
                winreg.DeleteValue(key, "PreSpool")
            except FileNotFoundError:
                pass
