"""The size limit of the drawing analysis applies while a page is read."""

import json
import subprocess
import sys
import zlib
from pathlib import Path

import fitz
import pytest

from services.document_processors import image_text

BACKEND = Path(__file__).resolve().parents[1]
MB = 1_000_000
RECT = b"100 100 50 50 re f\n"
PARAGRAPH = "Die Arbeit beschreibt das Vorgehen in mehreren Schritten.\n" * 8

# In a process of its own: the peak of a process never goes down again, and
# memory of MuPDF is not visible to ``tracemalloc``.
MEASURE = """
import json, resource, sys
import fitz
from services.document_processors.image_text import ImageTextReader

def peak():
    if sys.platform == "darwin":
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # ``ru_maxrss`` starts with the peak of the parent process on Linux.
    with open("/proc/self/status") as status:
        line = next(line for line in status if line.startswith("VmHWM"))
    return int(line.split()[1]) * 1024

def read(path):
    reader = ImageTextReader(ocr_available=False)
    with fitz.open(path) as doc:
        reader.read_pdf_page(doc[0], 1)
    return reader.report.count

read(sys.argv[1])
before = peak()
count = read(sys.argv[2])
print(json.dumps({"count": count, "grown": peak() - before}))
"""


def _save(path, content: bytes, *, text="", form=b"", filters="/FlateDecode") -> str:
    """One page; ``content`` and ``form`` are already encoded with ``filters``."""
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text or "Titel", fontsize=11)
    text_xref = page.get_contents()[0]

    def add(data: bytes, entries: str) -> int:
        xref = doc.get_new_xref()
        doc.update_object(xref, f"<<{entries}>>")
        doc.update_stream(xref, data, new=True, compress=False)
        doc.xref_set_key(xref, "Filter", filters)
        return xref

    drawing = add(content, "")
    doc.xref_set_key(page.xref, "Contents", f"[{text_xref} 0 R {drawing} 0 R]")
    if form:
        xref = add(form, "/Type/XObject/Subtype/Form/BBox[0 0 595 842]")
        kind, resources = doc.xref_get_key(page.xref, "Resources")
        if kind == "xref":
            owner, prefix = int(resources.split()[0]), ""
        else:
            owner, prefix = page.xref, "Resources/"
        doc.xref_set_key(owner, f"{prefix}XObject", f"<</Fm0 {xref} 0 R>>")
    doc.save(path)
    doc.close()
    return str(path)


