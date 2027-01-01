"""Images and scanned pages are read along with the text (EXAMCRAFT-452).

Real PDF and DOCX files; only the Tesseract call is replaced, because CI has no
Tesseract. ``TestWithTesseract`` runs where it is installed.
"""

import io
import time

import fitz
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from docx import Document as DocxDocument
from PIL import Image, ImageDraw, ImageFont

from services.document_errors import DocumentProcessingError
from services.document_processors import image_text
from services.document_processors.image_text import (
    IMAGE_TEXT_MARKER,
    ImageTextReader,
    looks_like_recognised_text,
)
from services.document_processors.processor_factory import (
    create_ocr_processor,
    is_ocr_available,
)

MIME = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
PARAGRAPH = "Die Arbeit beschreibt das Vorgehen in mehreren Schritten.\n" * 8
OCR_TEXT = "Kundenportal Startseite"


def _image(text=OCR_TEXT, size=(1200, 500), color="white", rotate=0) -> bytes:
    image = Image.new("RGB", size, color)
    ImageDraw.Draw(image).text(
        (40, 40), text, fill="black", font=ImageFont.load_default(60)
    )
    buffer = io.BytesIO()
    image.rotate(rotate, expand=True).save(buffer, "PNG")
    return buffer.getvalue()


def _pdf(tmp_path, *pages) -> str:
    """One page per ``(text, [(rect, image)])``."""
    doc = fitz.open()
    for text, images in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text, fontsize=11)
        for rect, data in images:
            page.insert_image(rect, stream=data, keep_proportion=False)
    path = str(tmp_path / "arbeit.pdf")
    doc.save(path)
    return path


def _graphic(uri: str, inner: str = "") -> str:
    return (
        '<a:graphicData xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/'
        f'main" uri="{uri}">{inner}</a:graphicData>'
    )


def _docx(tmp_path, text, *images) -> str:
    doc = DocxDocument()
    if text:
        doc.add_paragraph(text)
    for data in images:
        doc.add_picture(io.BytesIO(data))
    path = str(tmp_path / "arbeit.docx")
    doc.save(path)
    return path


async def _read(path, reader) -> str:
    result = await create_ocr_processor(reader).process_in_this_process(
        1, path, path, MIME[path.rsplit(".", 1)[1]]
    )
    return result.raw_text


BOX = fitz.Rect(72, 400, 500, 580)
FULL_PAGE = fitz.Rect(0, 0, 595, 842)


@pytest.fixture
def recognised(monkeypatch):
    """Replaces Tesseract; collects the size of every rendered image."""
    sizes = []

    def fake(self, pixmap, dpi):
        sizes.append((pixmap.width, pixmap.height))
        return OCR_TEXT, 95.0

    monkeypatch.setattr(ImageTextReader, "_recognise", fake)
    return sizes


