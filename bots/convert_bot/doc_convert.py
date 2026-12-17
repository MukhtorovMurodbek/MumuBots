# Documents: PDF, EPUB, MOBI, FB2, CBZ, XPS, DOCX, Markdown, HTML, plain
# text -- and SVG, which is a document in every way that matters here.
#
# Three libraries, all optional, all imported inside the functions that need
# them so that a host without one still starts and simply does not offer those
# formats (`formats.probe()` is what notices):
#
# PyMuPDF   opens all of the above except DOCX and Markdown, renders pages to
#           pictures, extracts their text, and writes a PDF from HTML.
# mammoth   turns a .docx into semantic HTML -- headings, lists, bold, tables
#           -- which PyMuPDF then lays out.
# markdown  the same trick for Markdown.
# docx      python-docx, which writes the .docx that _to_docx below builds.
#
# ## What "docx to PDF" means here, and what it does not
#
# There is no LibreOffice in this image, so a .docx is not rendered the way
# Word would render it: page breaks, columns, headers and footers, and exact
# kerning are not preserved. What is preserved is the document -- its
# headings, its emphasis, its lists and its tables -- reflowed onto A4. That
# is the honest description and it is what the caption says, because a user who
# expects a pixel-identical page and gets a reflowed one has been misled even
# though the conversion "worked".
#
# Adding LibreOffice would fix that and cost about a gigabyte of image and a
# much slower cold start on every deploy, for one format pair. It is written up
# in `CHANGES_v1.5.0.md` under *Not done yet* rather than done quietly.
#
# failing the whole file.
from __future__ import annotations

import html as html_module
import io
import re
from pathlib import Path

import formats
from convert_utils import Result, ConversionError, PAGE_DPI, convert_image, report, zip_files

# Formats PyMuPDF opens directly, by extension. Everything else here has to
# be turned into HTML or into a PDF first.
_MUPDF_NATIVE = ("pdf", "epub", "mobi", "fb2", "cbz", "xps", "svg", "html", "txt")

# What convert() below can write. Declared rather than inferred so that
# tests/test_conversions.py can check the whole matrix in formats.py against
# the three backends that have to implement it -- a target advertised with no
# branch to produce it is otherwise only found by a user picking it.
WRITES = frozenset({"pdf", "png", "jpg", "webp", "tiff", "svg", "txt", "html", "md", "docx", "xlsx"})

# The page a reflowed document is laid out on. A4 rather than US Letter: the
# bot's users are not in the United States.
_PAGE = "a4"
_MARGIN = 40


def _fitz():
    try:
        import pymupdf
    except ImportError as exc:      # pragma: no cover - formats.py gates this
        raise ConversionError(
            "The document engine isn't installed on this host, so PDF and "
            "e-book conversion isn't available."
        ) from exc
    quiet = getattr(pymupdf, "no_recommend_layout", None)
    if quiet is not None:
        quiet()
    return pymupdf


# The source as a PyMuPDF document, whatever it started as.
def _open(in_path, src_ext: str):
    pymupdf = _fitz()
    if src_ext in _MUPDF_NATIVE:
        try:
            return pymupdf.open(in_path)
        except Exception as exc:
            raise ConversionError(f"Couldn't read that {src_ext.upper()}: {exc}") from exc
    # docx and md have to become a PDF before there are pages to look at.
    pdf_bytes = _to_pdf_bytes(in_path, src_ext)
    return pymupdf.open(stream=pdf_bytes, filetype="pdf")


def _page_count(doc) -> int:
    count = doc.page_count
    if count > formats.MAX_PAGES:
        raise ConversionError(
            f"That document is {count} pages, over the {formats.MAX_PAGES}-page "
            "limit for one conversion. Split it and send it in parts."
        )
    return count


