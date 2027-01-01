"""Every DOCX is read in a process of its own, with limits (EXAMCRAFT-476).

The process itself is tested in ``test_ex468_pdf_process.py``.
"""

import io

import fitz
import pytest
from docx import Document as DocxDocument
from PIL import Image

from services.document_errors import (
    DOCX_TOO_COMPLEX,
    DocumentProcessingError,
    is_transient_error,
)
from services.document_processors import (
    document_process,
    image_text,
    pymupdf_processor,
)
from services.document_processors.image_text import MAX_OCR_PIXELS, ImageTextReader
from services.document_processors.pymupdf_processor import PyMuPDFProcessor

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _image(width, height, dpi) -> bytes:
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, width, height))
    pixmap.clear_with(200)
    pixmap.set_dpi(dpi, dpi)
    return pixmap.tobytes("png")


def _docx(tmp_path, *, image=False) -> dict:
    """Arguments of ``process_document``."""
    doc = DocxDocument()
    doc.core_properties.title = "Prüfung"
    doc.sections[0].header.paragraphs[0].text = "Kopfzeile"
    for number in range(30):
        doc.add_paragraph(f"Absatz {number} über Zürich")
    doc.add_table(1, 1).cell(0, 0).text = "Zelle"
    if image:
        doc.add_picture(io.BytesIO(_image(400, 400, 96)))
    path = tmp_path / "a.docx"
    doc.save(path)
    return {
        "document_id": 1,
        "file_path": str(path),
        "filename": "a.docx",
        "mime_type": DOCX_MIME,
    }


@pytest.fixture
def runs(monkeypatch):
    """The documents that were read in a process of their own."""
    documents = []
    original = document_process._run

    def run(processor, document, seconds):
        documents.append(document)
        return original(processor, document, seconds)

    monkeypatch.setattr(document_process, "_run", run)
    return documents


