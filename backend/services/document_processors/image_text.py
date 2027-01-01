"""Reads the images of a PDF or DOCX in addition to its text (EXAMCRAFT-452).

The OCR escalation of the document upload (TF-360) reprocesses a whole document
after extraction gave too little text, and fails it if Tesseract fails. An
``ImageTextReader`` instead runs along with the normal extraction: the text layer
is always kept, images are counted even without OCR, and an image that cannot be
read only makes the report incomplete.

Images are rendered as the page shows them (rotation, crop, tiles) and with a
limited number of pixels: time and memory of Tesseract grow with them.

Tesseract is called directly and not through PyMuPDF, which does not pass on how
sure it is. Only this tells text from the garbage of a scan fed in upside down.
"""

import csv
import hashlib
import io
import logging
import math
import os
import re
import subprocess
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import fitz  # PyMuPDF
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image

logger = logging.getLogger(__name__)

IMAGE_TEXT_MARKER = "[Text aus Bild, automatisch erkannt]"

# An A4 page at 200 dpi has 3.9 million pixels.
MAX_OCR_PIXELS = 4_000_000
# Decoding needs memory for the full size, whatever size is rendered. Applies to
# all images, with their masks, that are decoded together.
MAX_DECODED_BYTES = 160_000_000
# Measured at the peak, rounded up. For image files see ``decoding_bytes``; the
# second value is for an image of a PDF with its separate transparency mask.
BYTES_PER_PIXEL = 4
BYTES_PER_PIXEL_FILE = 9
# (shorter side, longer side): smaller ones are icons, bullets and lines. The
# second pair is for a screenshot of a single line.
MIN_AREA_POINTS = ((36, 36), (10, 72))
MIN_IMAGE_PIXELS = ((50, 50), (14, 150))
# With this much invisible text an image is a scan that has a text layer. With
# visible text over at least half its height it is a background: the image file
# is read then, because the rendered page would repeat the text.
TEXT_LAYER_CHARS = 200
# Above this number the images of a page are looked at as a whole.
MAX_IMAGES_PER_PAGE = 200
# Touching images are one picture if they fill their common rectangle.
MIN_FILLED = 0.8
# A page with hardly any text but this many drawn paths is read like a scan:
# an exported diagram, or text converted to outlines.
VECTOR_PAGE_MAX_CHARS = 50
VECTOR_PAGE_MIN_PATHS = 20
# A drawing on a page with text: this many separate shapes, or one plot. Smaller
# shapes are arrows, bullets and lines; wider ones frame text or code.
MIN_SHAPES = 3
MIN_SHAPE_POINTS = 16
MAX_SHAPE_WIDTH = 0.6
# Cells of a table are at most this far apart.
MAX_CELL_GAP = 5
MIN_PLOT_SEGMENTS = 8
MAX_ANALYSED_PATHS = 5000
# Of the drawing commands of a page: one path can have any number of segments.
MAX_ANALYSED_BYTES = 2_000_000
MAX_ANALYSED_SHAPES = 300
# Discarded OCR text shorter than this is noise, not text that went missing.
MIN_DISCARDED_CHARS = 20
# Mean confidence of Tesseract, 0 to 100. Measured: 77 to 95 for text, 23 to 48
# for text upside down, up to 76 for a few capitals upside down.
SURE = 80
PROBABLY_TEXT = 70
UNUSABLE = 50
OCR_TIMEOUT_SECONDS = 120

# Formats of embedded image files. By content, not by name: MuPDF would also
# open a PDF or SVG, for which the size limits do not hold.
_RASTER_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF8", "gif"),
    (b"BM", "bmp"),
    (b"II*\x00", "tiff"),
    (b"MM\x00*", "tiff"),
)
# MuPDF draws a page without a damaged image and only notes the error.
_DECODE_ERROR = re.compile(
    r"(jpeg|jpx|jpeg2000|jbig2|png|tiff|image|zlib|fax|lzw|premature|library)",
    re.IGNORECASE,
)