@pytest.mark.asyncio
class TestPdf:
    async def test_image_on_a_page_with_much_text(self, tmp_path, recognised):
        reader = ImageTextReader(ocr_available=True)
        text = await _read(_pdf(tmp_path, (PARAGRAPH, [(BOX, _image())])), reader)
        assert "Die Arbeit beschreibt" in text
        assert f"{IMAGE_TEXT_MARKER}\n{OCR_TEXT}" in text
        assert reader.report.to_dict() == {
            "count": 1,
            "pages": [1],
            "ocr_complete": True,
        }

    async def test_scan_with_a_text_footer(self, tmp_path, recognised):
        reader = ImageTextReader(ocr_available=True)
        page = ("Seite 1 von 1", [(FULL_PAGE, _image(size=(1654, 2339)))])
        text = await _read(_pdf(tmp_path, page), reader)
        assert "Seite 1 von 1" in text and OCR_TEXT in text

    async def test_repeated_logo_is_read_and_counted_once(self, tmp_path, recognised):
        logo = _image()
        reader = ImageTextReader(ocr_available=True)
        text = await _read(_pdf(tmp_path, *[(PARAGRAPH, [(BOX, logo)])] * 5), reader)
        assert text.count(OCR_TEXT) == 1
        assert len(recognised) == 1
        assert reader.report.count == 1

    async def test_scans_of_the_same_size_are_different_images(
        self, tmp_path, recognised
    ):
        pages = [("", [(FULL_PAGE, _image(f"Seite {i}"))]) for i in range(3)]
        reader = ImageTextReader(ocr_available=False)
        await _read(_pdf(tmp_path, *pages), reader)
        assert reader.report.pages == [1, 2, 3]
        assert reader.report.count == 3

    async def test_text_layer_of_a_scan_is_not_repeated(self, tmp_path, recognised):
        doc = fitz.open()
        page = doc.new_page()
        page.insert_image(FULL_PAGE, stream=_image(), keep_proportion=False)
        page.insert_text((72, 72), PARAGRAPH, render_mode=3)
        path = str(tmp_path / "durchsuchbar.pdf")
        doc.save(path)
        reader = ImageTextReader(ocr_available=True)
        text = await _read(path, reader)
        assert recognised == []
        assert IMAGE_TEXT_MARKER not in text
        assert reader.report.count == 1

    async def test_strips_of_one_scan_are_read_as_one_image(self, tmp_path, recognised):
        strips = [
            (
                fitz.Rect(0, y, 595, y + 84.2),
                _image(size=(1200, 170), color=(255, i, 0)),
            )
            for i, y in enumerate(i * 84.2 for i in range(10))
        ]
        reader = ImageTextReader(ocr_available=True)
        await _read(_pdf(tmp_path, ("", strips)), reader)
        assert len(recognised) == 1
        assert reader.report.count == 1

    @pytest.mark.parametrize("rotation", [90, 180, 270])
    async def test_image_on_a_rotated_page(self, tmp_path, monkeypatch, rotation):
        seen = []

        def fake(self, p, dpi):
            corners = [(5, 5), (p.width - 6, p.height - 6)]
            seen.append((p.width > p.height, {p.pixel(*c) for c in corners}))
            return OCR_TEXT, 95.0

        monkeypatch.setattr(ImageTextReader, "_recognise", fake)
        doc = fitz.open()
        page = doc.new_page()
        box = fitz.Rect(72, 640, 472, 800)
        red = _image("", size=(1000, 400), color="red")
        page.insert_image(box, stream=red, keep_proportion=False)
        page.set_rotation(rotation)
        path = str(tmp_path / "gedreht.pdf")
        doc.save(path)
        await _read(path, ImageTextReader(ocr_available=True))
        assert seen == [(rotation == 180, {(255, 0, 0)})]

    async def test_touching_images_do_not_pull_in_the_text_between(
        self, tmp_path, recognised
    ):
        images = [
            (fitz.Rect(0, 0, 595, 60), _image(size=(1200, 120))),
            (fitz.Rect(0, 60, 60, 842), _image(size=(120, 1500), color="blue")),
        ]
        reader = ImageTextReader(ocr_available=True)
        await _read(_pdf(tmp_path, (PARAGRAPH, images)), reader)
        assert reader.report.count == 2
        assert all(min(size) < 300 for size in recognised)

    async def test_many_bullets_are_no_image(self, tmp_path, recognised):
        bullet = _image("", size=(60, 60), color="black")
        images = [
            (fitz.Rect(60, 60 + i * 3, 63, 62 + i * 3), bullet) for i in range(210)
        ]
        reader = ImageTextReader(ocr_available=True)
        await _read(_pdf(tmp_path, (PARAGRAPH, images)), reader)
        assert recognised == []
        assert reader.report.count == 0

    async def test_header_over_a_scan_does_not_hide_it(self, tmp_path, recognised):
        header = "Eingereicht von der Klasse, Kopfzeile des Scanners. " * 2
        page = (f"{header}\n{header}\n{header}", [(FULL_PAGE, _image())])
        text = await _read(_pdf(tmp_path, page), ImageTextReader(ocr_available=True))
        assert OCR_TEXT in text

    async def test_page_of_drawn_paths_is_read(self, tmp_path, recognised):
        doc = fitz.open()
        page = doc.new_page()
        for i in range(30):
            page.draw_line((72, 72 + i * 10), (400, 90 + i * 10))
        path = str(tmp_path / "vektor.pdf")
        doc.save(path)
        reader = ImageTextReader(ocr_available=True)
        assert OCR_TEXT in await _read(path, reader)
        assert reader.report.count == 1

    async def test_unreadable_page_is_reported(self, tmp_path, monkeypatch):
        original = ImageTextReader.read_pdf_page

        def fail_on_page_2(self, page, number):
            if number == 2:
                raise RuntimeError("broken page")
            return original(self, page, number)

        monkeypatch.setattr(ImageTextReader, "read_pdf_page", fail_on_page_2)
        reader = ImageTextReader(ocr_available=True)
        text = await _read(_pdf(tmp_path, *[(PARAGRAPH, [])] * 3), reader)
        assert "[Seite 3]" in text and "[Seite 2]" not in text
        assert reader.report.ocr_complete is False

    async def test_damaged_image_counts_as_not_read(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ImageTextReader, "_recognise", lambda *_: ("", 0.0))
        buffer = io.BytesIO()
        Image.effect_noise((800, 400), 80).convert("RGB").save(buffer, "JPEG")
        good = buffer.getvalue()
        scan_data = good.index(b"\xff\xda") + 40
        for data, complete in ((good, True), (good[:scan_data], False)):
            doc = fitz.open()
            page = doc.new_page()
            xref = page.insert_image(BOX, stream=good, keep_proportion=False)
            doc.update_stream(xref, data, compress=False)
            doc.xref_set_key(xref, "Filter", "/DCTDecode")
            path = str(tmp_path / f"{complete}.pdf")
            doc.save(path)
            reader = ImageTextReader(ocr_available=True)
            await _read(path, reader)
            assert reader.report.ocr_complete is complete

    async def test_unusable_result_is_dropped_and_reported(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            ImageTextReader,
            "_recognise",
            lambda *_: ("OOOOOOOO 0000000 NNNNNNNN", 60.0),
        )
        reader = ImageTextReader(ocr_available=True)
        text = await _read(_pdf(tmp_path, (PARAGRAPH, [(BOX, _image())])), reader)
        assert IMAGE_TEXT_MARKER not in text
        assert reader.report.ocr_complete is False

    @pytest.mark.parametrize("size", [None, 60, 20])
    async def test_drawn_page_with_a_logo_is_read_as_a_whole(
        self, tmp_path, recognised, size
    ):
        doc = fitz.open()
        for _ in range(2):
            page = doc.new_page()
            for i in range(60):
                page.draw_line((72, 72 + i * 10), (400, 90 + i * 10))
            if size:
                box = fitz.Rect(500, 20, 500 + size, 20 + size)
                page.insert_image(box, stream=_image("", size=(200, 200)))
        path = str(tmp_path / "diagramm.pdf")
        doc.save(path)
        reader = ImageTextReader(ocr_available=True)
        await _read(path, reader)
        assert all(min(s) > 1000 for s in recognised) and recognised
        assert reader.report.count == 2

    async def test_screenshot_of_one_line_is_read(self, tmp_path, recognised):
        line = (fitz.Rect(72, 400, 500, 430), _image(size=(1700, 120)))
        reader = ImageTextReader(ocr_available=True)
        assert OCR_TEXT in await _read(_pdf(tmp_path, (PARAGRAPH, [line])), reader)
        assert reader.report.count == 1

    async def test_image_under_visible_text_is_read_once(self, tmp_path, recognised):
        page = ("Kurze Zeile\n" * 45, [(FULL_PAGE, _image(size=(1000, 1400)))])
        reader = ImageTextReader(ocr_available=True)
        text = await _read(_pdf(tmp_path, page, page, page), reader)
        ((width, height),) = recognised
        # The file (5:7), not the rendered page with its text (595:842).
        assert width / height == pytest.approx(1000 / 1400, abs=0.002)
        assert text.count(OCR_TEXT) == 1
        assert reader.report.to_dict() == {
            "count": 1,
            "pages": [1],
            "ocr_complete": True,
        }

    async def test_image_under_visible_text_without_ocr_is_reported(self, tmp_path):
        page = ("Kurze Zeile\n" * 45, [(FULL_PAGE, _image())])
        reader = ImageTextReader(ocr_available=False)
        await _read(_pdf(tmp_path, page), reader)
        assert reader.report.ocr_complete is False

    @staticmethod
    def _drawn(tmp_path, draw, pages=1, text=PARAGRAPH, rotation=0):
        doc = fitz.open()
        for _ in range(pages):
            page = doc.new_page()
            page.insert_text((72, 72), text, fontsize=11)
            draw(page)
            page.set_rotation(rotation)
        path = str(tmp_path / "zeichnung.pdf")
        doc.save(path)
        return path

    @staticmethod
    def _boxes(page, label=""):
        for i in range(4):
            box = fitz.Rect(80 + i * 110, 400, 160 + i * 110, 440)
            page.draw_rect(box, color=(0, 0, 0), fill=(0.9, 0.9, 1))
            page.insert_text((85 + i * 110, 420), label)
            page.draw_line((160 + i * 110, 420), (190 + i * 110, 420))

    @pytest.mark.parametrize("rotation", [0, 90])
    async def test_diagram_beside_text_is_counted(self, tmp_path, recognised, rotation):
        """Its lettering is in the text layer and must not appear twice."""
        path = self._drawn(
            tmp_path,
            lambda page: self._boxes(page, "Kundenportal A"),
            pages=3,
            rotation=rotation,
        )
        reader = ImageTextReader(ocr_available=True)
        await _read(path, reader)
        assert recognised == []
        # The same drawing on every page is part of the template.
        assert reader.report.to_dict() == {
            "count": 1,
            "pages": [1],
            "ocr_complete": True,
        }

    async def test_diagram_with_drawn_lettering_is_read(self, tmp_path, recognised):
        reader = ImageTextReader(ocr_available=True)
        text = await _read(self._drawn(tmp_path, self._boxes), reader)
        assert text.count(OCR_TEXT) == 1
        ((width, height),) = recognised
        assert width / height == pytest.approx(410 / 40, rel=0.05)

    async def test_plot_beside_text_is_counted(self, tmp_path, recognised):
        def draw(page):
            points = [(80 + i * 20, 500 - (i * 37) % 90) for i in range(15)]
            page.draw_polyline(points)

        reader = ImageTextReader(ocr_available=True)
        await _read(self._drawn(tmp_path, draw), reader)
        assert reader.report.count == 1

    @pytest.mark.parametrize(
        "kind", ["cells", "spaced", "rules", "code", "chips", "bullets"]
    )
    async def test_tables_and_frames_are_no_drawing(self, tmp_path, recognised, kind):
        def draw(page):
            for i in range(8):
                y = 300 + i * 40
                for j in range(4):
                    x = 72 + j * 110
                    if kind == "spaced":
                        page.draw_rect((x, y, x + 106, y + 36))
                    elif kind == "cells":
                        page.draw_rect((x, y, x + 110, y + 40), fill=(0.9, 0.9, 0.9))
                    elif kind == "rules":
                        page.draw_line((x, y), (x + 110, y))
                        page.draw_line((x, y), (x, y + 40))
                    elif kind == "chips":
                        page.draw_rect((x, y, x + 50, y + 12), radius=0.3)
                    elif kind == "bullets":
                        page.draw_circle((x, y), 3, fill=(0, 0, 0))
                if kind == "code":
                    page.draw_rect((72, y, 523, y + 30), fill=(0.9, 0.9, 0.9))

        reader = ImageTextReader(ocr_available=True)
        await _read(self._drawn(tmp_path, draw), reader)
        assert reader.report.count == 0

    async def test_transparent_image_under_text_keeps_its_text(
        self, tmp_path, monkeypatch
    ):
        """Without its mask black lettering would be read as a black picture."""
        colours = []

        def fake(self, pixmap, dpi):
            colours.append(pixmap.color_count())
            return OCR_TEXT, 95.0

        monkeypatch.setattr(ImageTextReader, "_recognise", fake)
        image = Image.new("RGBA", (1000, 1400), (0, 0, 0, 0))
        ImageDraw.Draw(image).text(
            (40, 40), OCR_TEXT, fill="black", font=ImageFont.load_default(60)
        )
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        page = ("Kurze Zeile\n" * 45, [(FULL_PAGE, buffer.getvalue())])
        reader = ImageTextReader(ocr_available=True)
        assert OCR_TEXT in await _read(_pdf(tmp_path, page), reader)
        assert len(colours) == 1 and colours[0] > 1
        assert reader.report.ocr_complete is True

    async def test_huge_mask_is_not_decoded(self, tmp_path, recognised, monkeypatch):
        image = io.BytesIO()
        Image.new("RGBA", (1000, 1400), (0, 0, 0, 0)).save(image, "PNG")
        path = _pdf(tmp_path, ("Kurze Zeile\n" * 45, [(FULL_PAGE, image.getvalue())]))
        doc = fitz.open(path)
        doc.xref_set_key(doc[0].get_images()[0][1], "Width", "90000")
        doc.saveIncr()
        monkeypatch.setattr(ImageTextReader, "_with_transparency", lambda *_: 1 / 0)
        reader = ImageTextReader(ocr_available=True)
        monkeypatch.setattr(reader, "not_read", pytest.fail)
        await _read(path, reader)
        assert recognised == []
        assert reader.report.ocr_complete is False

    async def test_path_with_many_segments_is_not_analysed(
        self, tmp_path, recognised, monkeypatch
    ):
        monkeypatch.setattr(image_text, "MAX_ANALYSED_BYTES", 5000)
        monkeypatch.setattr(fitz.Page, "get_cdrawings", lambda *a, **k: 1 / 0)

        def draw(page):
            page.draw_polyline([(80 + i % 300, 400 + i % 70) for i in range(2000)])

        reader = ImageTextReader(ocr_available=True)
        await _read(self._drawn(tmp_path, draw), reader)
        assert reader.report.count == 1
        assert reader.report.ocr_complete is True

    async def test_icons_are_ignored(self, tmp_path, recognised):
        reader = ImageTextReader(ocr_available=True)
        icon = (fitz.Rect(72, 400, 92, 420), _image(size=(64, 64)))
        await _read(_pdf(tmp_path, (PARAGRAPH, [icon])), reader)
        assert recognised == []
        assert reader.report.count == 0


