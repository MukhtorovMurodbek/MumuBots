"""3.0.0: ConvertBot turns the tables of a PDF into an XLSX or XLS spreadsheet. Only tables are read
(PyMuPDF's table finder), one sheet per page that has one; numbers become numbers, IDs and phone numbers
stay text, and a cell that looks like a formula stays text. XLS goes through LibreOffice and is skipped
where it is not installed."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import load

formats = load("convert_bot", "formats")
formats.probe()
convert_utils = load("convert_bot", "convert_utils")
doc_convert = load("convert_bot", "doc_convert")
office = load("convert_bot", "office_convert")
jobs = load("convert_bot", "jobs")
cv_i18n = load("convert_bot", "i18n")

pymupdf = pytest.importorskip("pymupdf")
openpyxl = pytest.importorskip("openpyxl")

HAS_OFFICE = office.soffice_path() is not None
needs_office = pytest.mark.skipif(not HAS_OFFICE, reason="LibreOffice is not installed here")

RULED = [["Name", "Score", "ID"], ["Ali", "90", "007"], ["Bobur", "85.5", '=HYPERLINK("x")'],
         ["Kim", "-3", "12"]]


def _ruled_pdf(path, rows=RULED, prose_page=True):
    doc = pymupdf.open()
    page = doc.new_page()
    x0, y0, width, height = 72, 100, 120, 24
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            page.draw_rect(pymupdf.Rect(x0 + c * width, y0 + r * height, x0 + (c + 1) * width,
                                        y0 + (r + 1) * height), color=(0, 0, 0), width=0.8)
            page.insert_text((x0 + c * width + 4, y0 + r * height + 16), text, fontsize=11)
    if prose_page:
        doc.new_page().insert_text((72, 100), "A page of prose with no table on it.", fontsize=11)
    doc.save(path)
    doc.close()


def _unruled_pdf(path):
    doc = pymupdf.open()
    page = doc.new_page()
    for r, row in enumerate([["Item", "Qty", "Price"], ["Pen", "2", "1.50"], ["Book", "1", "12.00"],
                             ["Bag", "3", "20"]]):
        for c, text in enumerate(row):
            page.insert_text((72 + c * 150, 100 + r * 20), text, fontsize=11)
    doc.save(path)
    doc.close()


def _convert(src, target_ext, folder):
    work = folder / f"w-{target_ext}"
    work.mkdir()
    result = convert_utils.convert([src], "pdf", target_ext, work, "converted")
    leftovers = sorted(p.name for p in work.iterdir() if p != result.path)
    assert leftovers == [], leftovers
    return result


def _cells(path):
    book = openpyxl.load_workbook(path)
    return {sheet.title: [[cell.value for cell in row] for row in sheet.iter_rows()] for sheet in book.worksheets}


def test_pdf_offers_xlsx_among_the_first_buttons_and_xls_further_on():
    assert "xlsx" in formats.targets_for("pdf")
    assert "xlsx" in formats.popular_targets("pdf")
    assert ("xls" in formats.targets_for("pdf")) == HAS_OFFICE
    assert "xls" not in formats.popular_targets("pdf")
    assert {"docx", "png", "jpg", "txt"} <= set(formats.popular_targets("pdf"))
    for kept in ("docx", "png", "jpg", "txt", "html", "webp", "svg", "tiff"):
        assert kept in formats.targets_for("pdf")


def test_other_documents_do_not_offer_a_spreadsheet():
    for ext in ("epub", "docx", "md", "html", "txt"):
        assert "xlsx" not in formats.targets_for(ext) and "xls" not in formats.targets_for(ext)


def test_without_libreoffice_xlsx_stays_and_xls_goes(monkeypatch):
    monkeypatch.setattr(formats, "_MET", formats._MET - {"office", "pdfimport"})
    assert "xlsx" in formats.targets_for("pdf")
    assert "xls" not in formats.targets_for("pdf")


def test_a_ruled_table(tmp_path):
    _ruled_pdf(tmp_path / "marks.pdf")
    sheets = _cells(_convert(tmp_path / "marks.pdf", "xlsx", tmp_path).path)
    assert list(sheets) == ["Page 1"]
    assert sheets["Page 1"] == [["Name", "Score", "ID"], ["Ali", 90, "007"], ["Bobur", 85.5, '=HYPERLINK("x")'],
                                ["Kim", -3, 12]]


def test_a_formula_in_a_strangers_pdf_stays_text(tmp_path):
    _ruled_pdf(tmp_path / "marks.pdf")
    book = openpyxl.load_workbook(_convert(tmp_path / "marks.pdf", "xlsx", tmp_path).path)
    cell = book["Page 1"]["C3"]
    assert cell.value == '=HYPERLINK("x")' and cell.data_type == "s"


def test_a_table_without_lines(tmp_path):
    _unruled_pdf(tmp_path / "shop.pdf")
    sheets = _cells(_convert(tmp_path / "shop.pdf", "xlsx", tmp_path).path)
    assert sheets["Page 1"] == [["Item", "Qty", "Price"], ["Pen", 2, 1.5], ["Book", 1, 12], ["Bag", 3, 20]]


def test_numbers_and_text():
    value = doc_convert._table_value
    assert value("90") == 90 and value("-3") == -3 and value("85.5") == 85.5 and value("0") == 0
    assert value("0.25") == 0.25
    for kept in ("007", "+998901112233", "1,234", "1 234", "12.", "1234567890123456", "", "N/A"):
        assert value(kept) == kept
    assert value(None) == "" and value("  42 ") == 42


def test_two_pages_two_sheets_and_two_tables_on_one_page(tmp_path):
    doc = pymupdf.open()
    for number in (1, 2):
        page = doc.new_page()
        for top in ((100, 400) if number == 1 else (100,)):
            for r, row in enumerate([["k", "v"], [f"p{number}", str(top)]]):
                for c, text in enumerate(row):
                    page.draw_rect(pymupdf.Rect(72 + c * 100, top + r * 24, 172 + c * 100, top + (r + 1) * 24),
                                   color=(0, 0, 0), width=0.8)
                    page.insert_text((76 + c * 100, top + r * 24 + 16), text, fontsize=11)
    doc.save(tmp_path / "two.pdf")
    doc.close()
    sheets = _cells(_convert(tmp_path / "two.pdf", "xlsx", tmp_path).path)
    assert list(sheets) == ["Page 1", "Page 2"]
    assert sheets["Page 1"] == [["k", "v"], ["p1", 100], [None, None], ["k", "v"], ["p1", 400]]
    assert sheets["Page 2"] == [["k", "v"], ["p2", 100]]


def test_a_pdf_without_tables_is_refused_with_a_pointer(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 100), "Only a sentence.", fontsize=11)
    doc.save(tmp_path / "prose.pdf")
    doc.close()
    with pytest.raises(convert_utils.ConversionError, match="No tables were found.*DOCX or TXT"):
        convert_utils.convert([tmp_path / "prose.pdf"], "pdf", "xlsx", tmp_path, "converted")


def test_paragraphs_are_not_mistaken_for_a_table(tmp_path):
    doc = pymupdf.open()
    text = ("Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor "
            "incididunt ut labore et dolore magna aliqua. " * 3 + "\n\n") * 8
    for _ in range(25):
        doc.new_page().insert_textbox(pymupdf.Rect(60, 60, 540, 780), text, fontsize=10)
    doc.save(tmp_path / "essay.pdf")
    doc.close()
    with pytest.raises(convert_utils.ConversionError, match="No tables were found"):
        convert_utils.convert([tmp_path / "essay.pdf"], "pdf", "xlsx", tmp_path, "converted")


def test_scanned_pages_are_refused_with_a_pointer(tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    doc.save(tmp_path / "scan.pdf")
    doc.close()
    with pytest.raises(convert_utils.ConversionError, match="scanned pages"):
        convert_utils.convert([tmp_path / "scan.pdf"], "pdf", "xlsx", tmp_path, "converted")


def test_the_row_limit_holds(tmp_path, monkeypatch):
    monkeypatch.setattr(formats, "MAX_ROWS", 3)
    _ruled_pdf(tmp_path / "marks.pdf")
    with pytest.raises(convert_utils.ConversionError, match="row limit"):
        convert_utils.convert([tmp_path / "marks.pdf"], "pdf", "xlsx", tmp_path, "converted")


def test_both_pairs_have_a_price():
    for target in ("xlsx", "xls"):
        credits, out_bytes = convert_utils.price_for_job("pdf", target, 8 * 1024 * 1024, pages=10)
        assert credits >= 0 and out_bytes > 0
    assert convert_utils.price_for_job("pdf", "xlsx", 512 * 1024)[0] == 0


@pytest.mark.parametrize("lang,words", [("en", "PDF's tables"), ("uz", "PDF'dagi jadvallar"),
                                        ("ru", "Таблицы из PDF")])
def test_formats_list_names_it(lang, words):
    assert words in cv_i18n.t(lang, "formats_highlights")


@needs_office
def test_xls_through_libreoffice(tmp_path):
    _ruled_pdf(tmp_path / "marks.pdf")
    xls = _convert(tmp_path / "marks.pdf", "xls", tmp_path).path
    assert xls.name == "converted.xls" and xls.read_bytes()[:4] == bytes.fromhex("d0cf11e0")
    work = tmp_path / "back"
    work.mkdir()
    csv = convert_utils.convert([xls], "xls", "csv", work, "back").path.read_text()
    assert "Ali,90,007" in csv and "Kim,-3,12" in csv


@needs_office
def test_a_spreadsheet_printed_by_libreoffice_comes_back(tmp_path):
    book = openpyxl.Workbook()
    for row in (["Ism", "Ball", "Telefon"], ["Oʻtkir", 91, "0901234567"], ["Вера", 85.5, "+998901112233"],
                ["Ali", 70, "0907654321"]):
        book.active.append(row)
    book.save(tmp_path / "marks.xlsx")
    work = tmp_path / "print"
    work.mkdir()
    pdf = convert_utils.convert([tmp_path / "marks.xlsx"], "xlsx", "pdf", work, "marks").path
    sheets = _cells(_convert(pdf, "xlsx", tmp_path).path)
    assert sheets["Page 1"] == [["Ism", "Ball", "Telefon"], ["Oʻtkir", 91, "0901234567"],
                                ["Вера", 85.5, "+998901112233"], ["Ali", 70, "0907654321"]]


@pytest.mark.parametrize("target", ["xlsx", pytest.param("xls", marks=needs_office)])
def test_through_the_worker_process(tmp_path, target):
    """The way jobs.py runs a conversion: a process of its own, answering on standard output."""
    _ruled_pdf(tmp_path / "marks.pdf")
    job = {"in_paths": [str(tmp_path / "marks.pdf")], "src_ext": "pdf", "target_ext": target,
           "work_dir": str(tmp_path), "stem": "marks", "max_pixels": 1_000_000, "max_memory_mb": 0}
    done = subprocess.run([sys.executable, "-u", str(jobs.WORKER), *jobs.WORKER_ARGS, json.dumps(job)],
                          cwd=str(jobs.HERE), capture_output=True, timeout=180)
    outcome = jobs._parse(done.returncode, done.stdout, done.stderr)
    assert outcome.ok, (outcome.kind, outcome.message, done.stderr[-2000:])
    assert Path(outcome.path).name == f"marks.{target}" and outcome.bytes > 0
    assert b"pymupdf_layout" not in done.stdout
