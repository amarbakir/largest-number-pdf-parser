#!/usr/bin/env python3
"""
PDF Numeric Extractor (interview-ready starter)

Features:
- Per-page table-first extraction using pdfplumber, with a graceful Camelot attempt for vector tables.
- Context/units detection: currency + scale from nearby headers like "(in millions)".
- Robust numeric parsing (accounting negatives, percents, locales).
- Traceability: page number, bbox, header context, table_id, original string.
- Confidence scoring and CSV/JSONL output.
- Optional OCR fallback (requires pytesseract + poppler/pdf2image) for pages without text.

Usage:
  python extract_pdf_numbers.py input.pdf --out out.csv
  python extract_pdf_numbers.py input.pdf --out out.jsonl
"""
import argparse
import csv
import io
import json
import math
import re
import sys
from dataclasses import dataclass, asdict
from decimal import Decimal, InvalidOperation
from typing import Iterable, List, Optional, Tuple

# --- Third-party deps ---
# You'll need: pdfplumber
# Optional (auto-detected): camelot, tabula, pytesseract, pdf2image
import pdfplumber

# Try optional libs lazily
def _lazy_import(name):
    try:
        return __import__(name)
    except Exception:
        return None

camelot = _lazy_import("camelot")
tabula = _lazy_import("tabula")
pytesseract = _lazy_import("pytesseract")
pdf2image = _lazy_import("pdf2image")

SCALE_MAP = {
    "million": 1e6, "millions": 1e6, "mm": 1e6,
    "billion": 1e9, "billions": 1e9, "bn": 1e9,
    "thousand": 1e3, "thousands": 1e3,
}
CURRENCY_MAP = {
    "$": "USD", "usd": "USD", "us$": "USD",
    "€": "EUR", "eur": "EUR",
    "£": "GBP", "gbp": "GBP",
    "¥": "JPY", "jpy": "JPY", "cny": "CNY", "rmb": "CNY",
    "cad": "CAD", "aud": "AUD", "inr": "INR",
}

NUM_RE = re.compile(r"""
    ^\s*
    \(?-?      # optional opening paren or minus for negatives
    (?:\d{1,3}(?:[,\s]\d{3})+|\d+)
    (?:\.\d+)?
    \)?
    %?         # optional percent
    \s*$
""", re.X)

PERCENT_RE = re.compile(r"%\s*$")

HEADER_SCALE_RE = re.compile(
    r"""(?ix)
    (?:in\s+)?
    (?:\$|usd|eur|gbp|jpy|cny|cad|aud|inr)?
    \s*
    (?:thousand|thousands|k|million|millions|m|mm|billion|billions|bn|b)
    """
)

CURRENCY_RE = re.compile(r"""(?ix)(\$|usd|eur|gbp|jpy|cny|cad|aud|inr|€|£|¥)""")


@dataclass
class Extraction:
    metric: Optional[str]
    value_raw: str
    value_scaled: Optional[float]
    unit: Optional[str]
    currency: Optional[str]
    scale: Optional[float]
    page: int
    bbox: Tuple[float, float, float, float]
    header_context: str
    table_id: Optional[str]
    source_text: str
    confidence: float
    strategy: str


def normalize_number(s: str, scale: Optional[float], currency: Optional[str], locale: Optional[str] = None) -> Optional[float]:
    """Parse a numeric string like '(1,234.5)' or '1.234,56' or '—' and apply scale."""
    txt = s.strip()
    if not txt or txt in {"—", "–", "-", "—-", "N/A", "NA"}:
        return None

    # Detect percent; we don't scale percents by unit scale
    is_percent = bool(PERCENT_RE.search(txt))
    txt = txt.replace("%", "").strip()

    # Locale guess: if it contains '.' and ',' check which is decimal
    # Heuristic: if ',' appears and '.' appears, assume locale that groups with '.' and decimal ',' if last sep is ','
    # Else if only ',', check digits after ',' length to guess decimal vs thousands.
    raw = txt
    if "," in txt and "." in txt:
        # Decide decimal as the last occurring of , or .
        last_sep = max(txt.rfind(","), txt.rfind("."))
        decimal_sep = txt[last_sep]
        if decimal_sep == ",":
            txt = txt.replace(".", "").replace(",", ".")
        else:
            txt = txt.replace(",", "")
    elif "," in txt and "." not in txt:
        # If there are 3 digits after the comma anywhere -> likely thousands grouping
        parts = txt.split(",")
        if all(len(p) == 3 for p in parts[1:]):  # 1,234,567 style
            txt = txt.replace(",", "")
        else:
            # treat comma as decimal
            txt = txt.replace(",", ".")
    else:
        # Only '.' or neither → fine; remove spaces in grouping
        txt = txt.replace(" ", "")

    # Accounting negatives
    neg = txt.startswith("(") and txt.endswith(")")
    txt = txt.strip("()")
    try:
        val = Decimal(txt)
    except InvalidOperation:
        return None
    if neg:
        val = -val

    # Apply scale unless percent
    if is_percent:
        return float(val)
    if scale:
        val = val * Decimal(scale)

    return float(val)