@pytest.mark.asyncio
class TestDocx:
    @pytest.mark.parametrize("body", [PARAGRAPH, ""])
    async def test_image_with_and_without_text(self, tmp_path, recognised, body):
        reader = ImageTextReader(ocr_available=True)
        text = await _read(_docx(tmp_path, body, _image()), reader)
        assert f"{IMAGE_TEXT_MARKER}\n{OCR_TEXT}" in text
        assert reader.report.count == 1

    async def test_scan_without_ocr_still_reports_its_image(self, tmp_path):
        reader = ImageTextReader(ocr_available=False)
        with pytest.raises(DocumentProcessingError):
            await _read(_docx(tmp_path, "", _image()), reader)
        assert reader.report.count == 1
        assert reader.report.ocr_complete is False

    async def test_images_that_are_not_embedded_files_are_counted(self, tmp_path):
        """VML picture (old Word files), linked picture and chart."""
        from docx.oxml import parse_xml

        r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        doc = DocxDocument()
        paragraph = doc.add_paragraph(PARAGRAPH)
        rid, _ = doc.part.get_or_add_image(io.BytesIO(_image()))
        for xml in (
            f'<v:imagedata xmlns:v="urn:schemas-microsoft-com:vml" xmlns:r="{r}" '
            f'r:id="{rid}"/>',
            '<a:blip xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            f'xmlns:r="{r}" r:link="rId98"/>',
            _graphic("http://schemas.openxmlformats.org/drawingml/2006/chart"),
        ):
            paragraph.add_run()._r.append(parse_xml(xml))
        path = str(tmp_path / "alt.docx")
        doc.save(path)
        reader = ImageTextReader(ocr_available=False)
        await _read(path, reader)
        assert reader.report.count == 3
        assert reader.report.ocr_complete is False

    @pytest.mark.parametrize(
        "kinds, count",
        [
            (["wordprocessingCanvas"], 1),
            (["wordprocessingGroup"], 1),
            (["chartex"], 1),
            (["wordprocessingShape"], 0),
            (["wordprocessingShape"] * 3, 1),
            (["textbox"] * 3, 0),
        ],
    )
    async def test_drawings_made_in_word_are_counted(self, tmp_path, kinds, count):
        """Word adds a picture for old versions, which must not count again."""
        from docx.oxml import parse_xml

        doc = DocxDocument()
        paragraph = doc.add_paragraph(PARAGRAPH)
        rid, _ = doc.part.get_or_add_image(io.BytesIO(_image()))
        for kind in kinds:
            inner = ""
            if kind == "textbox":
                kind, inner = "wordprocessingShape", '<x txBox="1"/>'
            choice = _graphic(f"http://schemas.microsoft.com/office/{kind}", inner)
            xml = (
                "<mc:AlternateContent xmlns:mc="
                '"http://schemas.openxmlformats.org/markup-compatibility/2006">'
                f'<mc:Choice Requires="x" xmlns:x="urn:x">{choice}</mc:Choice>'
                '<mc:Fallback><v:imagedata xmlns:v="urn:schemas-microsoft-com:vml" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
                f'relationships" r:id="{rid}"/></mc:Fallback></mc:AlternateContent>'
            )
            paragraph.add_run()._r.append(parse_xml(xml))
        path = str(tmp_path / "zeichnung.docx")
        doc.save(path)
        reader = ImageTextReader(ocr_available=True)
        await _read(path, reader)
        assert reader.report.count == count
        assert reader.report.ocr_complete is (count == 0)

    @pytest.mark.parametrize("shapes, count", [(0, 0), (2, 0), (4, 1)])
    @pytest.mark.parametrize("vml", [False, True])
    async def test_drawing_with_a_small_picture_in_it(
        self, tmp_path, recognised, vml, shapes, count
    ):
        from docx.oxml import parse_xml

        doc = DocxDocument()
        paragraph = doc.add_paragraph(PARAGRAPH)
        logo = io.BytesIO(_image("", size=(20, 20)))
        rid, _ = doc.part.get_or_add_image(logo)
        r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        if vml:
            xml = (
                f'<v:group xmlns:v="urn:schemas-microsoft-com:vml" xmlns:r="{r}">'
                f'<v:shape><v:imagedata r:id="{rid}"/></v:shape>'
                f"{'<v:rect/>' * shapes}</v:group>"
            )
        else:
            wps = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
            xml = _graphic(
                "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
                f'<a:blip xmlns:r="{r}" r:embed="{rid}"/>'
                + f'<w:wsp xmlns:w="{wps}"/>' * shapes,
            )
        paragraph.add_run()._r.append(parse_xml(xml))
        path = str(tmp_path / "gruppe.docx")
        doc.save(path)
        reader = ImageTextReader(ocr_available=True)
        await _read(path, reader)
        assert reader.report.count == count
        assert reader.report.ocr_complete is (count == 0)

    def test_transparent_picture_counts_for_more_memory(self, recognised, monkeypatch):
        """Same size: the photo fits, the PNG would need twice the memory."""
        monkeypatch.setattr(image_text, "MAX_DECODED_BYTES", 1200 * 500 * 5)
        png = _image()
        jpeg = io.BytesIO()
        Image.open(io.BytesIO(png)).save(jpeg, "JPEG")
        for blob, complete in ((jpeg.getvalue(), True), (png, False)):
            reader = ImageTextReader(ocr_available=True)
            assert bool(reader.read_image(blob)) is complete
            assert reader.report.to_dict() == {
                "count": 1,
                "pages": [],
                "ocr_complete": complete,
            }

    def test_document_disguised_as_image_is_not_opened(self, tmp_path, monkeypatch):
        with open(_pdf(tmp_path, (PARAGRAPH, [])), "rb") as file:
            blob = file.read()
        monkeypatch.setattr(image_text.fitz, "open", lambda *a, **k: 1 / 0)
        reader = ImageTextReader(ocr_available=True)
        assert reader.read_image(blob) == ""
        assert reader.report.ocr_complete is False

    def test_unknown_image_format_counts_as_not_read(self):
        reader = ImageTextReader(ocr_available=True)
        assert reader.read_image(b"no image") == ""
        assert reader.report.count == 1
        assert reader.report.ocr_complete is False