# Refuse a document with a page too big to draw, before drawing any.
#
# The number of pages is capped and the size of each is not: it is a
# rectangle written into the file, and drawing it costs its area in memory
# however little else is on it. Checked for every page up front, so that a
# poster on page 190 is not found after 189 pages of work.
def _check_page_sizes(doc, pages: int) -> None:
    for index in range(pages):
        rect = doc[index].rect
        megapixels = (rect.width * PAGE_DPI / 72) * (rect.height * PAGE_DPI / 72) / 1_000_000
        if megapixels > formats.MAX_PAGE_MEGAPIXELS:
            raise ConversionError(
                f"Page {index + 1} is {rect.width / 72:.0f} by {rect.height / 72:.0f} inches, "
                f"which would be {megapixels:,.0f} megapixels as a picture -- over the "
                f"{formats.MAX_PAGE_MEGAPIXELS}-megapixel limit for one page."
            )


# ---------- getting to HTML ----------
def _docx_to_html(in_path) -> str:
    try:
        import mammoth
    except ImportError as exc:      # pragma: no cover - formats.py gates this
        raise ConversionError("Word documents aren't supported on this host.") from exc
    try:
        with open(in_path, "rb") as handle:
            return mammoth.convert_to_html(handle).value
    except Exception as exc:
        raise ConversionError(f"Couldn't read that .docx: {exc}") from exc


