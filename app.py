"""PreSpool - window, tray watcher and command-line entry point.
Created by rhshourav.

    PreSpool.exe                      open the window
    PreSpool.exe file.pdf             open with a file loaded (drag a PDF onto the exe)
    PreSpool.exe --tray               start hidden in the tray and watch for prints
    PreSpool.exe --auto file.pdf ...  no window: convert and print with the saved settings
    PreSpool.exe --install-printer    (administrator) create the PreSpool printer
    PreSpool.exe --uninstall-printer  (administrator) remove it

Only one PreSpool runs at a time; the two printer commands above are the exception.
"""
import argparse
import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk
import uuid
from tkinter import filedialog, messagebox

# A --windowed exe has no console; argparse and print() must not crash.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

import customtkinter as ctk

import printer as prn
import settings
import winsetup
from processor import default_output_path, impose_and_flatten
from watcher import TEMP_DIR, SpoolWatcher, remove_file, sweep_old

try:
    import pystray
    from PIL import Image
except ImportError:  # no tray: closing the window quits instead
    pystray = None

DPIS = {"150 DPI": 150, "200 DPI": 200, "300 DPI": 300}
PAPER_FLAGS = {"a4": "A4", "letter": "Letter"}
ORIENTATION_FLAGS = {"landscape": "Landscape", "portrait": "Portrait"}
MUTED = ("gray40", "gray65")
STRONG = ("gray10", "gray90")
NO_PRINTERS = "No printers found"
AUTHOR = "rhshourav"


def describe_sheet(orientation, layout):
    """Plain-words preview of what the chosen orientation and layout produce."""
    if layout == settings.PASS_THROUGH:
        return ("Your choices in the Print dialog stay as they are: page order, orientation and paper size, "
                "at actual size. The paper, orientation and quality settings here are not used.")
    landscape = orientation == "Landscape"
    where = "side by side" if landscape else "one above the other"
    if layout == "Booklet":
        fold = "down" if landscape else "across"
        return (f"Booklet: two pages {where}, printed double-sided (flip on short edge). "
                f"Fold the stack {fold} the middle.")
    return f"Two pages {where} on each sheet. Single or double-sided follows your printer's preference."


def run_job(pdf, printer_name, paper, orientation, layout, dpi, do_print, out_dir, progress, log):
    """Convert, save, and (optionally) print one file. Used by the window and --auto.

    Printing with no keep folder is a throwaway job: the sheets are made in a temporary
    file that is deleted as soon as the printer has them. Saving, or printing with a keep
    folder, leaves the processed PDF where the person asked for it. Pass-through prints the
    file itself, so there is nothing to convert or save.
    """
    if do_print and not printer_name:
        raise RuntimeError("No printer selected.")
    if layout == settings.PASS_THROUGH:
        if not do_print:
            raise RuntimeError("Pass-through does not change the file, so there is nothing to save.")
        log(f"Passing {os.path.basename(pdf)} through to {printer_name}...")
        progress(0.5)
        prn.print_pdf(pdf, printer_name, log, layout=layout)
        log("Print job sent.")
        progress(1.0)
        return f"Sent to {printer_name}."
    temporary = bool(do_print) and not out_dir
    if temporary:
        sweep_old(TEMP_DIR)  # leftovers from a crash, or from a file that was in use earlier
        os.makedirs(TEMP_DIR, exist_ok=True)
        stem = os.path.splitext(os.path.basename(pdf))[0][:40]
        out = os.path.join(TEMP_DIR, f"{stem}_{uuid.uuid4().hex[:6]}_PreSpool.pdf")
    else:
        out = default_output_path(pdf, out_dir)
    try:
        log(f"Imposing and flattening: {paper} {orientation.lower()}, {layout}, {dpi} DPI...")
        started = time.perf_counter()
        impose_and_flatten(pdf, out, paper, dpi, layout == "Booklet", progress_callback=lambda f: progress(0.9 * f),
                           orientation=orientation)
        log(f"Sheets ready in {time.perf_counter() - started:.1f} s.")
        if not temporary:
            log(f"Saved {out}")
        if do_print:
            progress(0.92)
            log(f"Sending to {printer_name}...")
            prn.print_pdf(out, printer_name, log, paper=paper, layout=layout)
            log("Print job sent.")
        progress(1.0)
        return f"Sent to {printer_name}." if temporary else out
    finally:
        if temporary:
            if remove_file(out):
                log("Temporary files removed.")
            else:
                log("A temporary file is still in use. PreSpool removes it the next time it starts.")