@pytest.mark.asyncio
class TestLimits:
    @pytest.mark.parametrize(
        "options",
        [{"ocr_available": False}, {"ocr_available": True, "deadline": 0.0}],
    )
    async def test_text_is_kept_without_ocr(self, tmp_path, recognised, options):
        reader = ImageTextReader(**options)
        text = await _read(_pdf(tmp_path, (PARAGRAPH, [(BOX, _image())])), reader)
        assert "Die Arbeit beschreibt" in text
        assert recognised == []
        assert reader.report.count == 1
        assert reader.report.ocr_complete is False

    async def test_deadline_in_the_future_allows_ocr(self, tmp_path, recognised):
        reader = ImageTextReader(ocr_available=True, deadline=time.monotonic() + 60)
        await _read(_pdf(tmp_path, (PARAGRAPH, [(BOX, _image())])), reader)
        assert reader.report.ocr_complete is True

    async def test_tesseract_error_keeps_the_text(self, tmp_path, monkeypatch):
        def fail(self, pixmap, dpi):
            raise RuntimeError("OCR initialisation failed")

        monkeypatch.setattr(ImageTextReader, "_recognise", fail)
        reader = ImageTextReader(ocr_available=True)
        text = await _read(_pdf(tmp_path, (PARAGRAPH, [(BOX, _image())])), reader)
        assert "Die Arbeit beschreibt" in text
        assert reader.report.ocr_complete is False

    @pytest.mark.parametrize("build", ["pdf", "docx"])
    async def test_rendered_size_is_limited(
        self, tmp_path, recognised, monkeypatch, build
    ):
        monkeypatch.setattr(image_text, "MAX_OCR_PIXELS", 100_000)
        path = (
            _pdf(tmp_path, (PARAGRAPH, [(BOX, _image())]))
            if build == "pdf"
            else _docx(tmp_path, PARAGRAPH, _image())
        )
        await _read(path, ImageTextReader(ocr_available=True))
        ((width, height),) = recognised
        assert width * height <= 105_000

    async def test_huge_image_is_not_decoded(self, tmp_path, recognised, monkeypatch):
        monkeypatch.setattr(image_text, "MAX_DECODED_BYTES", 1000)
        original = fitz.Page.get_image_info
        hashes = []

        def spy(self, hashes_=False, **kwargs):
            hashes.append(kwargs.get("hashes", hashes_))
            return original(self, **kwargs)

        monkeypatch.setattr(fitz.Page, "get_image_info", spy)
        reader = ImageTextReader(ocr_available=True)
        await _read(_pdf(tmp_path, (PARAGRAPH, [(BOX, _image())])), reader)
        assert recognised == []
        assert hashes and not any(hashes)
        assert reader.report.count == 1
        assert reader.report.ocr_complete is False

    async def test_huge_image_below_a_small_one_counts(
        self, tmp_path, recognised, monkeypatch
    ):
        """Drawing the small image decodes the background as well."""
        monkeypatch.setattr(image_text, "MAX_DECODED_BYTES", 6_000_000)
        background = (FULL_PAGE, _image("", size=(1500, 2000)))
        # A column of text over the whole page, the small image beside it.
        small = (fitz.Rect(300, 400, 560, 520), _image())
        page = ("Kurze Zeile\n" * 45, [background, small])
        reader = ImageTextReader(ocr_available=True)
        await _read(_pdf(tmp_path, page), reader)
        assert recognised == []
        assert reader.report.ocr_complete is False

    @pytest.mark.parametrize("kind", ["pdf", "docx"])
    async def test_soft_time_limit_is_not_swallowed(self, tmp_path, monkeypatch, kind):
        def interrupted(self, pixmap, dpi):
            raise SoftTimeLimitExceeded()

        monkeypatch.setattr(ImageTextReader, "_recognise", interrupted)
        path = (
            _pdf(tmp_path, (PARAGRAPH, [(BOX, _image())]))
            if kind == "pdf"
            else _docx(tmp_path, PARAGRAPH, _image())
        )
        with pytest.raises(SoftTimeLimitExceeded):
            await _read(path, ImageTextReader(ocr_available=True))