def _md_to_html(in_path) -> str:
    try:
        import markdown
    except ImportError as exc:      # pragma: no cover - formats.py gates this
        raise ConversionError("Markdown isn't supported on this host.") from exc
    try:
        text = Path(in_path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ConversionError(f"Couldn't read that file: {exc}") from exc
    return markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists"])


def _source_html(in_path, src_ext: str) -> str:
    if src_ext == "docx":
        return _docx_to_html(in_path)
    if src_ext == "md":
        return _md_to_html(in_path)
    if src_ext == "html":
        return Path(in_path).read_text(encoding="utf-8", errors="replace")
    if src_ext == "txt":
        body = html_module.escape(Path(in_path).read_text(encoding="utf-8", errors="replace"))
        return f"<pre>{body}</pre>"
    # A page of a PDF or an e-book already has a layout; MuPDF's own HTML is
    # the closest thing to it that a browser can open.
    doc = _open(in_path, src_ext)
    try:
        pages = _page_count(doc)
        return "\n".join(doc[index].get_text("html") for index in range(pages))
    finally:
        doc.close()


# ---------- HTML to a laid-out PDF ----------
#
# Lay HTML out onto pages and write a PDF.
#
# `Story` is MuPDF's own flow layout: it is given a rectangle at a time and
# says whether it has more to place, which is exactly the loop below. It
# understands the subset of HTML and CSS that documents are actually made
# of -- headings, paragraphs, emphasis, lists, tables, images -- and
# ignores the rest rather than failing on it.
def html_to_pdf(source_html: str, out_path) -> None:
    pymupdf = _fitz()
    try:
        story = pymupdf.Story(html=f"<html><body>{source_html}</body></html>")
        page_rect = pymupdf.paper_rect(_PAGE)
        frame = page_rect + (_MARGIN, _MARGIN, -_MARGIN, -_MARGIN)
        # DocumentWriter takes a path or a file object; _to_pdf_bytes hands it
        # a buffer, because a docx on its way to being rendered as pictures
        # never needs to exist on disk as a PDF.
        writer = pymupdf.DocumentWriter(out_path if hasattr(out_path, "write") else str(out_path))
        more = 1
        pages = 0
        while more:
            device = writer.begin_page(page_rect)
            more, _ = story.place(frame)
            story.draw(device)
            writer.end_page()
            pages += 1
            if pages > formats.MAX_PAGES:
                writer.close()
                raise ConversionError(
                    f"That comes to more than {formats.MAX_PAGES} pages, which is "
                    "over the limit for one conversion."
                )
        writer.close()
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(f"Couldn't lay that out as a PDF: {exc}") from exc


# A PDF of the source, in memory. Only used as a stepping stone -- when
# the PDF is the answer, `_to_pdf` writes it straight to disk instead.
def _to_pdf_bytes(in_path, src_ext: str) -> bytes:
    # a clear refusal now rather than an ImportError later. It also turns off PyMuPDF's
    # one-time hint about its layout package (newer versions only, hence getattr): the hint goes to standard output, which is the
    # worker's answer channel. Harmless today, because the answer is the last line, but noise there
    # is never worth having.
    _fitz()
    if src_ext in _MUPDF_NATIVE:
        doc = _open(in_path, src_ext)
        try:
            _page_count(doc)
            if src_ext == "pdf":
                return doc.tobytes()
            return doc.convert_to_pdf()
        finally:
            doc.close()
    buffer = io.BytesIO()
    html_to_pdf(_source_html(in_path, src_ext), buffer)
    return buffer.getvalue()


def _to_pdf(in_path, src_ext: str, out_path) -> None:
    if src_ext in ("docx", "md"):
        html_to_pdf(_source_html(in_path, src_ext), out_path)
        return
    doc = _open(in_path, src_ext)
    try:
        _page_count(doc)
        Path(out_path).write_bytes(doc.convert_to_pdf())
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(f"Couldn't write that as a PDF: {exc}") from exc
    finally:
        doc.close()


# ---------- pages as pictures ----------
#
# One picture per page, at PAGE_DPI.
#
# PNG comes straight out of MuPDF; everything else is that PNG handed to
# Pillow, because there is no second encoder here worth having and the
# intermediate is one file on disk rather than a second decode of the
# document.
def _render_pages(in_path, src_ext: str, target_ext: str, work_dir, stem: str) -> list[Path]:
    doc = _open(in_path, src_ext)
    produced: list[Path] = []
    try:
        pages = _page_count(doc)
        _check_page_sizes(doc, pages)
        for index in range(pages):
            report(index, pages)
            pixmap = doc[index].get_pixmap(dpi=PAGE_DPI)
            png_path = Path(work_dir) / f"{stem}-page{index + 1:03d}.png"
            pixmap.save(str(png_path))
            if target_ext == "png":
                produced.append(png_path)
                continue
            out_path = png_path.with_suffix(f".{target_ext}")
            try:
                convert_image(png_path, target_ext, out_path)
            finally:
                png_path.unlink(missing_ok=True)
            produced.append(out_path)
    except ConversionError:
        for path in produced:
            path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        for path in produced:
            path.unlink(missing_ok=True)
        raise ConversionError(f"Couldn't render that document: {exc}") from exc
    finally:
        doc.close()
    return produced


# A PDF page as SVG keeps its vectors, which is the whole reason to ask
# for one rather than a PNG.
def _page_svgs(in_path, src_ext: str, work_dir, stem: str) -> list[Path]:
    doc = _open(in_path, src_ext)
    produced: list[Path] = []
    try:
        pages = _page_count(doc)
        for index in range(pages):
            report(index, pages)
            path = Path(work_dir) / f"{stem}-page{index + 1:03d}.svg"
            path.write_text(doc[index].get_svg_image(), encoding="utf-8")
            produced.append(path)
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(f"Couldn't write that page as SVG: {exc}") from exc
    finally:
        doc.close()
    return produced


# One page comes back as itself; many come back as a zip.
def _pack(produced: list[Path], target_ext: str, work_dir, stem: str) -> Result:
    if not produced:
        raise ConversionError("That document had no pages in it.")
    if len(produced) == 1:
        final = Path(work_dir) / f"{stem}.{target_ext}"
        produced[0].replace(final)
        return Result(final, items=1)
    archive = Path(work_dir) / f"{stem}.zip"
    zip_files(produced, archive)
    for path in produced:
        path.unlink(missing_ok=True)
    return Result(archive, items=len(produced), zipped=True)


# ---------- text ----------
def _to_text(in_path, src_ext: str) -> str:
    if src_ext == "docx":
        try:
            import mammoth
            with open(in_path, "rb") as handle:
                return mammoth.extract_raw_text(handle).value
        except ImportError as exc:  # pragma: no cover - formats.py gates this
            raise ConversionError("Word documents aren't supported on this host.") from exc
        except Exception as exc:
            raise ConversionError(f"Couldn't read that .docx: {exc}") from exc
    if src_ext == "md":
        # The Markdown *source* is already text, so the useful answer is the
        # text it renders to -- headings without their hashes, links without
        # their brackets.
        doc = _open(in_path, src_ext)
        try:
            return "\n".join(doc[index].get_text() for index in range(_page_count(doc)))
        finally:
            doc.close()
    doc = _open(in_path, src_ext)
    try:
        return "\n".join(doc[index].get_text() for index in range(_page_count(doc)))
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(f"Couldn't extract the text: {exc}") from exc
    finally:
        doc.close()


# ---------- the dispatcher ----------
#
# ---- ...and back out to Word ----
# Asked for: PDF to Word, at least the bare minimum with text and some images.
#
# It is possible, and "the bare minimum" is the honest ceiling rather than a first
# step towards something better. A PDF is a description of marks on a page:
# glyphs at coordinates, with no paragraphs, no headings, no lists and no
# tables in it. Anything that hands over a Word document with those things in
# has *inferred* them, and every library that does it well -- pdf2docx and
# the commercial engines -- carries a computer-vision stack to do the
# inferring. pdf2docx alone pulls in OpenCV and NumPy, which is most of a
# hundred megabytes of image for one format pair.
#
# So this does the part that is not guesswork: PyMuPDF already groups glyphs
# into lines and blocks and reports each span's font, size and weight, and
# that is enough to write real paragraphs, bold where the PDF says bold, and
# a heading where a line is markedly larger than the page's body text. The
# pictures come out as pictures, in the order they appear. What does not
# survive is the page layout itself: columns become sequential paragraphs,
# tables become their text, headers and footers become paragraphs like any
# other, and the page breaks are the PDF's rather than Word's.
#
# The caption says all of that, because a Word document that looks nothing
# like the PDF is a bad surprise and a Word document described as a reflow is
# exactly what was asked for.
#
# A line whose text is this much larger than the document's usual size is
# treated as a heading. 1.25 is deliberately shy: over-calling headings in a
# long document is worse than under-calling them, because Word's navigation
# pane then fills with sentences.
_HEADING_RATIO = 1.25
_HEADING_2_RATIO = 1.6
# Images smaller than this are page furniture -- rules, bullets, logos in a
# footer -- and putting them in costs more than it gives.
_MIN_IMAGE_PIXELS = 64 * 64
# And past this an image is left out rather than decoded: the size is what the
# PDF says it is, a few kilobytes of it can declare a picture too large to hold
# once decoded, and a Word document is not where a 200-megapixel photograph is
# wanted. Skipped, like every other picture the writer will not take.
_MAX_IMAGE_PIXELS = 50_000_000
_DOCX_PAGE_WIDTH_INCHES = 6.0


def _docx():
    try:
        import docx
        return docx
    except ImportError as exc:      # pragma: no cover - formats.py gates this
        raise ConversionError(
            "The Word writer isn't installed on this host, so converting to "
            "DOCX isn't available."
        ) from exc


# The size most of this document's text is set in, which is what makes
# 'larger than the body' a question with an answer. The mode rather than
# the mean: an average is dragged up by one big title on a short document,
# and then nothing is a heading.
def _body_size(doc) -> float:
    sizes: dict = {}
    for page in doc:
        for block in page.get_text("dict").get("blocks", ()):
            for line in block.get("lines", ()):
                for span in line.get("spans", ()):
                    text = (span.get("text") or "").strip()
                    if not text:
                        continue
                    size = round(float(span.get("size") or 0), 1)
                    sizes[size] = sizes.get(size, 0) + len(text)
    if not sizes:
        return 0.0
    return max(sizes.items(), key=lambda pair: pair[1])[0]


def _line_text(line) -> str:
    return "".join(span.get("text") or "" for span in line.get("spans", ())).strip()


# Everything the PDF actually says, as a Word document. See above for
# what that does and does not include.
def _to_docx(in_path, src_ext: str, out_path, work_dir) -> None:
    docx = _docx()
    pymupdf = _fitz()
    document = docx.Document()
    with _open(in_path, src_ext) as doc:
        _page_count(doc)
        body_size = _body_size(doc)
        wrote_anything = False
        for index, page in enumerate(doc):
            report(index, len(doc))
            if index:
                document.add_page_break()
            for block in sorted(page.get_text("dict").get("blocks", ()),
                                key=lambda b: (round(b.get("bbox", (0, 0, 0, 0))[1]),
                                               round(b.get("bbox", (0, 0, 0, 0))[0]))):
                for line in block.get("lines", ()):
                    text = _line_text(line)
                    if not text:
                        continue
                    spans = [span for span in line.get("spans", ()) if (span.get("text") or "").strip()]
                    size = max((float(span.get("size") or 0) for span in spans), default=body_size)
                    # Bit 4 of PyMuPDF's span flags is the bold bit.
                    bold = any(int(span.get("flags") or 0) & (1 << 4) for span in spans)
                    if body_size and size >= body_size * _HEADING_2_RATIO:
                        document.add_heading(text, level=1)
                    elif body_size and size >= body_size * _HEADING_RATIO:
                        document.add_heading(text, level=2)
                    else:
                        paragraph = document.add_paragraph()
                        run = paragraph.add_run(text)
                        run.bold = bold
                    wrote_anything = True
            _add_page_images(document, doc, page, pymupdf, work_dir)
    if not wrote_anything:
        raise ConversionError(
            "There is nothing in that file to put into a Word document -- it "
            "looks like scanned pages rather than text. Converting it to PNG "
            "or JPG gives the pages themselves."
        )
    document.save(str(out_path))


# The pictures on one page, in the order the page lists them.
#
# Extracted rather than re-rendered, so a photograph comes out as the
# photograph rather than as a screenshot of it. Anything the writer refuses
# -- an exotic colour space, a mask, a CMYK JPEG -- is skipped rather than
# failing the conversion: a Word document missing one decoration is worth
# having and an exception instead of a document is not.
def _add_page_images(document, doc, page, pymupdf, work_dir) -> None:
    import io
    from PIL import Image as PILImage
    try:
        listed = page.get_images(full=True)
    except Exception:
        return
    for number, info in enumerate(listed):
        try:
            data = doc.extract_image(info[0])
            raw, width, height = data["image"], data.get("width", 0), data.get("height", 0)
            if width * height < _MIN_IMAGE_PIXELS or width * height > _MAX_IMAGE_PIXELS:
                continue
            # Through Pillow, because python-docx only takes the handful of
            # formats Word understands and a PDF can hold any of a dozen.
            picture = PILImage.open(io.BytesIO(raw))
            if picture.mode not in ("RGB", "L"):
                picture = picture.convert("RGB")
            buffer = io.BytesIO()
            picture.save(buffer, format="PNG")
            buffer.seek(0)
            inches = min(_DOCX_PAGE_WIDTH_INCHES, max(1.0, width / 96))
            from docx.shared import Inches
            document.add_picture(buffer, width=Inches(inches))
        except Exception:
            continue



_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]{0,14})(?:\.[0-9]{1,10})?")
_CELL_CHARS = 32_767


