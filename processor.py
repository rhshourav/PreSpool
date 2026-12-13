"""PreSpool - PDF imposition + flattening engine.

Places two portrait pages side by side on one landscape sheet (or in booklet
order), then rasterizes every sheet into a PNG-backed PDF so printer drivers
never see vectors, transparencies or exotic fonts.

Orientation: the finished PDF pages are PORTRAIT-sized with the landscape sheet
rotated 90 degrees counter-clockwise inside them. Printer drivers default to
portrait and most ignore an orientation request from the program that prints,
so a landscape PDF gets shrunk onto a portrait sheet. A portrait page with the
content already turned prints full size on any queue, whatever its default.
"""
import os

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24.3
except ImportError:  # older releases
    import fitz

PAPER_SIZES = {
    "A4 Landscape": (841.89, 595.28),
    "Letter Landscape": (792.0, 612.0),
}
DPI_CHOICES = (150, 200, 300)


def compute_page_pairs(total_pages: int, booklet: bool = False):
    """Return one (left, right) tuple of 0-based page indexes per printed side.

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


def impose_and_flatten(
    input_pdf: str,
    output_pdf: str,
    paper_size: str = "A4 Landscape",
    dpi: int = 300,
    booklet: bool = False,
    margin: float = 12.0,
    gutter: float = 16.0,
    progress_callback=None,
) -> str:
    width, height = PAPER_SIZES.get(paper_size, PAPER_SIZES["A4 Landscape"])

    src = fitz.open(input_pdf)
    imposed = fitz.open()
    flattened = fitz.open()
    try:
        if src.needs_pass:
            raise ValueError("This PDF is password-protected. Remove the password first.")
        if len(src) == 0:
            raise ValueError("This PDF has no pages.")

        # Pages flagged /Rotate (common in scans) would be clipped by show_pdf_page,
        # so bake the rotation into the content first. Works on the in-memory copy only.
        for src_page in src:
            if src_page.rotation:
                src_page.remove_rotation()

        slot_width = (width - (2 * margin) - gutter) / 2.0
        slot_height = height - (2 * margin)
        left_rect = fitz.Rect(margin, margin, margin + slot_width, margin + slot_height)
        right_rect = fitz.Rect(
            margin + slot_width + gutter, margin, width - margin, margin + slot_height
        )

        # 1) Impose: two source pages per landscape sheet (aspect ratio preserved)
        for left_idx, right_idx in compute_page_pairs(len(src), booklet=booklet):
            page = imposed.new_page(width=width, height=height)
            if left_idx is not None:
                page.show_pdf_page(left_rect, src, left_idx)
            if right_idx is not None:
                page.show_pdf_page(right_rect, src, right_idx)

        # 2) Flatten: lossless PNG per sheet so nothing can be dropped by the spooler
        total = len(imposed)
        for idx, page in enumerate(imposed):
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            # Portrait output page (height x width). The landscape sheet is turned
            # 90 deg counter-clockwise into it, so it needs no landscape setting.
            img_page = flattened.new_page(width=height, height=width)
            img_page.insert_image(img_page.rect, stream=pix.tobytes("png"), rotate=90)
            pix = None  # release the large pixmap before the next sheet
            if progress_callback:
                progress_callback((idx + 1) / total)

        flattened.save(output_pdf, garbage=4, deflate=True)
    finally:
        src.close()
        imposed.close()
        flattened.close()
    return output_pdf