@pytest.mark.parametrize(
    "upright, upside_down, expected, complete",
    [
        (("g}lesue|s", 40.0), ("Startseite", 93.0), "Startseite", True),
        (("return i.gty", 76.0), ("Ayb x", 23.0), "return i.gty", True),
        # Capitals and abbreviations have no vowels to go by.
        (("HTML CSS SQL PHP", 91.0), None, "HTML CSS SQL PHP", True),
        (("npm css html", 75.0), ("wdu", 48.0), "npm css html", True),
        (("jeuoduspuny aseite unleserlich", 44.0), ("x", 20.0), "", False),
        (("|~ xx", 30.0), ("~", 20.0), "", True),
        (("", 0.0), None, "", True),
    ],
)
def test_text_is_accepted_by_confidence(
    monkeypatch, upright, upside_down, expected, complete
):
    images = []

    def fake(image, *, language, dpi):
        images.append(image)
        return upright if len(images) == 1 else upside_down

    monkeypatch.setattr(image_text, "_run_tesseract", fake)
    reader = ImageTextReader(ocr_available=True)
    text = reader.read_image(_image())
    assert text == (f"{IMAGE_TEXT_MARKER}\n{expected}" if expected else "")
    assert reader.report.ocr_complete is complete
    assert len(images) == (2 if upside_down else 1)
    if upside_down:
        first, second = (Image.open(io.BytesIO(i)).convert("L") for i in images)
        assert first.rotate(180).tobytes() == second.tobytes()