def _short(path, n=52):
    return path if len(path) <= n else "..." + path[-(n - 3):]


def _set_enabled(control, enabled):
    """customtkinter only dims a disabled control's text, so grey its accent colour too."""
    theme = ctk.ThemeManager.theme
    off = ("gray55", "gray35")
    if isinstance(control, ctk.CTkSegmentedButton):
        keys, style = ("selected_color",), theme["CTkSegmentedButton"]
    else:
        keys, style = ("fg_color", "button_color"), theme["CTkOptionMenu"]
    control.configure(state="normal" if enabled else "disabled",
                      **{key: style[key] if enabled else off for key in keys})


class App(ctk.CTk):
    def __init__(self, initial_pdf=None, start_hidden=False):
        super().__init__()
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")
        self.title("PreSpool")
        self.geometry("620x760")
        self.minsize(580, 700)
        self._set_icon()
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        self.cfg = settings.load()
        self.events = queue.Queue()
        self.busy = False
        self.pdf = None
        self.printers = []
        self.watcher = None
        self.tray = None
        self.keep_folder = self.cfg["keep_folder"] or None
        self._tray_hint_shown = False

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=24, pady=(18, 6))
        ctk.CTkLabel(head, text="PreSpool", font=ctk.CTkFont(size=28, weight="bold")).pack(anchor="w")
        self.state_label = ctk.CTkLabel(head, text="", text_color=MUTED)
        self.state_label.pack(anchor="w")

        self.tabs = ctk.CTkTabview(self)
        self.tabs.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 4))
        self._build_convert(self.tabs.add("Convert"))
        self._build_settings(self.tabs.add("Settings"))

        ctk.CTkLabel(self, text=f"Created by {AUTHOR}", text_color=MUTED,
                     font=ctk.CTkFont(size=12)).grid(row=2, column=0, pady=(0, 10))

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.refresh_printers()
        self.refresh_vp_status()
        self._save()
        if initial_pdf:
            self.set_pdf(initial_pdf)
        if not prn.find_asset("icon.ico"):
            self._log("This build has no icon files. Rebuild with build.bat, which creates them automatically.")
        self._apply_watch()
        self._start_tray()
        if start_hidden and self.tray:
            self.withdraw()
        self.after(80, self._poll)

    # ---------- helpers ----------
    def _set_icon(self):
        path = prn.find_asset("icon.ico")
        if sys.platform == "win32" and path:
            self.iconbitmap(path)  # also tells customtkinter not to apply its own icon
            self.after(250, lambda: self.iconbitmap(path))  # re-apply once the window exists

    @staticmethod
    def _quiet():
        return dict(fg_color=("gray78", "gray28"), hover_color=("gray68", "gray38"), text_color=STRONG)

    @staticmethod
    def _card(parent, row):
        card = ctk.CTkFrame(parent, corner_radius=12)
        card.grid(row=row, column=0, sticky="ew", padx=4, pady=(0, 10))
        card.columnconfigure(0, weight=1)
        return card

    def _log(self, text):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    # ---------- Convert tab ----------
    def _build_convert(self, tab):
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(4, weight=1)
        bold = ctk.CTkFont(weight="bold")

        c = self._card(tab, 0)
        ctk.CTkLabel(c, text="PDF", font=bold).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 0))
        self.pdf_label = ctk.CTkLabel(c, text="No file selected", anchor="w", text_color=MUTED)
        self.pdf_label.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 14))
        ctk.CTkButton(c, text="Select PDF", width=110, command=self.pick_pdf).grid(
            row=1, column=1, padx=(0, 16), pady=(0, 14))

        self.summary = ctk.CTkLabel(tab, text="", anchor="w", justify="left", wraplength=520, text_color=MUTED)
        self.summary.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 8))

        row = ctk.CTkFrame(tab, fg_color="transparent")
        row.grid(row=2, column=0, sticky="ew", padx=4, pady=(0, 10))
        row.columnconfigure((0, 1), weight=1, uniform="act")
        self.print_btn = ctk.CTkButton(row, text="Convert & Print", height=44, font=bold,
                                       command=lambda: self.start(True))
        self.print_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.save_btn = ctk.CTkButton(row, text="Convert & Save Only", height=44,
                                      command=lambda: self.start(False), **self._quiet())
        self.save_btn.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        prog = ctk.CTkFrame(tab, fg_color="transparent")
        prog.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 8))
        prog.columnconfigure(0, weight=1)
        self.status = ctk.CTkLabel(prog, text="Ready", anchor="w")
        self.status.grid(row=0, column=0, sticky="w")
        self.progress = ctk.CTkProgressBar(prog)
        self.progress.set(0)
        self.progress.grid(row=1, column=0, sticky="ew", pady=(4, 0))

        self.log_box = ctk.CTkTextbox(tab, height=140, state="disabled")
        self.log_box.grid(row=4, column=0, sticky="nsew", padx=4, pady=(0, 4))

    # ---------- Settings tab ----------
    def _build_settings(self, tab):
        sf = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        sf.pack(fill="both", expand=True)
        sf.columnconfigure(0, weight=1)
        bold = ctk.CTkFont(weight="bold")

        # default printer
        c = self._card(sf, 0)
        ctk.CTkLabel(c, text="Default printer", font=bold).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 0))
        self.printer_var = ctk.StringVar()
        self.printer_menu = ctk.CTkOptionMenu(c, variable=self.printer_var, values=[NO_PRINTERS],
                                              dynamic_resizing=False, command=lambda _v: self._save())
        self.printer_menu.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 6))
        ctk.CTkButton(c, text="Refresh", width=90, command=self.refresh_printers, **self._quiet()).grid(
            row=1, column=1, padx=(0, 16), pady=(0, 6))
        ctk.CTkLabel(c, text="Everything printed to PreSpool is sent here. PreSpool itself is never listed.",
                     anchor="w", justify="left", wraplength=500, text_color=MUTED).grid(
            row=2, column=0, columnspan=2, sticky="w", padx=16, pady=(0, 12))

        # sheet options
        c = self._card(sf, 1)
        c.columnconfigure((0, 1), weight=1, uniform="opt")
        dpi = next((k for k, v in DPIS.items() if v == self.cfg["dpi"]), "300 DPI")
        self.paper_var = ctk.StringVar(value=self.cfg["paper"])
        self.orientation_var = ctk.StringVar(value=self.cfg["orientation"])
        self.layout_var = ctk.StringVar(value=self.cfg["layout"])
        self.dpi_var = ctk.StringVar(value=dpi)
        # Short choices are segmented buttons: every option stays visible, one click switches.
        # Layout comes first and spans the card, because Pass-through turns the other three off.
        self.sheet_options = []  # (label, control) pairs that Pass-through does not use
        for title, var, values, widget, row, col, span in [
            ("Layout", self.layout_var, settings.LAYOUTS, ctk.CTkSegmentedButton, 0, 0, 2),
            ("Paper size", self.paper_var, settings.PAPERS, ctk.CTkOptionMenu, 2, 0, 1),
            ("Orientation", self.orientation_var, settings.ORIENTATIONS, ctk.CTkSegmentedButton, 2, 1, 1),
            ("Flatten quality", self.dpi_var, DPIS, ctk.CTkOptionMenu, 4, 0, 1),
        ]:
            padx = (16, 16) if span == 2 else (16, 6) if col == 0 else (6, 16)
            label = ctk.CTkLabel(c, text=title, font=bold)
            label.grid(row=row, column=col, columnspan=span, sticky="w", padx=padx, pady=(10, 0))
            control = widget(c, variable=var, values=list(values), dynamic_resizing=False,
                             command=lambda _v: self._save())
            control.grid(row=row + 1, column=col, columnspan=span, sticky="ew", padx=padx)
            if title != "Layout":
                self.sheet_options.append((label, control))
        self.sheet_hint = ctk.CTkLabel(c, text="", anchor="w", justify="left", wraplength=500, text_color=MUTED)
        self.sheet_hint.grid(row=6, column=0, columnspan=2, sticky="w", padx=16, pady=(10, 12))

        # the PreSpool printer in Windows
        c = self._card(sf, 2)
        c.columnconfigure((0, 1), weight=1, uniform="vp")
        ctk.CTkLabel(c, text="PreSpool printer in Windows", font=bold).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(12, 0))
        self.vp_label = ctk.CTkLabel(c, text="", anchor="w", justify="left", wraplength=500, text_color=MUTED)
        self.vp_label.grid(row=1, column=0, columnspan=2, sticky="w", padx=16, pady=(0, 8))
        self.install_btn = ctk.CTkButton(c, text="Install printer", command=lambda: self._vp_task("--install-printer"))
        self.install_btn.grid(row=2, column=0, sticky="ew", padx=(16, 4), pady=(0, 6))
        self.remove_btn = ctk.CTkButton(c, text="Remove printer", command=lambda: self._vp_task("--uninstall-printer"),
                                        **self._quiet())
        self.remove_btn.grid(row=2, column=1, sticky="ew", padx=(4, 16), pady=(0, 6))
        self.test_btn = ctk.CTkButton(c, text="Send test page", command=self.send_test, **self._quiet())
        self.test_btn.grid(row=3, column=0, sticky="ew", padx=(16, 4), pady=(0, 14))
        self.default_btn = ctk.CTkButton(c, text="Set as Windows default", command=self.make_default, **self._quiet())
        self.default_btn.grid(row=3, column=1, sticky="ew", padx=(4, 16), pady=(0, 14))

        # background behaviour
        c = self._card(sf, 3)
        ctk.CTkLabel(c, text="Background", font=bold).grid(row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(12, 6))
        self.watch_var = ctk.BooleanVar(value=bool(self.cfg["watch"]))
        ctk.CTkSwitch(c, text="Send prints on automatically", variable=self.watch_var,
                      command=self._watch_changed).grid(row=1, column=0, columnspan=2, sticky="w", padx=16, pady=(0, 8))
        self.autostart_var = ctk.BooleanVar(value=winsetup.autostart_enabled())
        ctk.CTkSwitch(c, text="Start with Windows (runs in the tray)", variable=self.autostart_var,
                      command=self._autostart_changed).grid(row=2, column=0, columnspan=2, sticky="w", padx=16, pady=(0, 10))
        ctk.CTkLabel(c, text="Keep a copy of each processed PDF in", anchor="w").grid(
            row=3, column=0, columnspan=2, sticky="w", padx=16)
        self.keep_label = ctk.CTkLabel(c, text="", anchor="w")
        self.keep_label.grid(row=4, column=0, sticky="ew", padx=16, pady=(0, 14))
        bar = ctk.CTkFrame(c, fg_color="transparent")
        bar.grid(row=4, column=1, padx=(0, 16), pady=(0, 14))
        ctk.CTkButton(bar, text="Browse", width=70, command=self.pick_keep_dir, **self._quiet()).pack(side="left", padx=(0, 6))
        ctk.CTkButton(bar, text="Reset", width=60, command=self.reset_keep_dir, **self._quiet()).pack(side="left")
        self._show_keep()

    # ---------- settings handling ----------
    def _chosen_printer(self):
        name = self.printer_var.get()
        return name if name in self.printers else None

    def _save(self):
        chosen = self._chosen_printer()
        if chosen:
            self.cfg["printer"] = chosen
        self.cfg.update(
            paper=self.paper_var.get(), orientation=self.orientation_var.get(),
            layout=self.layout_var.get(), dpi=DPIS[self.dpi_var.get()],
            watch=self.watch_var.get(), autostart=self.autostart_var.get(), keep_folder=self.keep_folder or "",
        )
        try:
            settings.save(self.cfg)
        except OSError as exc:
            self._log(f"Could not save settings: {exc}")
        self._refresh_summary()

    def _refresh_summary(self):
        target = self._chosen_printer() or "(no printer chosen)"
        orientation, layout = self.orientation_var.get(), self.layout_var.get()
        passthrough = layout == settings.PASS_THROUGH
        what = ("pass-through, printed as it is" if passthrough else
                f"{self.paper_var.get()} {orientation.lower()}, {layout}, {self.dpi_var.get()}")
        self.summary.configure(text=f"Sends to {target}: {what}. Change this in Settings.")
        self.sheet_hint.configure(text=describe_sheet(orientation, layout))
        for label, control in self.sheet_options:
            label.configure(text_color=MUTED if passthrough else STRONG)
            _set_enabled(control, not passthrough)
        self._refresh_buttons()

    def _refresh_buttons(self):
        passthrough = self.layout_var.get() == settings.PASS_THROUGH
        self.print_btn.configure(text="Print" if passthrough else "Convert & Print",
                                 state="disabled" if self.busy else "normal")
        self.save_btn.configure(state="disabled" if self.busy or passthrough else "normal")

    def _refresh_state(self):
        self.state_label.configure(
            text="Watching for prints to the PreSpool printer" if self.watcher
            else "Not watching for prints (switch it on in Settings)")

    def refresh_printers(self):
        self.printers = prn.list_printers()
        self.printer_menu.configure(values=self.printers or [NO_PRINTERS])
        for candidate in (self.cfg.get("printer"), prn.real_default_printer()):
            if candidate in self.printers:
                self.printer_var.set(candidate)
                break
        else:
            self.printer_var.set(self.printers[0] if self.printers else NO_PRINTERS)
        self._refresh_summary()

    def _show_keep(self):
        if self.keep_folder:
            self.keep_label.configure(text=_short(self.keep_folder), text_color=STRONG)
        else:
            self.keep_label.configure(text="Nowhere (temporary files are deleted)", text_color=MUTED)

    def pick_keep_dir(self):
        folder = filedialog.askdirectory(title="Choose a folder for processed PDFs")
        if folder:
            self.keep_folder = folder
            self._show_keep()
            self._save()

    def reset_keep_dir(self):
        self.keep_folder = None
        self._show_keep()
        self._save()

    # ---------- watcher + tray ----------
    def _apply_watch(self):
        if self.watch_var.get() and not self.watcher:
            self.watcher = SpoolWatcher(lambda level, text: self.events.put(("watch", level, text)))
            self.watcher.start()
        elif not self.watch_var.get() and self.watcher:
            self.watcher.stop()
            self.watcher = None
        self._refresh_state()

    def _watch_changed(self):
        self._save()
        self._apply_watch()

    def _toggle_watch(self):
        self.watch_var.set(not self.watch_var.get())
        self._watch_changed()

    def _autostart_changed(self):
        try:
            winsetup.set_autostart(self.autostart_var.get())
        except Exception as exc:
            self.autostart_var.set(not self.autostart_var.get())
            self._log(f"Could not change the start-up setting: {exc}")
        self._save()

    def _start_tray(self):
        if pystray is None:
            return
        try:
            image = self._tray_image()
            call = lambda fn: (lambda: self.events.put(("call", fn)))  # tray thread -> main thread
            menu = pystray.Menu(
                pystray.MenuItem("Open PreSpool", call(self.show_window), default=True),
                pystray.MenuItem("Send prints on automatically", call(self._toggle_watch),
                                 checked=lambda item: self.watcher is not None),
                pystray.MenuItem("Quit", call(self.quit_app)),
            )
            self.tray = pystray.Icon("PreSpool", image, "PreSpool", menu)
            self.tray.run_detached()
        except Exception as exc:
            self.tray = None
            self._log(f"Tray icon unavailable: {exc}")

    @staticmethod
    def _tray_image():
        for name in ("icon.png", "icon.ico"):
            path = prn.find_asset(name)
            if path:
                return Image.open(path)
        return Image.new("RGB", (64, 64), (30, 90, 160))  # plain square: the tray still works without the artwork

    def _notify(self, text):
        if self.tray:
            try:
                self.tray.notify(text, "PreSpool")
            except Exception:
                pass

    def show_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def _on_close(self):
        if self.tray and self.watcher:
            self.withdraw()  # keep watching from the tray
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self._notify("PreSpool is still running here. Right-click the icon to quit.")
        else:
            self.quit_app()

    def quit_app(self):
        if self.watcher:
            self.watcher.stop()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.destroy()

    # ---------- PreSpool printer in Windows ----------
    def refresh_vp_status(self):
        exists = winsetup.printer_exists()
        self.vp_label.configure(
            text=f'Installed. Choose "{prn.VIRTUAL_NAME}" in any program\'s Print dialog.' if exists
            else "Not installed yet. Install it once (Windows asks for administrator permission).")
        self.install_btn.configure(state="disabled" if exists else "normal")
        for btn in (self.remove_btn, self.test_btn, self.default_btn):
            btn.configure(state="normal" if exists else "disabled")

    def _vp_task(self, flag):
        for btn in (self.install_btn, self.remove_btn):
            btn.configure(state="disabled")
        self._log("Windows will ask for administrator permission...")
        threading.Thread(target=self._vp_worker, args=(flag,), daemon=True).start()

    def _vp_worker(self, flag):
        try:
            code, err = winsetup.run_elevated(flag), ""
        except Exception as exc:
            code, err = -2, str(exc)
        self.events.put(("call", lambda: self._vp_done(flag, code, err)))

    def _vp_done(self, flag, code, err):
        self.refresh_printers()
        self.refresh_vp_status()
        what = "installed" if flag == "--install-printer" else "removed"
        if code == 0:
            self._log(f"The PreSpool printer was {what}.")
        elif code == -1:
            self._log("Cancelled: administrator permission was not given.")
        else:
            self._log("That did not work: " + (err or winsetup.read_install_log() or f"exit code {code}"))

    def send_test(self):
        if not self.watcher:
            self._log("Switch on 'Send prints on automatically' first, so the test page is picked up.")
            return
        try:
            winsetup.send_test_page()
            self._log(f"Test page sent to PreSpool. It should reach {self._chosen_printer() or 'your printer'} shortly. "
                      "If a Save As window appears instead, tell the developer.")
        except Exception as exc:
            self._log(f"Could not send the test page: {exc}")

    def make_default(self):
        try:
            prn.set_default_printer(prn.VIRTUAL_NAME)
            self._log('"PreSpool" is now the Windows default printer. If Windows changes it back, turn off '
                      '"Let Windows manage my default printer" in Settings > Printers & scanners.')
        except Exception as exc:
            self._log(f"Could not set the default printer: {exc}")

    # ---------- Convert tab actions ----------
    def pick_pdf(self):
        path = filedialog.askopenfilename(title="Select PDF", filetypes=[("PDF files", "*.pdf")])
        if path:
            self.set_pdf(path)

    def set_pdf(self, path):
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            self._log(f"File not found: {path}")
            return
        self.pdf = path
        self.pdf_label.configure(text=_short(path), text_color=STRONG)
        self._log(f"Loaded {os.path.basename(path)}")

    def _set_busy(self, busy):
        self.busy = busy
        self._refresh_buttons()

    def start(self, do_print):
        if self.busy:
            return
        if not self.pdf:
            messagebox.showwarning("PreSpool", "Select a PDF first.")
            return
        name = self._chosen_printer()
        if do_print and not name:
            messagebox.showwarning("PreSpool", "No printer chosen. Pick one in Settings, or use Convert & Save Only.")
            return
        args = (self.pdf, name, self.paper_var.get(), self.orientation_var.get(),
                self.layout_var.get(), DPIS[self.dpi_var.get()], do_print, self.keep_folder)
        self._set_busy(True)
        self.progress.set(0)
        self.status.configure(text="Working...")
        threading.Thread(target=self._worker, args=args, daemon=True).start()

    def _worker(self, *args):
        put = self.events.put
        try:
            out = run_job(*args, progress=lambda f: put(("progress", f)), log=lambda s: put(("log", s)))
            put(("done", True, out))
        except Exception as exc:  # report every failure in the UI instead of dying silently
            put(("done", False, str(exc)))

    def _poll(self):
        try:
            while True:
                ev = self.events.get_nowait()
                try:
                    kind = ev[0]
                    if kind == "progress":
                        self.progress.set(ev[1])
                    elif kind == "log":
                        self._log(ev[1])
                    elif kind == "watch":
                        self._log(ev[2])
                        if ev[1] in ("ok", "error"):
                            self._notify(ev[2])
                    elif kind == "call":
                        ev[1]()
                    else:  # done
                        ok, msg = ev[1], ev[2]
                        self._set_busy(False)
                        self.status.configure(text="Done" if ok else "Failed")
                        self._log(f"Finished: {msg}" if ok else f"Error: {msg}")
                except Exception as exc:  # one bad event must not stop the loop
                    self._log(f"Internal error: {exc}")
        except queue.Empty:
            pass
        self.after(80, self._poll)