# ---- PDF tables to a spreadsheet ----
# Asked for in 3.0.0: PDF to XLS and XLSX.
#
# Only tables are read. A PDF holds positioned text, not cells, so the tables are found by PyMuPDF's
# `find_tables()` (1.23+), and everything that is not a table stays out: the result is a spreadsheet
# of the PDF's tables, not a picture of its pages in cells. A PDF with no table at all is refused with
# a pointer to DOCX or TXT, and a PDF with no text (scanned pages) with a pointer to text recognition,
# rather than handing over an empty workbook.
#
# One sheet per page that has a table, named "Page N", with the page's tables one under the other and
# an empty row between them. That keeps a 200-page report navigable and makes it plain where each
# table came from. XLS is the same workbook saved again by LibreOffice Calc (`office_convert.convert`).
#
# A cell's text, or a number when the text is plainly one: digits with an optional minus and decimal
# point, no leading zero, at most 15 digits before the point. A score or a price becomes a number that
# sums; a phone number, an ID with leading zeros, a 16-digit card-like number or "1,234" (whose meaning
# depends on the country) stays the text it was. Excel keeps 15 significant digits, so a longer number
# would come back changed.
def _table_value(value):
    if value is None:
        return ""
    text = str(value).strip()
    if _NUMBER.fullmatch(text):
        return float(text) if "." in text else int(text)
    return text