def detect_scale_and_currency(near_text: str, backup_text: str) -> Tuple[Optional[float], Optional[str], Optional[str]]:
    """Return (scale, currency, unit_phrase) found in nearby header text."""
    text = near_text.lower()
    backup = backup_text.lower()
    scale = None
    unit_phrase = None
    # Scale detection
    for token, factor in SCALE_MAP.items():
        if re.search(rf"\b{re.escape(token)}\b", text):
            scale = factor
            unit_phrase = token
            break
    if not scale:
        for token, factor in SCALE_MAP.items():
            if re.search(rf"\b{re.escape(token)}\b", backup):
                scale = factor
                unit_phrase = token
                break
    # Currency detection
    currency = None
    # prefer symbols first
    if "$" in near_text or "€" in near_text or "£" in near_text or "¥" in near_text:
        # pick the first one you see
        for sym in ["$", "€", "£", "¥"]:
            if sym in near_text:
                currency = CURRENCY_MAP.get(sym, None)
                break
    else:
        for code in ["usd","eur","gbp","jpy","cny","cad","aud","inr"]:
            if re.search(rf"\b{code}\b", text):
                currency = CURRENCY_MAP.get(code, None)
                break
    if not currency:
        for code in ["usd","eur","gbp","jpy","cny","cad","aud","inr"]:
            if re.search(rf"\b{code}\b", backup):
                currency = CURRENCY_MAP.get(code, None)
                break
    return scale, currency, unit_phrase


def is_numeric_cell(s: str) -> bool:
    return bool(NUM_RE.match(s or ""))


def bbox_of_cell(cell) -> Tuple[float, float, float, float]:
    # pdfplumber table cells can be given as dicts with x0,y0,x1,y1; fallback to (0,0,0,0)
    try:
        return (float(cell["x0"]), float(cell["top"]), float(cell["x1"]), float(cell["bottom"]))
    except Exception:
        return (0.0, 0.0, 0.0, 0.0)


def gather_header_context(page: pdfplumber.page.Page, table_bbox: Tuple[float,float,float,float], max_lines: int = 6) -> str:
    """Collect lines immediately above the table to serve as header context, up to max_lines."""
    x0, top, x1, _ = table_bbox
    # Pull words/lines above top within a band
    band_top = max(0, top - 120)  # 120 pts above
    lines = []
    for line in page.extract_text_lines():
        # each line: {'text', 'x0','x1','top','bottom' ...}
        if band_top <= line["bottom"] <= top and not line["text"].strip().startswith("Note"):
            lines.append(line)
    # sort descending by y (closest first), then take up to max_lines
    lines.sort(key=lambda l: -l["bottom"])
    ctx = " | ".join(l["text"].strip() for l in lines[:max_lines])
    return ctx


def extract_tables_pdfplumber(page: pdfplumber.page.Page):
    # Try using pdfplumber's basic table extraction
    try:
        return page.extract_tables(table_settings={
            "vertical_strategy": "lines",
            "horizontal_strategy": "lines",
            "intersection_tolerance": 5,
            "min_words_vertical": 1,
            "min_words_horizontal": 1,
            "snap_tolerance": 3,
        })
    except Exception:
        return []


def try_camelot_tables(pdf_path: str, pageno: int):
    if camelot is None:
        return []
    try:
        tables = camelot.read_pdf(pdf_path, flavor="lattice", pages=str(pageno))
        return [t.df for t in tables] if tables else []
    except Exception:
        return []


