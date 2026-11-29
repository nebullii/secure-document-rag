"""Turn a downloaded file into structured text, page by page.

Each page comes back as a dict:
  {"page": n, "text": "...", "tables": ["| a | b |..."], "method": "text"|"ocr"|"table",
   "ocr_confidence": float | None}
so later steps know where every chunk came from and how trustworthy it is.
"""

import collections
import pathlib
import re
import statistics

import pandas as pd
import pdfplumber
import pypdfium2
import pytesseract

MIN_CHARS = 50            # fewer characters than this = treat the page as a scanned image
OCR_DPI = 300             # Tesseract is most accurate around 300 DPI
BOILERPLATE_SHARE = 0.5   # a line on >= 50% of pages is a header/footer
EDGE_LINES = 2            # only check the first/last 2 lines of each page for boilerplate
HEADING_SIZE_RATIO = 1.15  # 15% bigger than body text = heading
HEADER_BAND = 0.11        # top 11% of a page is the letterhead/running-header band


class ExtractionError(Exception):
    """File cannot be read (encrypted, corrupt, unsupported). Lets the worker retry, then DLQ."""


def extract(path):
    suffix = pathlib.Path(path).suffix.lower()
    if suffix == ".pdf":
        return _pdf(path)
    if suffix == ".csv":
        return [_frame_to_page(pd.read_csv(path, dtype=str, keep_default_na=False), 1)]
    if suffix == ".xlsx":
        sheets = pd.read_excel(path, sheet_name=None, dtype=str, keep_default_na=False)
        return [_frame_to_page(df, i + 1, sheet) for i, (sheet, df) in enumerate(sheets.items())]
    raise ExtractionError(f"unsupported file type: {suffix}")


# ---------- PDF ----------
def _pdf(path):
    try:
        pdf = pdfplumber.open(path)
        rendered = pypdfium2.PdfDocument(path)
    except Exception as exc:  # encrypted or corrupt
        raise ExtractionError(f"cannot open PDF: {exc!r}") from exc

    pages = []
    with pdf:
        for i, page in enumerate(pdf.pages):
            tables = page.find_tables()
            boxes = [t.bbox for t in tables]
            # Text OUTSIDE the tables, so table content is not counted twice
            outside = page.filter(lambda obj: not any(_inside(obj, b) for b in boxes))
            text = _text_with_headings(outside, page.height)
            md_tables = [_to_markdown(t.extract()) for t in tables]

            if len(text) + sum(map(len, md_tables)) >= MIN_CHARS:
                pages.append({"page": i + 1, "text": text, "tables": md_tables,
                              "method": "text", "ocr_confidence": None})
            else:
                image = rendered[i].render(scale=OCR_DPI / 72).to_pil()
                ocr_text, confidence = _ocr(image)
                pages.append({"page": i + 1, "text": ocr_text, "tables": [],
                              "method": "ocr", "ocr_confidence": confidence})
    rendered.close()
    return _strip_boilerplate(pages)


def _text_with_headings(page, height):
    """Page text with real headings marked '## ', judged by layout (font size/bold), not wording."""
    lines = page.extract_text_lines(return_chars=True, strip=True)
    sizes = [c["size"] for l in lines for c in l["chars"] if c["text"].strip()]
    if not sizes:
        return ""
    body = statistics.median(sizes)
    out = []
    for l in lines:
        chars = [c for c in l["chars"] if c["text"].strip()]
        if not chars:
            continue
        avg = sum(c["size"] for c in chars) / len(chars)
        bold = all("bold" in c["fontname"].lower() for c in chars)
        heading = (l["top"] >= height * HEADER_BAND and len(l["text"]) <= 100
                   and (avg >= body * HEADING_SIZE_RATIO or bold))
        out.append(("## " if heading else "") + l["text"])
    return "\n".join(out).strip()


def _inside(obj, box):
    x0, top, x1, bottom = box
    return obj.get("x0", 0) >= x0 and obj.get("x1", 0) <= x1 and obj.get("top", 0) >= top and obj.get("bottom", 0) <= bottom


def _to_markdown(rows):
    rows = [[(cell or "").replace("\n", " ").strip() for cell in row] for row in rows if row]
    if not rows:
        return ""
    header, body = rows[0], rows[1:]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def _ocr(image):
    """One Tesseract pass: rebuild the text line by line AND average the word confidences."""
    data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
    lines, confs = {}, []
    for i, word in enumerate(data["text"]):
        conf = float(data["conf"][i])
        if not word.strip() or conf < 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        confs.append(conf)
    text = "\n".join(" ".join(words) for _, words in sorted(lines.items()))
    confidence = round(sum(confs) / len(confs), 1) if confs else 0.0
    return text, confidence


def _strip_boilerplate(pages):
    """Drop header/footer lines that repeat across most pages (titles, page numbers)."""
    if len(pages) < 3:
        return pages
    def norm(line):
        return re.sub(r"\d+", "#", line.strip().lower())
    counts = collections.Counter()
    for p in pages:
        lines = p["text"].splitlines()
        edges = set(norm(l) for l in lines[:EDGE_LINES] + lines[-EDGE_LINES:] if l.strip())
        counts.update(edges)
    repeated = {line for line, n in counts.items() if n / len(pages) >= BOILERPLATE_SHARE}
    for p in pages:
        p["text"] = "\n".join(l for l in p["text"].splitlines() if norm(l) not in repeated).strip()
    return pages


# ---------- CSV / Excel ----------
def _frame_to_page(df, page_no, sheet=None):
    # One line per row as "column: value": keeps meaning for the LLM, and dtype=str keeps "0042" intact
    lines = ["; ".join(f"{col}: {val}" for col, val in row.items()) for _, row in df.iterrows()]
    return {"page": page_no, "text": "\n".join(lines), "tables": [], "method": "table",
            "ocr_confidence": None, **({"sheet": sheet} if sheet else {})}