_SPLIT_WORDS_SHARE = 0.15
_TEXT_PASS_GIVES_UP = 20


# Whether a "table" from the text strategy cuts words in half. On plain prose that strategy finds
# columns anyway (measured: a page of paragraphs came back as a 63 by 16 table, cells like "Lorem i"
# and "psum dolo"), while a real table keeps every word inside one cell. More than 15% of the words
# crossing a column edge means it is prose. Measured: pages of prose 28 to 40% (one wide column, two
# columns, a numbered list); real tables 0 to 7%. A table is not always 0: PyMuPDF reads a word up to
# the next space, so a cell ending in Korean followed by a Latin cell came back as one word,
# "김민준Kim", across a column edge (1 of 15 words in a small Calc printout). 5% refused that table.
def _splits_words(page, table) -> bool:
    x0, x1 = table.bbox[0], table.bbox[2]
    edges = {round(edge, 1) for cell in table.cells if cell for edge in (cell[0], cell[2])}
    edges = [edge for edge in edges if x0 + 1 < edge < x1 - 1]
    words = page.get_text("words", clip=table.bbox)
    if not words or not edges:
        return False
    cut = sum(1 for word in words if any(word[0] + 0.5 < edge < word[2] - 0.5 for edge in edges))
    return cut > _SPLIT_WORDS_SHARE * len(words)