def page_has_text(page: pdfplumber.page.Page) -> bool:
    try:
        return len(page.extract_words()) > 0
    except Exception:
        return False


def ocr_page_image(page: pdfplumber.page.Page):
    # Optional OCR path: render with pdfplumber (PIL image) or pdf2image (if available and preferable)
    if pytesseract is None:
        return None
    try:
        im = page.to_image(resolution=300).original  # PIL image
        data = pytesseract.image_to_data(im, output_type='data.frame')  # requires pandas
        # Fallback if pandas missing
        if hasattr(data, "to_dict"):
            words = []
            for (_, row) in data.iterrows():
                if isinstance(row.get("text"), str) and row.get("conf", 0) != -1:
                    words.append({
                        "text": row["text"],
                        "x0": float(row["left"]),
                        "top": float(row["top"]),
                        "x1": float(row["left"] + row["width"]),
                        "bottom": float(row["top"] + row["height"]),
                    })
            return words
        return None
    except Exception:
        return None


def extract_from_tables(pdf_path: str, page: pdfplumber.page.Page, pageno: int) -> Iterable[Extraction]:
    # Collect candidate tables from camelot first (vector grid), then pdfplumber (line-based)
    plumber_tables = extract_tables_pdfplumber(page) or []
    camelot_tables = try_camelot_tables(pdf_path, pageno)

    results: List[Extraction] = []
    table_id = 0
    # backup context should be the first 3 lines of the page if available
    backup_context = " | ".join(line["text"] for line in page.extract_text_lines()[:3]) if page.extract_text_lines() else "" 
    for tbl in camelot_tables + plumber_tables:
        table_id += 1
        # Get table bbox if possible
        try:
            # pdfplumber doesn't directly return bbox with extract_tables; approximate using page crop
            tbl_bbox = (page.bbox[0], page.bbox[1], page.bbox[2], page.bbox[3])
        except Exception:
            tbl_bbox = (0,0,0,0)

        header_context = gather_header_context(page, tbl_bbox, max_lines=6)
        scale, currency, unit_phrase = detect_scale_and_currency(header_context, backup_context)
        unit = None
        if unit_phrase:
            unit = f"{unit_phrase}" if not unit_phrase.endswith('s') else f"in {unit_phrase}"

        # Assume first row/col are headers when non-numeric
        # Convert tbl to 2D list of strings
        if hasattr(tbl, "values"):  # pandas DataFrame from camelot
            rows = [[str(x or "").strip() for x in row] for row in tbl.values.tolist()]
        else:
            rows = [[str(x or "").strip() for x in row] for row in tbl]

        if not rows:
            continue

        # Heuristic header rows/cols
        header_rows = 1 if any(not is_numeric_cell(c) for c in rows[0]) else 0
        header_cols = 1 if any(not is_numeric_cell(r[0]) for r in rows) else 0

        col_headers = rows[0] if header_rows else [f"col_{j}" for j in range(len(rows[0]))]

        for i, row in enumerate(rows[header_rows:], start=header_rows):
            metric_left = row[0] if header_cols and row else None
            for j, cell in enumerate(row[header_cols:], start=header_cols):
                value_raw = cell
                if not is_numeric_cell(value_raw):
                    continue
                # build metric: left header + top header if available
                metric_parts = []
                if metric_left:
                    metric_parts.append(metric_left)
                if j < len(col_headers):
                    metric_parts.append(col_headers[j])
                metric = " - ".join([p for p in map(lambda x: (x or "").strip(), metric_parts) if p])

                value_scaled = normalize_number(value_raw, scale=scale, currency=currency)
                conf = 0.8
                if scale is None and currency is None:
                    conf -= 0.2
                if metric_left is None and (j >= len(col_headers) or not col_headers[j]):
                    conf -= 0.1

                results.append(Extraction(
                    metric=metric or None,
                    value_raw=value_raw,
                    value_scaled=value_scaled,
                    unit=unit,
                    currency=currency,
                    scale=scale,
                    page=pageno,
                    bbox=tbl_bbox,
                    header_context=header_context,
                    table_id=f"p{pageno}_t{table_id}",
                    source_text=value_raw,
                    confidence=conf,
                    strategy="table"
                ))
    return results