_TOKEN = re.compile(r"\S+")
_WORD = re.compile(r"[^\W\d_]{3,}")
_VOWEL = re.compile(r"[aeiouyäöüàâéèêëîïôûù]", re.IGNORECASE)
_NUMBER = re.compile(r"\d[\d.,:'%/-]+")
_REPEATED = re.compile(r"([^\W_])\1{3,}")
# Dot leaders of a table of contents, lines of a form or table.
_FILLER = re.compile(r"([^\w\s]|_)\1{3,}")


def _is_plausible(token: str) -> bool:
    if _REPEATED.search(token):
        return False
    # Any word of it: "https" or "src" at the start of a path has no vowel.
    words = _WORD.findall(token)
    return any(map(_VOWEL.search, words)) or bool(_NUMBER.search(token))


def looks_like_recognised_text(text: str) -> bool:
    """False for the character salad Tesseract returns for photos."""
    tokens = _TOKEN.findall(_FILLER.sub(" ", text))
    total = sum(len(t) for t in tokens)
    return total > 0 and sum(len(t) for t in tokens if _is_plausible(t)) >= total / 2


def release_decoded_images() -> None:
    """MuPDF otherwise keeps up to 256 MB of them."""
    fitz.TOOLS.store_shrink(100)


def decoding_bytes(blob: bytes) -> float:
    """Memory MuPDF takes to open and draw an image file, from its header only:
    some formats are decoded when they are opened. Measured per format."""
    try:
        with Image.open(io.BytesIO(blob)) as image:
            per_pixel = _bytes_per_pixel(image, blob)
            return 2 * len(blob) + image.width * image.height * per_pixel
    except Image.DecompressionBombError:
        return math.inf
    except Exception:
        pass
    # Not a raster image, or damaged. MuPDF still reads some of these.
    try:
        with fitz.open(stream=blob) as image_doc:
            info = image_doc[0].get_image_info()[0]
            return 2 * len(blob) + info["width"] * info["height"] * BYTES_PER_PIXEL_FILE
    except Exception:
        return 0  # the caller finds out that it cannot be read


def _is_icon(blob: bytes) -> bool:
    try:
        with Image.open(io.BytesIO(blob)) as image:
            return not _is_large(*image.size, MIN_IMAGE_PIXELS)
    except Exception:  # not readable: report it rather than leave it out
        return False


def _has_one_scan(jpeg: bytes, bands: int) -> bool:
    """Whether the first scan of the file holds all colours."""
    position = 2
    while jpeg[position] == 0xFF:
        if jpeg[position + 1] == 0xDA:
            return jpeg[position + 4] == bands
        length = jpeg[position + 2 : position + 4]
        position += 2 + int.from_bytes(length, "big")
    return False


def _bytes_per_pixel(image: Image.Image, blob: bytes) -> float:
    bands = len(image.getbands())
    # MPO: a JPEG with further images after it, as many phones write it.
    if image.format in ("JPEG", "MPO"):
        if not image.info.get("progressive") and _has_one_scan(blob, bands):
            return 2.5  # decoded in parts, at a reduced size
        # Kept as a whole, with two bytes for every sample.
        areas = [h * v for _, h, v, _ in image.layer]
        return 2 * sum(areas) / max(areas) + 2
    if image.format == "JPEG2000":
        return 6 * bands
    if image.mode == "P":
        bands = 4 if "transparency" in image.info else 3
    if image.format == "TIFF":
        depth = max(image.tag_v2.get(258, (1,)))  # BitsPerSample
    elif image.format == "PNG":
        image.fp.seek(24)
        depth = image.fp.read(1)[0]
    else:
        depth = 8
    return 2 * bands * (2 if depth > 8 else 1) + 1