# The tables on one page. The default strategy looks for ruled lines, which is what most made tables
# have. Without lines (a spreadsheet printed without its grid) the "text" strategy lines words up by
# position instead; it also finds "tables" in ordinary paragraphs, so from it only something with at
# least two rows and two columns is kept. Its default wants three words lined up in a column, so a
# table without lines needs a header and at least three rows (measured on Calc's own PDF export: two
# data rows are not found). Loosening that to two finds pairs of aligned words in plain prose, and a
# refusal that points to DOCX is better than a workbook of sentence fragments.
def _page_tables(page, strategy: "str | None") -> list:
    try:
        found = page.find_tables(strategy=strategy) if strategy else page.find_tables()
    except Exception:
        return []
    tables = []
    for table in found.tables:
        rows = [[_table_value(cell) for cell in row] for row in table.extract()]
        rows = [row for row in rows if any(cell != "" for cell in row)]
        if not rows:
            continue
        if strategy == "text" and (len(rows) < 2 or max(len(row) for row in rows) < 2
                                   or _splits_words(page, table)):
            continue
        tables.append(rows)
    return tables


# Every page's tables, with the same row and cell limits as any other spreadsheet conversion
# (`CONVERT_MAX_ROWS`, `CONVERT_MAX_CELLS`), counted as the pages are read so a huge PDF stops early.
def _tables_by_page(doc, pages: int, strategy: "str | None") -> list:
    found = []
    rows = cells = misses = 0
    for index in range(pages):
        report(index, pages)
        tables = _page_tables(doc[index], strategy)
        if not tables:
            if strategy == "text" and not found and doc[index].get_text().strip():
                misses += 1
                # The text strategy costs about three times the ruled one per page (measured: 120 against 40 ms on a
                # page of prose). Twenty pages of text without a table, and nothing found before them, means a
                # document of prose: the pass stops there instead of reading 200 pages to refuse anyway. A 200-page
                # essay is now refused in about 11 s on the laptop, against the free tier's 60 s; it took 40 s, and
                # came back as nonsense, before this. Once a gridless table has been found, the pass reads to the end. A page PyMuPDF trips over gives no tables rather than
                if misses >= _TEXT_PASS_GIVES_UP:
                    break
            continue
        for table in tables:
            rows += len(table) + 1
            cells += sum(len(row) for row in table)
        if rows > formats.MAX_ROWS:
            raise ConversionError(
                f"The tables in that PDF are over the {formats.MAX_ROWS:,}-row limit for one conversion.")
        if cells > formats.MAX_CELLS:
            raise ConversionError(
                f"The tables in that PDF are over the {formats.MAX_CELLS:,}-cell limit for one conversion.")
        found.append((f"Page {index + 1}", tables))
    return found