def _many(unit: bytes, size: int) -> bytes:
    return unit * (size // len(unit))


# One path of many rectangles, drawn again and again in another size.
REPEATED_FORM = (
    b"".join(b"%d %d 90 90 re\n" % (i % 100 * 5, i // 100 * 14) for i in range(5000))
    + b"f"
)
REPEATED = b"".join(
    b"q %.3f 0 0 %.3f 0 0 cm /Fm0 Do Q\n" % (1 - i / 100, 1 - i / 90) for i in range(60)
)


@pytest.mark.parametrize(
    "drawing, form, text, count",
    [
        (RECT + _many(b" " * 1000, 60 * MB), b"", PARAGRAPH, 1),
        (RECT + b"/Fm0 Do", _many(b" " * 1000, 60 * MB), PARAGRAPH, 1),
        (_many(RECT, 20 * MB), b"", PARAGRAPH, 1),
        (_many(RECT, 20 * MB), b"", "", 1),
        # Within the limit; rectangles that overlap are no drawing.
        (REPEATED, REPEATED_FORM, PARAGRAPH, 0),
    ],
    ids=["content", "form", "paths-beside-text", "paths-only", "repeated-form"],
)
def test_memory_stays_limited_on_a_large_page(tmp_path, drawing, form, text, count):
    small = _save(tmp_path / "small.pdf", zlib.compress(RECT), text=text)
    large = _save(
        tmp_path / "large.pdf",
        zlib.compress(drawing),
        text=text,
        form=form and zlib.compress(form),
    )
    result = subprocess.run(
        [sys.executable, "-c", MEASURE, small, large],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    measured = json.loads(result.stdout.splitlines()[-1])
    # A page over the limit counts as one drawing and is read as a whole.
    assert measured["count"] == count
    assert measured["grown"] < 30 * MB


@pytest.mark.parametrize("filters", ["Flate", "ASCIIHex+Flate", "none"])
@pytest.mark.parametrize("in_form", [False, True])
def test_limit_counts_decoded_bytes_of_content_and_forms(
    tmp_path, monkeypatch, filters, in_form
):
    def encoded(data: bytes) -> bytes:
        if filters == "none":
            return data
        data = zlib.compress(data)
        return data.hex().encode() + b">" if filters == "ASCIIHex+Flate" else data

    names = {
        "Flate": "/FlateDecode",
        "ASCIIHex+Flate": "[/ASCIIHexDecode/FlateDecode]",
        "none": "null",
    }
    content, form = (b"/Fm0 Do", RECT * 100) if in_form else (RECT * 100, b"")
    path = _save(
        tmp_path / "page.pdf",
        encoded(content),
        form=form and encoded(form),
        filters=names[filters],
    )
    with fitz.open(path) as doc:
        page = doc[0]
        xrefs = page.get_contents() + [xref for xref, *_ in page.get_xobjects()]
        size = sum(len(doc.xref_stream(xref)) for xref in xrefs)
        assert size > len(RECT) * 100
        monkeypatch.setattr(image_text, "MAX_ANALYSED_BYTES", size)
        assert image_text._has_too_many_commands(page) is False
        monkeypatch.setattr(image_text, "MAX_ANALYSED_BYTES", size - 1)
        assert image_text._has_too_many_commands(page) is True


def test_paths_are_counted_as_drawn_up_to_the_limit(tmp_path, monkeypatch):
    content = RECT * 3 + b"q 0 0 90 90 re W n 1 1 9 9 re B Q 5 5 m 9 9 l S /Fm0 Do"
    path = _save(
        tmp_path / "page.pdf", zlib.compress(content), form=zlib.compress(RECT * 4)
    )
    with fitz.open(path) as doc:
        page = doc[0]
        drawn = sum("path" in kind for kind, *_ in page.get_bboxlog())
        assert image_text._count_paths(page) == drawn == 10
        monkeypatch.setattr(image_text, "MAX_ANALYSED_PATHS", 7)
        assert image_text._count_paths(page) == 8
        # It stopped there, and the page is still usable.
        assert "Titel" in page.get_text()


def test_large_page_without_paths_has_no_drawing(tmp_path, monkeypatch):
    path = _save(tmp_path / "page.pdf", zlib.compress(b" " * 5000), text=PARAGRAPH)
    monkeypatch.setattr(image_text, "MAX_ANALYSED_BYTES", 1000)
    reader = image_text.ImageTextReader(ocr_available=False)
    with fitz.open(path) as doc:
        reader.read_pdf_page(doc[0], 1)
    assert reader.report.count == 0
    assert reader.report.ocr_complete is True


@pytest.mark.parametrize("damage", ["null", "missing", "no-stream", "form"])
def test_damaged_reference_does_not_hide_the_drawing(tmp_path, damage):
    boxes = b"".join(b"%d 300 60 40 re f\n" % (80 + i * 110) for i in range(4))
    path = _save(
        tmp_path / "page.pdf",
        zlib.compress(boxes + b"/Fm0 Do"),
        text=PARAGRAPH,
        form=zlib.compress(RECT),
    )
    with fitz.open(path) as doc:
        page = doc[0]
        other = doc.get_new_xref()
        doc.update_object(other, "<</Type/XObject/Subtype/Form/BBox[0 0 9 9]>>")
        if damage == "form":
            form = page.get_xobjects()[0][0]
            for xref in range(1, other):
                definition = doc.xref_object(xref)
                if f"/Fm0 {form} 0 R" in definition:
                    doc.update_object(
                        xref, definition.replace(f"{form} 0 R", f"{other} 0 R")
                    )
        else:
            entry = {"null": "null", "missing": "999 0 R", "no-stream": f"{other} 0 R"}
            refs = " ".join(f"{xref} 0 R" for xref in page.get_contents())
            doc.xref_set_key(page.xref, "Contents", f"[{refs} {entry[damage]}]")
        damaged = doc.tobytes()
    reader = image_text.ImageTextReader(ocr_available=False)
    with fitz.open(stream=damaged, filetype="pdf") as doc:
        reader.read_pdf_page(doc[0], 1)
    assert reader.report.count == 1
