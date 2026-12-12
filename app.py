"""PreSpool - minimalist UI + command-line entry point.
Created by rhshourav.

Usage:
    PreSpool.exe                      open the window
    PreSpool.exe file.pdf             open the window with the file loaded
                                      (drag a PDF onto the exe, or use SendTo)
    PreSpool.exe --auto file.pdf ...  no window: convert and print with defaults
"""
import argparse
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox

# A --windowed exe has no console; argparse and print() must not crash.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

import customtkinter as ctk

import printer as prn
from processor import PAPER_SIZES, default_output_path, impose_and_flatten

LAYOUTS = {"2-Up Side-by-Side": False, "Booklet": True}
DPIS = {"150 DPI": 150, "200 DPI": 200, "300 DPI": 300}
PAPER_FLAGS = {"a4": "A4 Landscape", "letter": "Letter Landscape"}
MUTED = ("gray40", "gray65")
NO_PRINTERS = "No printers found"
AUTHOR = "rhshourav"


def run_job(pdf, printer_name, paper, booklet, dpi, do_print, out_dir, progress, log):
    """Convert, save, and (optionally) print. Shared by the UI and --auto mode."""
    out = default_output_path(pdf, out_dir)
    log(f"Imposing and flattening at {dpi} DPI...")
    impose_and_flatten(
        pdf, out, paper, dpi, booklet, progress_callback=lambda f: progress(0.9 * f)
    )
    log(f"Saved {out}")
    if do_print:
        if not printer_name:
            raise RuntimeError("No printer selected.")
        progress(0.92)
        log(f"Sending to {printer_name}...")
        prn.print_pdf(out, printer_name, log)
        log("Print job sent.")
    progress(1.0)
    return out


def _short(path, n=52):
    return path if len(path) <= n else "..." + path[-(n - 3):]