def test_output_of_tesseract_is_read_line_by_line(monkeypatch):
    head = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
        "left\ttop\twidth\theight\tconf\ttext\n"
    )
    rows = [
        (4, 1, 1, "-1", ""),
        (5, 1, 1, "90", 'Das "Portal'),
        (5, 1, 1, "90", "für"),
        (5, 1, 2, "30", "Übung"),
        (5, 2, 1, "95", " "),
    ]
    out = head + "".join(
        f"{lv}\t1\t{b}\t1\t{ln}\t1\t0\t0\t0\t0\t{c}\t{t}\n" for lv, b, ln, c, t in rows
    )

    def fake(args, **options):
        assert options["check"] and options["timeout"]
        return image_text.subprocess.CompletedProcess(args, 0, out.encode(), b"")

    monkeypatch.setattr(image_text.subprocess, "run", fake)
    text, confidence = image_text._run_tesseract(b"", language="deu", dpi=200)
    assert text == 'Das "Portal für\nÜbung'
    assert confidence == pytest.approx((90 * 14 + 30 * 5) / 19)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Kundenportal Startseite", True),
        ("Umsatz 2025: 1'200.50", True),
        ("1 Einleitung ............ 3\n2 Analyse ............ 7", True),
        ("Name: ________________ Datum: ________", True),
        ("src/components/portfolio/JobPanel.tsx\nsrc/css/main.css", True),
        ("https://www.example.ch/projekt", True),
        ("............ ________", False),
        ("aeeanaI\nn\n:\n,\n_ 8 |\n~~ = - .. ;; ))", False),
        ("OOOOOOOO 0000000 NNNNNNNN", False),
        ("", False),
    ],
)
def test_character_salad_is_dropped(text, expected):
    assert looks_like_recognised_text(text) is expected