# ---------- command line ----------
def parse_args():
    p = argparse.ArgumentParser(prog="PreSpool")
    p.add_argument("pdfs", nargs="*", help="PDF file(s)")
    p.add_argument("--tray", action="store_true", help="start hidden in the tray and watch for prints")
    p.add_argument("--auto", action="store_true", help="skip the window; convert and print")
    p.add_argument("--save-only", action="store_true", help="with --auto: do not print")
    p.add_argument("--printer", help="with --auto: printer name (default: the saved one)")
    p.add_argument("--paper", choices=list(PAPER_FLAGS), help="default: the saved one")
    p.add_argument("--orientation", choices=list(ORIENTATION_FLAGS), help="default: the saved one")
    p.add_argument("--booklet", action="store_true")
    p.add_argument("--pass-through", action="store_true", help="with --auto: print the file as it is")
    p.add_argument("--dpi", type=int, choices=list(DPIS.values()), help="default: the saved one")
    p.add_argument("--out-dir", help="output folder (default: next to the original)")
    p.add_argument("--install-printer", action="store_true", help="(administrator) create the PreSpool printer")
    p.add_argument("--uninstall-printer", action="store_true", help="(administrator) remove it")
    args, _ = p.parse_known_args()
    return args


def run_headless(args, pdfs):
    cfg = settings.load()
    name = args.printer or cfg["printer"] or prn.real_default_printer()
    paper = PAPER_FLAGS[args.paper] if args.paper else cfg["paper"]
    orientation = ORIENTATION_FLAGS[args.orientation] if args.orientation else cfg["orientation"]
    layout = settings.PASS_THROUGH if args.pass_through else "Booklet" if args.booklet else cfg["layout"]
    dpi = args.dpi or int(cfg["dpi"])
    out_dir = args.out_dir or cfg["keep_folder"] or None

    root = tk.Tk()
    root.title("PreSpool")
    root.geometry("320x90")
    tk.Label(root, text="PreSpool is working...\nThis window closes when it is done.", pady=22).pack()
    root.update()

    errors = []
    for pdf in pdfs:
        try:
            run_job(pdf, name, paper, orientation, layout, dpi, not args.save_only, out_dir,
                    lambda f: None, lambda s: None)
        except Exception as exc:
            errors.append(f"{os.path.basename(pdf)}: {exc}")
        root.update()

    root.withdraw()
    if errors:
        messagebox.showerror("PreSpool", "\n".join(errors), parent=root)
    else:
        verb = "saved" if args.save_only else "sent to " + (name or "the printer")
        messagebox.showinfo("PreSpool", f"{len(pdfs)} file(s) {verb}.", parent=root)
    root.destroy()


def main():
    if sys.platform == "win32":
        try:  # own taskbar identity, so the taskbar shows PreSpool's icon and not Python's
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("rhshourav.PreSpool")
        except Exception:
            pass
    args = parse_args()
    if args.install_printer:
        sys.exit(winsetup.install_printer())
    if args.uninstall_printer:
        sys.exit(winsetup.uninstall_printer())
    # Checked after the printer commands: the running window starts those as a second, elevated copy.
    if not winsetup.claim_single_instance():
        if not args.tray:  # a start at sign-in stays quiet
            winsetup.tell_already_running()
        sys.exit(1)
    pdfs = [p for p in args.pdfs if p.lower().endswith(".pdf")]
    if args.auto and pdfs:
        run_headless(args, pdfs)
    else:
        App(pdfs[0] if pdfs else None, start_hidden=args.tray).mainloop()


if __name__ == "__main__":
    main()