@pytest.mark.asyncio
async def test_result_is_the_same_as_without_a_process(tmp_path, runs):
    document = _docx(tmp_path)
    processor = PyMuPDFProcessor(chunk_size=20, chunk_overlap=5)
    result = await processor.process_document(**document)
    assert runs == [document]
    expected = await processor.process_in_this_process(**document)
    result.processing_time = expected.processing_time = 0
    assert result == expected
    assert "Zelle" in result.raw_text and "Kopfzeile" in result.raw_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limit, value, reason",
    [
        ("MAX_MEMORY_BYTES", 1, "memory"),
        ("TEXT_SECONDS", 0, "time"),
        ("MAX_RESULT_BYTES", 100, "amount of text"),
    ],
)
async def test_document_over_a_limit(tmp_path, monkeypatch, limit, value, reason):
    document = _docx(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(document_process, limit, value)
        with pytest.raises(DocumentProcessingError) as raised:
            await PyMuPDFProcessor().process_document(**document)
    assert raised.value.code == DOCX_TOO_COMPLEX
    assert reason in str(raised.value)
    assert raised.value.details == {"filename": "a.docx"}
    assert not is_transient_error(raised.value)
    # The next one is read as usual.
    result = await PyMuPDFProcessor().process_document(**document)
    assert "Absatz 29" in result.raw_text


@pytest.mark.asyncio
async def test_image_report_reaches_the_reader(tmp_path, runs):
    reader = ImageTextReader(ocr_available=False)
    await PyMuPDFProcessor(image_reader=reader).process_document(
        **_docx(tmp_path, image=True)
    )
    assert len(runs) == 1
    assert reader.report.to_dict() == {"count": 1, "pages": [], "ocr_complete": False}


@pytest.mark.parametrize(
    "width, height, dpi, is_redrawn",
    [
        (3000, 4000, 72, True),
        # Few pixels, but a page size that the OCR would render with many.
        (1000, 1400, 72, True),
        (1654, 2339, 200, False),
        (400, 400, 96, False),
    ],
)
def test_ocr_renders_a_limited_number_of_pixels(
    monkeypatch, width, height, dpi, is_redrawn
):
    pages = []

    def textpage(page, *, dpi, **_):
        pages.append((page.rect.width * dpi / 72, page.rect.height * dpi / 72))
        pages.append(page.get_image_info()[0]["width"])
        return page.get_textpage()

    monkeypatch.setattr(fitz.Page, "get_textpage_ocr", textpage)
    PyMuPDFProcessor(enable_ocr=True)._ocr_image_bytes(
        _image(width, height, dpi), "png", "a.docx#Bild1"
    )
    (rendered_width, rendered_height), image_width = pages
    assert rendered_width * rendered_height <= MAX_OCR_PIXELS * 1.01
    assert rendered_width / rendered_height == pytest.approx(width / height, rel=0.01)
    assert (image_width != width) is is_redrawn


@pytest.mark.asyncio
async def test_image_too_large_to_decode_is_skipped_alone(tmp_path, monkeypatch):
    doc = DocxDocument()
    doc.add_paragraph("Text")
    for size in (1000, 300):
        doc.add_picture(io.BytesIO(_image(size, size, 96)))
    path = str(tmp_path / "a.docx")
    doc.save(path)
    monkeypatch.setattr(pymupdf_processor, "MAX_DECODED_BYTES", 5_000_000)
    monkeypatch.setattr(fitz.Page, "get_textpage_ocr", lambda page, **_: None)
    monkeypatch.setattr(fitz.Page, "get_text", lambda page, *_, **__: "Bildtext")
    result = await PyMuPDFProcessor(enable_ocr=True).process_in_this_process(
        1, path, "a.docx", DOCX_MIME
    )
    assert result.raw_text == "Text\n\n[Bild 2]\nBildtext"
    assert result.metadata["ocr_pages_attempted"] == 2
    assert result.metadata["ocr_pages_discarded"] == 1


def _file(mode, kind, **options) -> bytes:
    file = io.BytesIO()
    Image.new(mode, (1000, 800)).save(file, kind, **options)
    return file.getvalue()


@pytest.mark.parametrize(
    "mode, kind, options, bytes_per_pixel",
    [
        ("RGB", "JPEG", {}, 2.5),
        # As in a colour profile: not the marker of a progressive JPEG.
        ("RGB", "JPEG", {"icc_profile": b"\xff\xc2" * 50}, 2.5),
        (
            "RGB",
            "MPO",
            {"save_all": True, "append_images": [Image.new("RGB", (9, 9))]},
            2.5,
        ),
        ("RGB", "JPEG", {"progressive": True, "subsampling": 2}, 5),
        ("RGB", "JPEG", {"progressive": True, "subsampling": 0}, 8),
        ("CMYK", "JPEG", {"progressive": True}, 10),
        ("1", "PNG", {}, 3),
        ("L", "PNG", {}, 3),
        ("P", "PNG", {}, 7),
        ("RGB", "PNG", {}, 7),
        ("RGBA", "PNG", {}, 9),
        ("I;16", "PNG", {}, 5),
        ("1", "TIFF", {}, 3),
        ("RGB", "TIFF", {"compression": "tiff_lzw"}, 7),
        ("RGB", "JPEG2000", {}, 18),
    ],
)
def test_memory_to_decode_an_image_follows_from_its_header(
    monkeypatch, mode, kind, options, bytes_per_pixel
):
    blob = _file(mode, kind, **options)
    monkeypatch.setattr(image_text.fitz, "open", lambda *_, **__: 1 / 0)
    expected = 1000 * 800 * bytes_per_pixel + 2 * len(blob)
    assert image_text.decoding_bytes(blob) == expected


def test_jpeg_with_a_scan_per_colour_counts_as_a_progressive_one():
    blob = _file("RGB", "JPEG", subsampling=0)
    start = blob.index(b"\xff\xda")
    # Only the header is read: the first scan says that it holds one colour.
    blob = (
        blob[:start] + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + blob[start + 14 :]
    )
    assert image_text.decoding_bytes(blob) == 1000 * 800 * 8 + 2 * len(blob)


def test_damaged_image_is_estimated_by_its_size():
    """Pillow refuses a wrong checksum, MuPDF reads the image."""
    blob = _file("RGB", "PNG")
    blob = blob[:33] + b"\0\0\0\3tEXta\0b" + b"\0" * 4 + blob[33:]
    assert image_text.decoding_bytes(blob) == 1000 * 800 * 9 + 2 * len(blob)


def test_other_files_are_left_to_mupdf():
    assert image_text.decoding_bytes(b"<svg/>") == 0


@pytest.mark.parametrize("kind", ["PNG", "TIFF"])
def test_image_over_the_limit_is_not_opened(monkeypatch, kind):
    blob = _file("RGB", kind)
    monkeypatch.setattr(image_text, "MAX_DECODED_BYTES", 5_000_000)
    monkeypatch.setattr(pymupdf_processor, "MAX_DECODED_BYTES", 5_000_000)
    monkeypatch.setattr(fitz, "open", lambda *_, **__: pytest.fail("opened"))
    reader = ImageTextReader(ocr_available=True)
    assert reader.read_image(blob) == ""
    assert reader.report.to_dict() == {"count": 1, "pages": [], "ocr_complete": False}
    with pytest.raises(ValueError, match="too large"):
        PyMuPDFProcessor(enable_ocr=True)._ocr_image_bytes(blob, kind.lower(), "a")


@pytest.mark.parametrize("size, count", [((1000, 800), 1), ((20, 20), 0)])
def test_image_is_not_opened_without_ocr(monkeypatch, size, count):
    file = io.BytesIO()
    Image.new("RGB", size).save(file, "TIFF")
    monkeypatch.setattr(fitz, "open", lambda *_, **__: pytest.fail("opened"))
    reader = ImageTextReader(ocr_available=False)
    assert reader.read_image(file.getvalue()) == ""
    assert reader.report.count == count
    assert reader.report.ocr_complete is (count == 0)


@pytest.mark.asyncio
async def test_text_is_kept_when_the_images_go_over_a_limit(tmp_path, monkeypatch):
    original, attempts = document_process._run, []

    def run(processor, document, seconds):
        attempts.append(processor.image_reader.ocr_available)
        with monkeypatch.context() as patch:
            if processor.image_reader.ocr_available:
                patch.setattr(document_process, "MAX_MEMORY_BYTES", 1)
            return original(processor, document, seconds)

    monkeypatch.setattr(document_process, "_run", run)
    reader = ImageTextReader(ocr_available=True)
    result = await PyMuPDFProcessor(image_reader=reader).process_document(
        **_docx(tmp_path, image=True)
    )
    assert attempts == [True, False]
    assert "Absatz 29" in result.raw_text
    assert reader.report.to_dict() == {"count": 1, "pages": [], "ocr_complete": False}


@pytest.mark.asyncio
async def test_text_over_a_limit_is_still_rejected(tmp_path, monkeypatch, runs):
    monkeypatch.setattr(document_process, "MAX_RESULT_BYTES", 100)
    reader = ImageTextReader(ocr_available=True)
    with pytest.raises(DocumentProcessingError) as raised:
        await PyMuPDFProcessor(image_reader=reader).process_document(**_docx(tmp_path))
    assert raised.value.code == DOCX_TOO_COMPLEX
    assert len(runs) == 2


@pytest.mark.asyncio
async def test_no_second_attempt_when_the_time_is_up(tmp_path, monkeypatch, runs):
    monkeypatch.setattr(document_process, "_time_limit", lambda _: 0)
    reader = ImageTextReader(ocr_available=True)
    with pytest.raises(DocumentProcessingError) as raised:
        await PyMuPDFProcessor(image_reader=reader).process_document(**_docx(tmp_path))
    assert raised.value.code == DOCX_TOO_COMPLEX
    assert len(runs) == 1