def _run_tesseract(image: bytes, *, language: str, dpi: int) -> Tuple[str, float]:
    """Text and mean confidence. Raises if Tesseract fails or takes too long."""
    result = subprocess.run(
        ["tesseract", "-", "-", "-l", language, "--dpi", str(dpi), "tsv"],
        input=image,
        capture_output=True,
        check=True,
        timeout=OCR_TIMEOUT_SECONDS,
        # Several workers share the CPU; more threads make them all slower.
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )
    lines: Dict[tuple, List[str]] = {}
    chars, confidence = 0, 0.0
    rows = csv.DictReader(
        result.stdout.decode("utf-8", "replace").splitlines(),
        delimiter="\t",
        quoting=csv.QUOTE_NONE,
    )
    for row in rows:
        word = (row["text"] or "").strip()
        if row["level"] != "5" or not word:
            continue
        key = (row["block_num"], row["par_num"], row["line_num"])
        lines.setdefault(key, []).append(word)
        chars += len(word)
        confidence += float(row["conf"]) * len(word)
    text = "\n".join(" ".join(words) for words in lines.values())
    return text, confidence / chars if chars else 0.0


def _mask_pixels(doc, smask: int) -> int:
    width, height = (
        int(doc.xref_get_key(smask, key)[1]) for key in ("Width", "Height")
    )
    return width * height


class _PathCounter(fitz.mupdf.FzDevice2):
    """Counts the filled and stroked paths of a page and stops at ``limit``.

    ``Page.get_bboxlog()`` instead returns a list with an entry for everything
    that is drawn, which can be much larger than the page content.
    """

    def __init__(self, limit: int):
        super().__init__()
        self.use_virtual_fill_path()
        self.use_virtual_stroke_path()
        self.limit = limit
        self.cookie = fitz.mupdf.FzCookie()
        self.count = 0

    def _add(self, *_) -> None:
        self.count += 1
        if self.count >= self.limit:
            self.cookie.m_internal.abort = 1

    fill_path = stroke_path = _add


def _count_paths(page) -> int:
    """Number of drawn paths; stops once it is above ``MAX_ANALYSED_PATHS``."""
    counter = _PathCounter(MAX_ANALYSED_PATHS + 1)
    fitz.mupdf.fz_run_page(page.this, counter, fitz.mupdf.FzMatrix(), counter.cookie)
    fitz.mupdf.fz_close_device(counter)
    return counter.count


def _has_too_many_commands(page) -> bool:
    """Whether the drawing commands exceed ``MAX_ANALYSED_BYTES``. They are
    decoded piece by piece and only up to the limit, never kept."""
    pdf = fitz.mupdf.pdf_document_from_fz_document(page.parent.this)
    left = MAX_ANALYSED_BYTES
    for xref in [*page.get_contents(), *(xref for xref, *_ in page.get_xobjects())]:
        # A damaged PDF can refer to something else here; it is not drawn.
        if not fitz.mupdf.pdf_obj_num_is_stream(pdf, xref):
            continue
        stream = fitz.mupdf.pdf_open_stream_number(pdf, xref)
        left -= fitz.mupdf.fz_skip(stream, left + 1)
        if left < 0:
            return True
    return False