def extract_inline_numbers(page: pdfplumber.page.Page, pageno: int) -> Iterable[Extraction]:
    text = page.extract_text() or ""
    if not text.strip():
        return []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    results = []
    # backup context should be the first 3 lines of the page
    backup_context = " | ".join(line["text"] for line in page.extract_text_lines()[:3]) if page.extract_text_lines() else ""
    # Build a sliding window of 2 previous lines as context
    for idx, line in enumerate(lines):
        # find number tokens
        tokens = re.findall(r"[-(]?\d{1,3}(?:,\d{3})*(?:\.\d+)?\)?%?", line)
        if not tokens:
            continue
        context = " | ".join(lines[max(0, idx-2):idx+1])
        scale, currency, unit_phrase = detect_scale_and_currency(context, backup_context)
        unit = f"in {unit_phrase}" if unit_phrase else None
        for tok in tokens:
            if not is_numeric_cell(tok):
                continue
            value_scaled = normalize_number(tok, scale=scale, currency=currency)
            conf = 0.55  # lower confidence for inline
            if scale or currency:
                conf += 0.1
            results.append(Extraction(
                metric=None,
                value_raw=tok,
                value_scaled=value_scaled,
                unit=unit,
                currency=currency,
                scale=scale,
                page=pageno,
                bbox=(0,0,0,0),
                header_context=context,
                table_id=None,
                source_text=line,
                confidence=conf,
                strategy="inline"
            ))
    return results


def extract_pdf(path: str) -> List[Extraction]:
    out: List[Extraction] = []
    with pdfplumber.open(path) as pdf:
        for pageno, page in enumerate(pdf.pages, start=1):
            # If page has text, we do text/table path; else try OCR
            if page_has_text(page):
                out.extend(extract_from_tables(path, page, pageno))
                out.extend(extract_inline_numbers(page, pageno))
            else:
                # Optional OCR
                words = ocr_page_image(page)
                if words:
                    # Simple inline extraction from OCR text
                    text = " ".join(w["text"] for w in words if isinstance(w.get("text"), str))
                    faux_page = type("Faux", (), {"extract_text": lambda self=None: text})
                    out.extend(extract_inline_numbers(faux_page, pageno))  # type: ignore
    return out


def write_csv(rows: List[Extraction], out_path: str):
    fieldnames = list(asdict(rows[0]).keys()) if rows else [
        "metric","value_raw","value_scaled","unit","currency","scale","page","bbox","header_context","table_id","source_text","confidence"
    ]
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            row = asdict(r)
            # make bbox JSON-friendly
            row["bbox"] = list(row["bbox"])
            w.writerow(row)


def write_jsonl(rows: List[Extraction], out_path: str):
    with open(out_path, "w", encoding="utf-8") as f:
        for r in rows:
            obj = asdict(r)
            obj["bbox"] = list(obj["bbox"])
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def main():
    ap = argparse.ArgumentParser(description="Extract numerical data and context from a PDF.")
    ap.add_argument("pdf", help="Path to input PDF")
    ap.add_argument("--out", required=True, help="Output file (.csv or .jsonl)")
    args = ap.parse_args()

    rows = extract_pdf(args.pdf)

    # Basic consistency check: drop exact duplicate (metric, page, value_raw, table_id)
    seen = set()
    deduped = []
    for r in rows:
        key = (r.metric, r.page, r.value_raw, r.table_id)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(r)

    if args.out.lower().endswith(".csv"):
        write_csv(deduped, args.out)
    elif args.out.lower().endswith(".jsonl"):
        write_jsonl(deduped, args.out)
    else:
        print("Output must be .csv or .jsonl", file=sys.stderr)
        sys.exit(2)

    print(f"Wrote {len(deduped)} rows to {args.out}")
    
    # print largest value raw
    largest_value_raw = max(r.value_raw for r in deduped if r.value_raw is not None)
    print(f"Largest value raw: {largest_value_raw}")
    
    # print largest value scaled
    largest_value_scaled = max(r.value_scaled for r in deduped if r.value_scaled is not None)
    print(f"Largest value scaled: {largest_value_scaled}")   

if __name__ == "__main__":
    main()
