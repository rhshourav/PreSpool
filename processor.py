"""PreSpool - PDF imposition + flattening engine.

Places two pages on one sheet side (side by side on a landscape sheet, one above
the other on a portrait sheet), in reading or booklet order, then rasterizes every sheet into an image-only PDF so printer drivers
never see vectors, transparencies or exotic fonts.

Orientation: the page boxes in the finished PDF are always PORTRAIT-sized.
Printer drivers default to portrait and most ignore an orientation request from
the program that prints. A portrait sheet is stored as it is. A landscape sheet
is stored turned 90 degrees counter-clockwise, and the page is flagged
/Rotate 90: viewers show it upright in landscape, and SumatraPDF's auto-rotate
turns it back, so it prints full size on portrait paper.

Why this is fast
  * Every sheet is rendered once and its raw pixels are deflated straight into
    the output. The previous version encoded a PNG, decoded it again, deflated
    it a third time and then ran a garbage-collecting save: that was ~95% of
    the run time. The result is still lossless.
  * Deflating sheet N happens on a worker thread (zlib releases the GIL) while
    sheet N+1 is being rendered. The worker only ever sees plain bytes; every
    PyMuPDF call stays on the calling thread, because PyMuPDF is not thread-safe.
  * The output PDF is written directly. There is no save-time compression or
    cleanup pass.
"""
import collections
import os
import zlib
from concurrent.futures import ThreadPoolExecutor

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24.3
except ImportError:  # older releases
    import fitz

PAPER_SIZES = {  # (short edge, long edge) in points
    "A4": (595.28, 841.89),
    "Letter": (612.0, 792.0),
}
ORIENTATIONS = ("Landscape", "Portrait")
DPI_CHOICES = (150, 200, 300)
DEFLATE_LEVEL = 1  # fastest zlib level. Sheets are mostly flat white, so it still shrinks them a lot.


def compute_page_pairs(total_pages: int, booklet: bool = False):
    """Return one (first, second) tuple of 0-based page indexes per printed side.

    The two slots are left and right on a landscape sheet, top and bottom on a portrait one.

    None means "leave this slot blank".
    """
    if not booklet:
        return [
            (i, i + 1 if i + 1 < total_pages else None)
            for i in range(0, total_pages, 2)
        ]
    padded = total_pages + ((4 - total_pages % 4) % 4)
    pairs = []
    left, right = padded - 1, 0
    while right < left:
        p1 = left if left < total_pages else None
        p2 = right if right < total_pages else None
        pairs.append((p1, p2))  # front of sheet: [last | first]
        p3 = right + 1 if (right + 1) < total_pages else None
        p4 = left - 1 if (left - 1) < total_pages else None
        pairs.append((p3, p4))  # back of sheet: [second | second-to-last]
        left -= 2
        right += 2
    return pairs


def sheet_size(paper_size: str, orientation: str):
    """(width, height) of the finished sheet. Unknown values are an error, never a silent default."""
    if paper_size not in PAPER_SIZES:
        raise ValueError(f"Unknown paper size: {paper_size!r}")
    if orientation not in ORIENTATIONS:
        raise ValueError(f"Unknown orientation: {orientation!r}")
    short, long = PAPER_SIZES[paper_size]
    return (long, short) if orientation == "Landscape" else (short, long)


def default_output_path(input_pdf: str, output_dir: str | None = None) -> str:
    """<name>_PreSpool.pdf next to the original, or inside output_dir."""
    stem = os.path.splitext(os.path.basename(input_pdf))[0]
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
        folder = output_dir
    else:
        folder = os.path.dirname(os.path.abspath(input_pdf))
    if not os.access(folder, os.W_OK):  # e.g. read-only share or Program Files
        folder = os.path.join(os.path.expanduser("~"), "Documents")
        os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"{stem}_PreSpool.pdf")


def _sheet_bytes(pix):
    """(width, height, components, tightly packed samples) as plain bytes: an owned copy (~2 ms), so
    the Pixmap can be released right here and no PyMuPDF object ever reaches another thread."""
    width, height, comps = pix.width, pix.height, pix.n
    data = pix.samples
    row = width * comps
    if pix.stride != row:  # PDF image rows must be tightly packed
        view = memoryview(data)
        data = b"".join(view[y * pix.stride: y * pix.stride + row] for y in range(height))
    return width, height, comps, data