def _find_drawing(page, visible) -> Optional["_Area"]:
    """The diagram or plot drawn on a page as vector graphics, if there is one.

    Tables, frames and shaded text are drawn as well. Their cells touch each
    other or are as wide as the text, the boxes of a diagram are not.
    """
    paths = _count_paths(page)
    if not paths:
        return None
    if paths > MAX_ANALYSED_PATHS or _has_too_many_commands(page):
        return _Area(visible, [(0, 0, b"")], 0)
    plots: List[Any] = []
    shapes: Dict[tuple, Any] = {}

    def look_at(path: dict) -> None:
        rects = [fitz.Rect(i[1]) for i in path["items"] if i[0] == "re"]
        bent = sum(
            i[0] == "c"
            or (
                i[0] == "l"
                and min(abs(i[1][0] - i[2][0]), abs(i[1][1] - i[2][1])) > 0.5
            )
            for i in path["items"]
        )
        whole = fitz.Rect(path["rect"]) & visible
        if bent >= MIN_PLOT_SEGMENTS and _is_large(
            whole.width, whole.height, MIN_AREA_POINTS[:1]
        ):
            plots.append(whole)
        for rect in rects or [whole]:
            rect = rect & visible
            if (
                min(rect.width, rect.height) >= MIN_SHAPE_POINTS
                and rect.width < MAX_SHAPE_WIDTH * visible.width
            ):
                key = tuple(round(v) for v in rect)
                # A form can be drawn any number of times.
                if key in shapes or len(shapes) < MAX_ANALYSED_SHAPES:
                    shapes[key] = rect

    # One path at a time: a list of all of them can be large.
    page.get_cdrawings(callback=look_at)
    candidates = list(shapes.values())

    def is_separate(rect) -> bool:
        near = rect + (-MAX_CELL_GAP, -MAX_CELL_GAP, MAX_CELL_GAP, MAX_CELL_GAP)
        return not any(
            other.intersects(near)
            and not (rect + (-1, -1, 1, 1)).contains(other)
            and not (other + (-1, -1, 1, 1)).contains(rect)
            for other in candidates
            if other is not rect
        )

    separate = [r for r in candidates if is_separate(r)]
    if len(separate) >= MIN_SHAPES:
        plots += separate
    if not plots:
        return None
    # The same drawing on every page is part of the template.
    digest = hashlib.sha256(repr([tuple(map(round, r)) for r in plots]).encode())
    whole = fitz.Rect(plots[0])
    for rect in plots[1:]:
        whole |= rect
    return _Area(whole, [(0, 0, digest.digest())], 0)


@dataclass
class ImageReport:
    """What is known about the images of one document."""

    # Distinct images; a logo repeated on every page counts once.
    count: int = 0
    # PDF pages (from 1) on which they first appear; DOCX has no pages.
    pages: List[int] = field(default_factory=list)
    # False: at least one image or page was not read (no OCR, error, limit
    # reached, result unusable). An image without any text in it does not
    # change this, nor one whose text is in the text layer.
    ocr_complete: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "count": self.count,
            "pages": self.pages,
            "ocr_complete": self.ocr_complete,
        }


@dataclass
class _Area:
    rect: Any  # fitz.Rect in unrotated page coordinates
    images: List[tuple]  # (width, height, digest)
    pixels_per_point: float
    xref: int = 0  # of a single image, 0 if not known


def _is_large(width: float, height: float, limits: tuple) -> bool:
    short, long = sorted((width, height))
    return any(short >= s and long >= lo for s, lo in limits)


def _united(areas: List[_Area]) -> _Area:
    if len(areas) == 1:
        return areas[0]
    rect = fitz.Rect(areas[0].rect)
    for area in areas[1:]:
        rect |= area.rect
    return _Area(
        rect,
        [image for a in areas for image in a.images],
        max(a.pixels_per_point for a in areas),
    )


def _touching_groups(areas: List[_Area]) -> List[List[_Area]]:
    if len(areas) > MAX_IMAGES_PER_PAGE:
        return [areas]
    groups = []
    rest = list(areas)
    while rest:
        group = [rest.pop(0)]
        for area in group:  # grows while it is iterated
            grown = area.rect + (-1, -1, 1, 1)
            near = [a for a in rest if a.rect.intersects(grown)]
            rest = [a for a in rest if a not in near]
            group += near
        groups.append(group)
    return groups


class _TextLayer:
    """Words of a page, extracted once."""

    def __init__(self, page):
        self._words = [
            (fitz.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2), len(w[4]))
            for w in page.get_text("words")
        ]
        self.chars = sum(n for _, n in self._words)
        # OCR software puts the text invisibly (render mode 3) over the scan.
        self.from_ocr = TEXT_LAYER_CHARS <= sum(
            len(span["chars"]) for span in page.get_texttrace() if span["type"] == 3
        )

    def _inside(self, rect) -> List[tuple]:
        return [(p.y, n) for p, n in self._words if p in rect]

    def chars_in(self, rect) -> int:
        return sum(n for _, n in self._inside(rect))

    def covers(self, rect) -> bool:
        inside = self._inside(rect)
        if sum(n for _, n in inside) < TEXT_LAYER_CHARS:
            return False
        if self.from_ocr:
            return True
        ys = [y for y, _ in inside]
        return max(ys) - min(ys) >= rect.height / 2