# Text written as text, always. openpyxl stores a string that starts with "=" as a formula, so a cell
# reading `=HYPERLINK(...)` in a stranger's PDF would become a live formula in the spreadsheet handed
# back. Characters a spreadsheet cannot hold (control characters) are dropped, and a cell is cut at
# Excel's 32,767 characters.
def _text_cell(sheet, value):
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    if not isinstance(value, str):
        return value
    cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", value)[:_CELL_CHARS])
    cell.data_type = "s"
    return cell


# Write-only mode: rows go straight to the file, so a big table does not sit in memory twice.
def _write_tables(sheets: list, out_path) -> None:
    try:
        import openpyxl
    except ImportError as exc:      # pragma: no cover - formats.py gates this
        raise ConversionError("Spreadsheets aren't supported on this host.") from exc
    book = openpyxl.Workbook(write_only=True)
    for name, tables in sheets:
        sheet = book.create_sheet(title=name)
        for index, rows in enumerate(tables):
            if index:
                sheet.append([])
            for row in rows:
                sheet.append([_text_cell(sheet, value) for value in row])
    book.save(str(out_path))


# Ruled tables first; only when the whole file has none is it read again with the text strategy, so a
# document with real tables does not also get every aligned paragraph as a "table".
def _to_xlsx(in_path, src_ext: str, out_path) -> int:
    with _open(in_path, src_ext) as doc:
        pages = _page_count(doc)
        sheets = _tables_by_page(doc, pages, None) or _tables_by_page(doc, pages, "text")
        if not sheets:
            if any(doc[index].get_text().strip() for index in range(pages)):
                raise ConversionError(
                    "No tables were found in that PDF. Converting it to DOCX or TXT gives its text.")
            raise ConversionError(
                "There is no text in that PDF -- it looks like scanned pages, and tables are read "
                "only from text. Converting it to TXT or a searchable PDF reads the text from the pictures.")
    report(pages, pages)
    _write_tables(sheets, out_path)
    return len(sheets)

def convert(in_path, src_ext: str, target_ext: str, work_dir, stem: str = "converted") -> Result:
    src_ext = formats.normalise(src_ext)
    target_ext = formats.normalise(target_ext)
    work_dir = Path(work_dir)
    out_path = work_dir / f"{stem}.{target_ext}"

    if target_ext == "pdf":
        _to_pdf(in_path, src_ext, out_path)
        return Result(out_path)

    if target_ext == "docx":
        _to_docx(in_path, src_ext, out_path, work_dir)
        return Result(out_path)

    if target_ext == "xlsx":
        if src_ext != "pdf":
            raise ConversionError(f"Nothing here turns a .{src_ext} into a spreadsheet.")
        _to_xlsx(in_path, src_ext, out_path)
        return Result(out_path)

    if target_ext in ("png", "jpg", "webp", "tiff"):
        return _pack(_render_pages(in_path, src_ext, target_ext, work_dir, stem),
                     target_ext, work_dir, stem)

    if target_ext == "svg":
        return _pack(_page_svgs(in_path, src_ext, work_dir, stem), "svg", work_dir, stem)

    if target_ext == "txt":
        text = _to_text(in_path, src_ext)
        if not text.strip():
            raise ConversionError(
                "There is no text in that file to extract -- it looks like "
                "scanned pages rather than a document. Converting it to PNG "
                "or JPG gives the pages themselves."
            )
        out_path.write_text(text, encoding="utf-8")
        return Result(out_path)

    if target_ext == "html":
        out_path.write_text(
            "<!doctype html>\n<meta charset=\"utf-8\">\n" + _source_html(in_path, src_ext),
            encoding="utf-8",
        )
        return Result(out_path)

    if target_ext == "md":
        if src_ext != "docx":
            raise ConversionError(f"Nothing here turns a .{src_ext} into Markdown.")
        try:
            import mammoth
            with open(in_path, "rb") as handle:
                out_path.write_text(mammoth.convert_to_markdown(handle).value, encoding="utf-8")
        except ImportError as exc:  # pragma: no cover - formats.py gates this
            raise ConversionError("Word documents aren't supported on this host.") from exc
        except Exception as exc:
            raise ConversionError(f"Couldn't read that .docx: {exc}") from exc
        return Result(out_path)

    raise ConversionError(f"Nothing here converts a .{src_ext} to .{target_ext}.")
