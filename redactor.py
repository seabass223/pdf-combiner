"""Remove or replace sensitive information in a PDF before sharing it.

Redaction here is real removal: matched text is deleted from the page content
(not just covered), image pixels under a redacted area are blanked, and the
file is rebuilt so no unreferenced copy of the original content survives.
Metadata, attachments, comments, links, form data, bookmarks and scripts are
stripped as well, and the result is checked again after it is written.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import pymupdf


# Text extraction/search flags: keep off-page text (no media-box clipping) so
# hidden text outside the visible page is found and removed too; expand
# ligatures so "fi" in a search term matches the single-glyph ligature.
TEXT_FLAGS = pymupdf.TEXT_DEHYPHENATE | pymupdf.TEXT_PRESERVE_WHITESPACE
REPLACEMENT_FONT = "helv"
MAX_RULES = 500
MAX_AREAS = 2000


class RedactError(ValueError):
    """A user-facing problem with the PDF or the redaction request."""


@dataclass(frozen=True)
class Rule:
    text: str
    replacement: str = ""  # empty: black it out


@dataclass(frozen=True)
class Area:
    page: int  # 0-based
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class RedactResult:
    pdf: bytes
    matches: dict[int, list[dict]] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    verification: dict = field(default_factory=dict)
    text: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- detection

def _luhn_ok(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


# (category, label, pattern, enabled by default, validator)
DETECTORS: list[tuple[str, str, re.Pattern, bool, object]] = [
    ("email", "Email addresses", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), True, None),
    ("ssn", "Social Security numbers", re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])"), True, None),
    (
        "card",
        "Card numbers",
        re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])"),
        True,
        lambda value: 13 <= len(re.sub(r"\D", "", value)) <= 19 and _luhn_ok(re.sub(r"\D", "", value)),
    ),
    (
        "phone",
        "Phone numbers",
        re.compile(r"(?<![\w-])(?:\+?1[ .-]?)?(?:\(\d{3}\)[ .-]?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])"),
        True,
        None,
    ),
    ("ip", "IP addresses", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"), True,
     lambda value: all(int(part) <= 255 for part in value.split("."))),
    (
        "date",
        "Dates",
        re.compile(
            r"(?<!\d)(?:\d{1,2}[/-]\d{1,2}[/-](?:\d{4}|\d{2})|\d{4}-\d{2}-\d{2}|"
            r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.? \d{1,2},? \d{4})(?!\d)"
        ),
        False,
        None,
    ),
    ("account", "Account and ID numbers", re.compile(r"(?<![\w-])(?=[A-Z0-9-]*\d)[A-Z0-9]{2,}(?:-?[A-Z0-9]){5,}(?![\w-])"), True,
     lambda value: sum(char.isdigit() for char in value) >= 7),
]
LABELS = {"email": "EMAIL", "ssn": "SSN", "card": "CARD", "phone": "PHONE", "ip": "IP", "account": "ID", "date": "DATE"}


def open_pdf(data: bytes) -> pymupdf.Document:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise RedactError("This file could not be opened as a PDF.") from exc
    if doc.needs_pass:
        doc.close()
        raise RedactError("This PDF is password protected. Remove the password first, then try again.")
    if doc.page_count == 0:
        doc.close()
        raise RedactError("This PDF has no pages.")
    return doc


def page_text(page: pymupdf.Page) -> str:
    return page.get_text("text", flags=TEXT_FLAGS)


def analyze(data: bytes) -> dict:
    """Describe the PDF and suggest values that look sensitive."""
    doc = open_pdf(data)
    try:
        pages = []
        warnings = []
        found: dict[tuple[str, str], dict] = {}
        scanned = []
        for number, page in enumerate(doc):
            pages.append({"width": page.rect.width, "height": page.rect.height})
            text = page_text(page)
            if len(text.strip()) < 25 and page.get_images():
                scanned.append(number + 1)
            claimed: list[tuple[int, int]] = []
            for category, _label, pattern, _default, validator in DETECTORS:
                for match in pattern.finditer(text):
                    value = match.group(0).strip()
                    if validator and not validator(value):
                        continue
                    # A span already claimed by a more specific detector wins.
                    if any(start < match.end() and match.start() < end for start, end in claimed):
                        continue
                    claimed.append((match.start(), match.end()))
                    key = (category, value.lower())
                    entry = found.setdefault(key, {"category": category, "value": value, "count": 0, "pages": []})
                    entry["count"] += 1
                    if number + 1 not in entry["pages"]:
                        entry["pages"].append(number + 1)
        if scanned:
            listed = ", ".join(map(str, scanned[:12])) + ("…" if len(scanned) > 12 else "")
            warnings.append(
                f"Page{'s' if len(scanned) > 1 else ''} {listed} look{'' if len(scanned) > 1 else 's'} scanned: "
                "words inside images can't be searched. Drag boxes over anything sensitive, "
                "and turn on “Convert pages to images”."
            )
        order = {category: index for index, (category, *_rest) in enumerate(DETECTORS)}
        suggestions = sorted(found.values(), key=lambda item: (order[item["category"]], item["pages"][0]))
        counters: dict[str, int] = {}
        for item in suggestions:
            counters[item["category"]] = counters.get(item["category"], 0) + 1
            item["replacement"] = f"[{LABELS[item['category']]} {counters[item['category']]}]"
            item["enabled"] = next(default for cat, _l, _p, default, _v in DETECTORS if cat == item["category"])
        categories = [{"category": cat, "label": label} for cat, label, *_rest in DETECTORS]
        return {
            "page_count": doc.page_count,
            "pages": pages,
            "suggestions": suggestions,
            "categories": categories,
            "warnings": warnings,
        }
    finally:
        doc.close()


# --------------------------------------------------------------------------- redaction

def _fit_fontsize(text: str, rect: pymupdf.Rect) -> float:
    width = pymupdf.get_text_length(text, fontname=REPLACEMENT_FONT, fontsize=1) or 1
    return max(3.0, min(rect.height * 0.7, rect.width / width, 14.0))


def _latin1(text: str) -> str:
    return text.encode("latin-1", "replace").decode("latin-1")


def _mostly_inside(rect: pymupdf.Rect, others: list[pymupdf.Rect]) -> bool:
    area = abs(rect) or 1
    return any(abs(rect & other) / area > 0.6 for other in others)


def _strip_extras(doc: pymupdf.Document) -> None:
    """Fold visible form values/annotations into the page, then drop the rest."""
    try:
        doc.bake(annots=True, widgets=True)
    except Exception:
        pass
    for page in doc:
        for xref in [annot.xref for annot in page.annots()]:
            annot = page.load_annot(xref)
            if annot:
                page.delete_annot(annot)
        for link in page.get_links():
            page.delete_link(link)
    doc.set_toc([])


def _scrub(doc: pymupdf.Document) -> None:
    doc.scrub(
        attached_files=True,
        clean_pages=True,
        embedded_files=True,
        hidden_text=False,  # would erase the searchable text layer of OCR'd scans
        javascript=True,
        metadata=True,
        redactions=False,
        remove_links=True,
        reset_fields=True,
        reset_responses=True,
        thumbnails=True,
        xml_metadata=True,
    )
    doc.set_metadata({})
    try:
        doc.del_xml_metadata()
    except Exception:
        pass


def _flatten(doc: pymupdf.Document, dpi: int = 150) -> pymupdf.Document:
    flat = pymupdf.open()
    for page in doc:
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        new_page = flat.new_page(width=page.rect.width, height=page.rect.height)
        new_page.insert_image(new_page.rect, stream=pix.tobytes("jpeg", jpg_quality=85))
    return flat


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def verify(data: bytes, rules: list[Rule]) -> dict:
    """Re-open the written file and confirm nothing that was hidden is still there."""
    doc = open_pdf(data)
    try:
        texts = [page.get_text("text", flags=TEXT_FLAGS, sort=True) for page in doc]
        normalized = [_normalize(text) for text in texts]
        remaining = []
        for rule in rules:
            needle = _normalize(rule.text)
            if not needle:
                continue
            # A replacement that contains the original (e.g. "Smith" -> "Smith J.") is not a leak.
            if needle in _normalize(rule.replacement):
                continue
            pages = [index + 1 for index, text in enumerate(normalized) if needle in text]
            if pages:
                remaining.append({"text": rule.text, "pages": pages})
        metadata = {key: value for key, value in (doc.metadata or {}).items() if value and key not in ("format", "encryption")}
        extras = {
            "metadata": bool(metadata) or bool(doc.get_xml_metadata()),
            "attachments": doc.embfile_count() > 0,
            "annotations": any(True for page in doc for _ in page.annots()),
            "links": any(page.get_links() for page in doc),
            "bookmarks": bool(doc.get_toc()),
        }
        leftovers = [name for name, present in extras.items() if present]
        return {
            "ok": not remaining and not leftovers,
            "remaining": remaining,
            "leftovers": leftovers,
            "checked": len([rule for rule in rules if rule.text.strip()]),
            "text": texts,
        }
    finally:
        doc.close()


def redact(data: bytes, rules: list[Rule], areas: list[Area], flatten: bool = False) -> RedactResult:
    rules = [Rule(rule.text.strip(), rule.replacement.strip()) for rule in rules if rule.text and rule.text.strip()]
    if len(rules) > MAX_RULES or len(areas) > MAX_AREAS:
        raise RedactError("Too many items to redact in one go.")
    # Longest first, so "John Smith" wins over a separate rule for "John".
    rules.sort(key=lambda rule: len(rule.text), reverse=True)

    doc = open_pdf(data)
    try:
        _strip_extras(doc)
        matches: dict[int, list[dict]] = {}
        counts: dict[str, int] = {rule.text: 0 for rule in rules}
        for number, page in enumerate(doc):
            claimed: list[pymupdf.Rect] = []
            replacements: list[tuple[pymupdf.Rect, str]] = []
            page_matches = []
            for rule in rules:
                for rect in page.search_for(rule.text, flags=TEXT_FLAGS):
                    if rect.is_empty or _mostly_inside(rect, claimed):
                        continue
                    claimed.append(rect)
                    counts[rule.text] += 1
                    fill = (1, 1, 1) if rule.replacement else (0, 0, 0)
                    page.add_redact_annot(rect, fill=fill, cross_out=False)
                    if rule.replacement:
                        replacements.append((rect, rule.replacement))
                    page_matches.append(
                        {"x0": rect.x0, "y0": rect.y0, "x1": rect.x1, "y1": rect.y1, "rule": rule.text,
                         "replacement": rule.replacement}
                    )
            for area in areas:
                if area.page != number:
                    continue
                rect = pymupdf.Rect(area.x0, area.y0, area.x1, area.y1).normalize() & page.rect
                if rect.is_empty:
                    continue
                page.add_redact_annot(rect, fill=(0, 0, 0), cross_out=False)
            if page_matches:
                matches[number] = page_matches
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                text=pymupdf.PDF_REDACT_TEXT_REMOVE,
            )
            for rect, replacement in replacements:
                label = _latin1(replacement)
                size = _fit_fontsize(label, rect)
                baseline = rect.y0 + (rect.height + size * 0.7) / 2
                page.insert_text((rect.x0, baseline), label, fontname=REPLACEMENT_FONT, fontsize=size, color=(0, 0, 0))
        _scrub(doc)

        if flatten:
            flat = _flatten(doc)
            doc.close()
            doc = flat
            doc.set_metadata({})
        output = doc.tobytes(garbage=4, deflate=True, clean=True, no_new_id=False)
    finally:
        doc.close()

    report = verify(output, rules)
    text = report.pop("text")
    return RedactResult(pdf=output, matches=matches, counts=counts, verification=report, text=text)


def render_page(data: bytes, number: int, zoom: float = 1.5) -> bytes:
    doc = open_pdf(data)
    try:
        if not 0 <= number < doc.page_count:
            raise RedactError("That page does not exist.")
        return doc[number].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False).tobytes("png")
    finally:
        doc.close()