@pytest.mark.asyncio
@pytest.mark.skipif(
    not is_ocr_available(), reason="EXAMCRAFT-452: Tesseract nicht installiert"
)
class TestWithTesseract:
    async def test_pdf_and_docx(self, tmp_path):
        for path in (
            _pdf(tmp_path, (PARAGRAPH, [(BOX, _image())])),
            _docx(tmp_path, "", _image()),
        ):
            assert "Kundenportal" in await _read(
                path, ImageTextReader(ocr_available=True)
            )

    async def test_rotated_page_is_read_as_displayed(self, tmp_path):
        doc = fitz.open()
        page = doc.new_page(width=842, height=595)
        page.insert_image(page.rect, stream=_image(size=(1654, 2339), rotate=90))
        page.set_rotation(90)
        path = str(tmp_path / "gedreht.pdf")
        doc.save(path)
        assert "Kundenportal" in await _read(path, ImageTextReader(ocr_available=True))

    @pytest.mark.parametrize("rotate", [90, 180, 270])
    async def test_scan_fed_in_the_wrong_way(self, tmp_path, rotate):
        reader = ImageTextReader(ocr_available=True)
        path = _docx(tmp_path, "", _image(rotate=rotate))
        assert "Kundenportal Startseite" in await _read(path, reader)
        assert reader.report.ocr_complete is True

    async def test_abbreviations(self, tmp_path):
        path = _docx(tmp_path, "", _image("HTML   CSS   SQL   PHP"))
        text = await _read(path, ImageTextReader(ocr_available=True))
        assert all(word in text for word in ("HTML", "CSS", "SQL", "PHP"))