def _write_pdf(path: str, width: float, height: float, sheets) -> None:
    """Write one full-page image per sheet. The data is already deflated, so this is plain file I/O.

    `width` x `height` is the finished sheet. Each PDF page box is portrait, and the image is fitted
    and centred in it with its aspect ratio kept. For a landscape sheet the image is turned 90 degrees
    counter-clockwise (its x axis goes up the page, its y axis to the left, so the origin lands
    bottom-right) and /Rotate 90 tells viewers to show the page upright again.
    """
    spaces = {1: b"/DeviceGray", 3: b"/DeviceRGB"}
    landscape = width > height
    page_w, page_h = min(width, height), max(width, height)
    rotate = b" /Rotate 90" if landscape else b""
    media = b"[0 0 %.2f %.2f]" % (page_w, page_h)
    tmp = path + ".tmp"
    offsets = []  # offsets[n - 1] = byte offset of object n

    try:
        with open(tmp, "wb") as f:
            def obj(body: bytes, stream: bytes | None = None) -> None:
                offsets.append(f.tell())
                f.write(b"%d 0 obj\n" % len(offsets))
                f.write(body)
                if stream is not None:
                    f.write(b"\nstream\n")
                    f.write(stream)
                    f.write(b"\nendstream")
                f.write(b"\nendobj\n")

            f.write(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
            kids = b" ".join(b"%d 0 R" % (3 + 3 * i) for i in range(len(sheets)))
            obj(b"<< /Type /Catalog /Pages 2 0 R >>")
            obj(b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(sheets), kids))
            for i, (w, h, comps, data) in enumerate(sheets):
                page, contents, image = 3 + 3 * i, 4 + 3 * i, 5 + 3 * i
                if landscape:
                    scale = min(page_w / h, page_h / w)  # turned image: its height runs across the page
                    shown_w, shown_h = h * scale, w * scale
                    draw = b"q 0 %.4f %.4f 0 %.4f %.4f cm /Im0 Do Q" % (
                        shown_h, -shown_w, (page_w + shown_w) / 2, (page_h - shown_h) / 2)
                else:
                    scale = min(page_w / w, page_h / h)
                    shown_w, shown_h = w * scale, h * scale
                    draw = b"q %.4f 0 0 %.4f %.4f %.4f cm /Im0 Do Q" % (
                        shown_w, shown_h, (page_w - shown_w) / 2, (page_h - shown_h) / 2)
                obj(b"<< /Type /Page /Parent 2 0 R /MediaBox %s%s /Contents %d 0 R "
                    b"/Resources << /XObject << /Im0 %d 0 R >> >> >>" % (media, rotate, contents, image))
                obj(b"<< /Length %d >>" % len(draw), draw)
                obj(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s "
                    b"/BitsPerComponent 8 /Filter /FlateDecode /Length %d >>" % (w, h, spaces[comps], len(data)), data)

            xref = f.tell()
            f.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(offsets) + 1))
            for off in offsets:
                f.write(b"%010d 00000 n \n" % off)
            f.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(offsets) + 1, xref))
        os.replace(tmp, path)  # atomic: a reader never sees a half-written PDF
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def impose_and_flatten(
    input_pdf: str,
    output_pdf: str,
    paper_size: str = "A4",
    dpi: int = 300,
    booklet: bool = False,
    margin: float = 12.0,
    gutter: float = 16.0,
    progress_callback=None,
    orientation: str = "Landscape",
) -> str:
    width, height = sheet_size(paper_size, orientation)

    src = fitz.open(input_pdf)
    imposed = fitz.open()
    try:
        if src.needs_pass:
            raise ValueError("This PDF is password-protected. Remove the password first.")
        if len(src) == 0:
            raise ValueError("This PDF has no pages.")

        if width > height:  # landscape: left and right
            slot_width = (width - (2 * margin) - gutter) / 2.0
            first_rect = fitz.Rect(margin, margin, margin + slot_width, height - margin)
            second_rect = fitz.Rect(margin + slot_width + gutter, margin, width - margin, height - margin)
        else:  # portrait: top and bottom
            slot_height = (height - (2 * margin) - gutter) / 2.0
            first_rect = fitz.Rect(margin, margin, width - margin, margin + slot_height)
            second_rect = fitz.Rect(margin, margin + slot_height + gutter, width - margin, height - margin)

        pairs = compute_page_pairs(len(src), booklet=booklet)
        total = len(pairs)
        unrotated = set()

        def place(sheet, rect, idx):
            if idx is None:
                return
            if idx not in unrotated:
                # Pages flagged /Rotate (common in scans) would be clipped by show_pdf_page, so
                # bake the rotation into the content first. In-memory copy only, once per page.
                unrotated.add(idx)
                page = src[idx]
                if page.rotation:
                    page.remove_rotation()
            try:
                sheet.show_pdf_page(rect, src, idx)
            except ValueError as exc:
                if "empty" not in str(exc).lower():  # a page with no content at all stays a blank slot
                    raise

        workers = 2 if (os.cpu_count() or 1) > 1 else 1
        finished, pending = [], collections.deque()

        def harvest(keep: int) -> None:
            """Wait until at most `keep` sheets are still being deflated; keep results in sheet order."""
            while len(pending) > keep:
                (w, h, comps), future = pending.popleft()
                finished.append((w, h, comps, future.result()))
                if progress_callback:
                    progress_callback(len(finished) / total)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for first_idx, second_idx in pairs:
                sheet = imposed.new_page(width=width, height=height)
                place(sheet, first_rect, first_idx)
                place(sheet, second_rect, second_idx)
                pix = sheet.get_pixmap(dpi=dpi, alpha=False)
                w, h, comps, data = _sheet_bytes(pix)
                del pix  # released on this thread, right now
                pending.append(((w, h, comps), pool.submit(zlib.compress, data, DEFLATE_LEVEL)))
                del data  # the worker owns the only reference (at most workers + 1 sheets are in memory)
                harvest(workers)
            harvest(0)

        _write_pdf(output_pdf, width, height, finished)
    finally:
        src.close()
        imposed.close()
    return output_pdf