class App(ctk.CTk):
    def __init__(self, initial_pdf=None):
        super().__init__()
        ctk.set_appearance_mode("system")
        ctk.set_default_color_theme("blue")
        self.title("PreSpool")
        self.geometry("580x730")
        self.minsize(540, 690)
        self._set_icon()
        self.columnconfigure(0, weight=1)
        self.rowconfigure(7, weight=1)

        self.events = queue.Queue()
        self.busy = False
        self.pdf = None
        self.out_dir = None
        self.printers = []

        self._build()
        self.refresh_printers()
        if initial_pdf:
            self.set_pdf(initial_pdf)
        self.after(80, self._poll)

    def _set_icon(self):
        path = prn.resource_path(os.path.join("assets", "icon.ico"))
        if sys.platform == "win32" and os.path.isfile(path):
            # customtkinter applies its own icon ~200 ms after start-up, so set ours after that
            self.after(250, lambda: self.iconbitmap(path))

    # ---------- layout ----------
    def _card(self, row):
        card = ctk.CTkFrame(self, corner_radius=12)
        card.grid(row=row, column=0, sticky="ew", padx=20, pady=(0, 12))
        card.columnconfigure(0, weight=1)
        return card

    def _build(self):
        bold = ctk.CTkFont(weight="bold")

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=24, pady=(20, 14))
        ctk.CTkLabel(head, text="PreSpool", font=ctk.CTkFont(size=28, weight="bold")).pack(anchor="w")
        ctk.CTkLabel(
            head, text="Prepare a PDF as 2 pages per sheet, then print it without blank pages.",
            text_color=MUTED,
        ).pack(anchor="w")

        # PDF
        c = self._card(1)
        ctk.CTkLabel(c, text="PDF", font=bold).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 0))
        self.pdf_label = ctk.CTkLabel(c, text="No file selected", anchor="w", text_color=MUTED)
        self.pdf_label.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 14))
        ctk.CTkButton(c, text="Select PDF", width=110, command=self.pick_pdf).grid(
            row=1, column=1, padx=(0, 16), pady=(0, 14)
        )

        # Printer
        c = self._card(2)
        ctk.CTkLabel(c, text="Printer", font=bold).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 0))
        self.printer_var = ctk.StringVar()
        self.printer_menu = ctk.CTkOptionMenu(c, variable=self.printer_var, values=[NO_PRINTERS], dynamic_resizing=False)
        self.printer_menu.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 14))
        ctk.CTkButton(c, text="Refresh", width=110, command=self.refresh_printers, **self._quiet()).grid(
            row=1, column=1, padx=(0, 16), pady=(0, 14)
        )

        # Options
        c = self._card(3)
        c.columnconfigure((0, 1, 2), weight=1, uniform="opt")
        self.paper_var = ctk.StringVar(value="A4 Landscape")
        self.layout_var = ctk.StringVar(value="2-Up Side-by-Side")
        self.dpi_var = ctk.StringVar(value="300 DPI")
        for col, (title, var, values) in enumerate([
            ("Paper size", self.paper_var, list(PAPER_SIZES)),
            ("Layout", self.layout_var, list(LAYOUTS)),
            ("Flatten quality", self.dpi_var, list(DPIS)),
        ]):
            ctk.CTkLabel(c, text=title, font=bold).grid(row=0, column=col, sticky="w", padx=(16, 6), pady=(12, 0))
            ctk.CTkOptionMenu(c, variable=var, values=values, dynamic_resizing=False).grid(
                row=1, column=col, sticky="ew", padx=(16 if col == 0 else 6, 6 if col < 2 else 16), pady=(0, 14)
            )

        # Output folder
        c = self._card(4)
        ctk.CTkLabel(c, text="Save to", font=bold).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 0))
        self.out_label = ctk.CTkLabel(c, text="Same folder as the original", anchor="w", text_color=MUTED)
        self.out_label.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 14))
        bar = ctk.CTkFrame(c, fg_color="transparent")
        bar.grid(row=1, column=1, padx=(0, 16), pady=(0, 14))
        ctk.CTkButton(bar, text="Browse", width=70, command=self.pick_out_dir, **self._quiet()).pack(side="left", padx=(0, 6))
        ctk.CTkButton(bar, text="Reset", width=60, command=self.reset_out_dir, **self._quiet()).pack(side="left")

        # Actions
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.grid(row=5, column=0, sticky="ew", padx=20, pady=(0, 12))
        row.columnconfigure((0, 1), weight=1, uniform="act")
        self.print_btn = ctk.CTkButton(row, text="Convert & Print", height=44, font=bold, command=lambda: self.start(True))
        self.print_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.save_btn = ctk.CTkButton(row, text="Convert & Save Only", height=44, command=lambda: self.start(False), **self._quiet())
        self.save_btn.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        # Progress + log
        prog = ctk.CTkFrame(self, fg_color="transparent")
        prog.grid(row=6, column=0, sticky="ew", padx=24, pady=(0, 8))
        prog.columnconfigure(0, weight=1)
        self.status = ctk.CTkLabel(prog, text="Ready", anchor="w")
        self.status.grid(row=0, column=0, sticky="w")
        self.progress = ctk.CTkProgressBar(prog)
        self.progress.set(0)
        self.progress.grid(row=1, column=0, sticky="ew", pady=(4, 0))

        self.log_box = ctk.CTkTextbox(self, height=140, state="disabled")
        self.log_box.grid(row=7, column=0, sticky="nsew", padx=20, pady=(0, 8))

        ctk.CTkLabel(self, text=f"Created by {AUTHOR}", text_color=MUTED,
                     font=ctk.CTkFont(size=12)).grid(row=8, column=0, pady=(0, 12))

    @staticmethod
    def _quiet():
        return dict(fg_color=("gray78", "gray28"), hover_color=("gray68", "gray38"), text_color=("gray10", "gray90"))

    # ---------- actions ----------
    def _log(self, text):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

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
        self.pdf_label.configure(text=_short(path), text_color=("gray10", "gray90"))
        self._log(f"Loaded {os.path.basename(path)}")

    def refresh_printers(self):
        self.printers = prn.list_printers()
        default = prn.default_printer()
        self.printer_menu.configure(values=self.printers or [NO_PRINTERS])
        if default in self.printers:
            self.printer_var.set(default)
        else:
            self.printer_var.set(self.printers[0] if self.printers else NO_PRINTERS)

    def pick_out_dir(self):
        folder = filedialog.askdirectory(title="Choose output folder")
        if folder:
            self.out_dir = folder
            self.out_label.configure(text=_short(folder), text_color=("gray10", "gray90"))

    def reset_out_dir(self):
        self.out_dir = None
        self.out_label.configure(text="Same folder as the original", text_color=MUTED)

    def _set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.print_btn.configure(state=state)
        self.save_btn.configure(state=state)

    def start(self, do_print):
        if self.busy:
            return
        if not self.pdf:
            messagebox.showwarning("PreSpool", "Select a PDF first.")
            return
        name = self.printer_var.get()
        name = name if name in self.printers else None
        if do_print and not name:
            messagebox.showwarning("PreSpool", "No printer selected. Choose one, or use Convert & Save Only.")
            return
        args = (self.pdf, name, self.paper_var.get(), LAYOUTS[self.layout_var.get()],
                DPIS[self.dpi_var.get()], do_print, self.out_dir)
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
                if ev[0] == "progress":
                    self.progress.set(ev[1])
                elif ev[0] == "log":
                    self._log(ev[1])
                else:
                    ok, msg = ev[1], ev[2]
                    self._set_busy(False)
                    self.status.configure(text="Done" if ok else "Failed")
                    self._log(f"Finished: {msg}" if ok else f"Error: {msg}")
        except queue.Empty:
            pass
        self.after(80, self._poll)


def parse_args():
    p = argparse.ArgumentParser(prog="PreSpool")
    p.add_argument("pdfs", nargs="*", help="PDF file(s)")
    p.add_argument("--auto", action="store_true", help="skip the window; convert and print")
    p.add_argument("--save-only", action="store_true", help="with --auto: do not print")
    p.add_argument("--printer", help="with --auto: printer name (default: system default)")
    p.add_argument("--paper", choices=list(PAPER_FLAGS), default="a4")
    p.add_argument("--booklet", action="store_true")
    p.add_argument("--dpi", type=int, choices=list(DPIS.values()), default=300)
    p.add_argument("--out-dir", help="output folder (default: next to the original)")
    args, _ = p.parse_known_args()
    return args


def run_headless(args, pdfs):
    root = tk.Tk()
    root.title("PreSpool")
    root.geometry("320x90")
    tk.Label(root, text="PreSpool is working...\nThis window closes when it is done.", pady=22).pack()
    root.update()

    name = args.printer or prn.default_printer()
    errors = []
    for pdf in pdfs:
        try:
            run_job(pdf, name, PAPER_FLAGS[args.paper], args.booklet, args.dpi,
                    not args.save_only, args.out_dir, lambda f: None, lambda s: None)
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
    args = parse_args()
    pdfs = [p for p in args.pdfs if p.lower().endswith(".pdf")]
    if args.auto and pdfs:
        run_headless(args, pdfs)
    else:
        App(pdfs[0] if pdfs else None).mainloop()


if __name__ == "__main__":
    main()