class ImageTextReader:
    """Collects the image texts of one document. Use a new one per document.

    ``deadline`` is a ``time.monotonic()`` value; no OCR starts after it.
    """

    def __init__(
        self,
        *,
        ocr_available: bool,
        deadline: Optional[float] = None,
        document_id: Optional[int] = None,
    ):
        self.ocr_available = ocr_available
        self.deadline = deadline
        self.document_id = document_id
        self.language = os.getenv("OCR_LANGUAGE", "deu+eng")
        self.dpi = int(os.getenv("OCR_DPI", "200"))
        self.report = ImageReport()
        self._counted: set = set()
        self._read: set = set()
        self._read_xrefs: set = set()
        # The caller of the processor may catch the exception.
        self.time_limit_exceeded = False

    def read_pdf_page(self, page, page_number: int) -> str:
        """Text layer of the page, followed by the text of its images."""
        text = page.get_text("text")
        try:
            areas = self._areas_to_read(page, page_number)
        except Exception as exc:
            self.not_read(exc)
            return text
        parts = [text.rstrip("\n")] if text.strip() else []
        for area, is_background in areas:
            image_text = (
                self._read_background(page, area)
                if is_background
                else self._read_area(page, area)
            )
            if image_text:
                parts.append(image_text)
        return "\n\n".join(parts) + "\n" if parts else ""

    def read_image(self, blob: Optional[bytes]) -> str:
        """Text of one embedded image file (DOCX). ``None``: the document holds
        an image or drawing here that is not available as a file."""
        self.report.count += 1
        text = self._read_file(blob)
        if text is None:
            self.report.count -= 1
        return text or ""

    def _read_file(self, blob: Optional[bytes]) -> Optional[str]:
        """``None``: too small to be more than an icon."""
        filetype = next(
            (t for sig, t in _RASTER_SIGNATURES if blob and blob.startswith(sig)), None
        )
        if filetype is None:
            self.report.ocr_complete = False
            return ""
        if not self.ocr_available:
            # Not opened with MuPDF, which would decode some formats.
            if _is_icon(blob):
                return None
            self.report.ocr_complete = False
            return ""
        if self._is_too_big(decoding_bytes(blob)):
            return ""
        try:
            with fitz.open(stream=blob, filetype=filetype) as image_doc:
                page = image_doc[0]
                info = page.get_image_info()[0]
                width, height = info["width"], info["height"]
                if not _is_large(width, height, MIN_IMAGE_PIXELS):
                    return None
                return self._read_area(
                    page,
                    _Area(page.rect, [(width, height, b"")], width / page.rect.width),
                )
        except Exception as exc:
            self.not_read(exc)
            return ""

    def _read_background(self, page, area: _Area) -> str:
        """Text of the image itself, without the text of the page over it."""
        if area.xref and area.xref in self._read_xrefs:
            return ""
        ((width, height, _), *others) = area.images
        # ``extract_image`` may decode the image.
        if (
            not area.xref
            or others
            or not self.ocr_available
            or self._time_is_up()
            or self._is_too_big(width * height * BYTES_PER_PIXEL)
        ):
            self.report.ocr_complete = False
            return ""
        self._read_xrefs.add(area.xref)
        try:
            image = page.parent.extract_image(area.xref)
            blob = image["image"]
            if image.get("smask"):
                # The transparency is separate: black text on black without it.
                mask = _mask_pixels(page.parent, image["smask"])
                if self._is_too_big((width * height + mask) * BYTES_PER_PIXEL_FILE):
                    return ""
                blob = self._with_transparency(page.parent, area.xref, image["smask"])
        except Exception as exc:
            self.not_read(exc)
            return ""
        return self._read_file(blob) or ""

    @staticmethod
    def _with_transparency(doc, xref: int, smask: int) -> bytes:
        colours = fitz.Pixmap(doc, xref)
        if colours.colorspace is None or colours.colorspace.n != 3:
            colours = fitz.Pixmap(fitz.csRGB, colours)
        if colours.alpha:
            colours = fitz.Pixmap(colours, 0)
        return fitz.Pixmap(colours, fitz.Pixmap(doc, smask)).tobytes("png")

    def _is_too_big(self, decoded_bytes: float) -> bool:
        if decoded_bytes <= MAX_DECODED_BYTES:
            return False
        self.report.ocr_complete = False
        logger.warning("Bild zu gross für OCR (Dokument %s)", self.document_id)
        return True

    def not_read(self, exc: Exception) -> None:
        """Notes that an image or a whole page could not be read."""
        if isinstance(exc, SoftTimeLimitExceeded):
            self.time_limit_exceeded = True
            raise exc  # Celery sends it only once; the task has to stop.
        self.report.ocr_complete = False
        # Without the message, which could hold content of the document.
        logger.warning(
            "Bild oder Seite nicht lesbar (Dokument %s): %s\n%s",
            self.document_id,
            type(exc).__name__,
            "".join(traceback.format_tb(exc.__traceback__)[-3:]),
        )

    def _areas_to_read(self, page, page_number: int) -> List[tuple]:
        """``(area, is_background)`` of every image to read; counts them all."""
        visible = page.rect * page.derotation_matrix
        layer = _TextLayer(page)
        areas: List[_Area] = []
        for info in self._image_infos(page):
            full = fitz.Rect(info["bbox"])
            rect = full & visible
            if rect.is_empty or full.is_empty:
                continue
            size = (info["width"], info["height"], info.get("digest", b""))
            scale = math.sqrt(size[0] * size[1] / full.get_area())
            areas.append(_Area(rect, [size], scale, info.get("xref", 0)))
        if self._is_vector_page(page, layer):
            # As a whole, with the images on it.
            areas = [_united([_Area(visible, [(0, 0, b"")], 0), *areas])]
            drawing = None
        else:
            drawing = _find_drawing(page, visible)
            if drawing and layer.chars_in(drawing.rect) < VECTOR_PAGE_MAX_CHARS:
                # Its lettering is drawn as well.
                areas.append(drawing)
                drawing = None

        # Apart, so that a background does not swallow the images on it.
        backgrounds: List[_Area] = []
        if len(areas) <= MAX_IMAGES_PER_PAGE:
            backgrounds = [a for a in areas if layer.covers(a.rect)]
            areas = [a for a in areas if a not in backgrounds]
        pictures: List[_Area] = []
        for group in _touching_groups(areas):
            whole = _united(group)
            filled = sum(a.rect.get_area() for a in group) / whole.rect.get_area()
            if filled >= MIN_FILLED or layer.chars_in(whole.rect) < TEXT_LAYER_CHARS:
                pictures.append(whole)
            else:
                pictures += group
        pictures = [
            p
            for p in pictures
            if _is_large(p.rect.width, p.rect.height, MIN_AREA_POINTS)
        ]
        if len(pictures) > MAX_IMAGES_PER_PAGE:
            pictures = pictures[:MAX_IMAGES_PER_PAGE]
            self.report.ocr_complete = False
        # A drawing whose lettering is in the text layer is only counted.
        for area in backgrounds + pictures + ([drawing] if drawing else []):
            key = (
                # Without a digest the images of two pages cannot be compared.
                None if all(digest for _, _, digest in area.images) else page_number,
                tuple(round(v) for v in area.rect),
                tuple(sorted(area.images)),
            )
            if key in self._counted:
                continue
            self._counted.add(key)
            self.report.count += 1
            if page_number not in self.report.pages:
                self.report.pages.append(page_number)
        if layer.from_ocr:
            return [(p, False) for p in pictures if not layer.covers(p.rect)]
        return [(b, True) for b in backgrounds] + [
            (p, layer.covers(p.rect)) for p in pictures
        ]

    @staticmethod
    def _is_vector_page(page, layer: _TextLayer) -> bool:
        return (
            layer.chars < VECTOR_PAGE_MAX_CHARS
            and _count_paths(page) >= VECTOR_PAGE_MIN_PATHS
        )

    def _image_infos(self, page) -> List[dict]:
        infos = page.get_image_info()
        # The digest needs every image decoded.
        if (
            not infos
            or self._time_is_up()
            or len(infos) > MAX_IMAGES_PER_PAGE
            or sum(map(self._info_bytes, infos)) > MAX_DECODED_BYTES
        ):
            return infos
        try:
            return page.get_image_info(hashes=True, xrefs=True)
        finally:
            release_decoded_images()

    def _time_is_up(self) -> bool:
        return self.deadline is not None and time.monotonic() >= self.deadline

    @staticmethod
    def _info_bytes(info: dict) -> int:
        depth = max(1, info["bpc"] // 8)
        return info["width"] * info["height"] * BYTES_PER_PIXEL * depth

    @classmethod
    def _source_bytes(cls, page, rect) -> int:
        """Memory MuPDF needs to draw ``rect``: every image that touches it,
        with its transparency mask, also those under a text layer."""
        masks: Dict[tuple, int] = {}
        if page.parent.is_pdf:
            for _, smask, width, height, *_ in page.get_images(full=True):
                if smask:
                    mask = _mask_pixels(page.parent, smask)
                    masks[width, height] = max(masks.get((width, height), 0), mask)
        return sum(
            cls._info_bytes(i)
            + masks.get((i["width"], i["height"]), 0) * BYTES_PER_PIXEL
            for i in page.get_image_info()
            if fitz.Rect(i["bbox"]).intersects(rect)
        )

    def _read_area(self, page, area: _Area) -> str:
        if not self.ocr_available or self._time_is_up():
            self.report.ocr_complete = False
            return ""
        try:
            if self._is_too_big(self._source_bytes(page, area.rect)):
                return ""
            zoom = min(
                max(self.dpi / 72, area.pixels_per_point),
                math.sqrt(MAX_OCR_PIXELS / area.rect.get_area()),
            )
            # Not ``reset_mupdf_warnings()``: it leaves the last message pending,
            # and the same one again would only read "repeated".
            fitz.TOOLS.mupdf_warnings()
            pixmap = page.get_pixmap(
                matrix=fitz.Matrix(zoom, zoom),
                clip=area.rect * page.rotation_matrix,
                alpha=False,
            )
            if _DECODE_ERROR.search(fitz.TOOLS.mupdf_warnings()):
                self.report.ocr_complete = False
            digest = hashlib.sha256(pixmap.samples_mv).digest()
            if digest in self._read:
                return ""
            text, confidence = self._recognise(pixmap, round(zoom * 72))
            self._read.add(digest)
        except Exception as exc:
            self.not_read(exc)
            return ""
        finally:
            release_decoded_images()
        if confidence < PROBABLY_TEXT and (
            confidence < UNUSABLE or not looks_like_recognised_text(text)
        ):
            if (
                confidence >= UNUSABLE
                or len("".join(text.split())) >= MIN_DISCARDED_CHARS
            ):
                self.report.ocr_complete = False
            return ""
        return f"{IMAGE_TEXT_MARKER}\n{text}" if text else ""

    def _recognise(self, pixmap, dpi: int) -> Tuple[str, float]:
        """Text and confidence, of the image as it is or upside down. Tesseract
        itself finds text that runs sideways, in one of the two directions."""

        def run(image) -> Tuple[str, float]:
            return _run_tesseract(image.tobytes("pnm"), language=self.language, dpi=dpi)

        text, confidence = run(pixmap)
        if not text or confidence >= SURE or self._time_is_up():
            return text, confidence
        # Reversed bytes: upside down, with red and blue exchanged.
        size = (pixmap.width, pixmap.height)
        turned = fitz.Pixmap(fitz.csRGB, *size, pixmap.samples[::-1], False)
        return max((text, confidence), run(turned), key=lambda r: r[1])
