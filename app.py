"""Local web application for combining PDF files."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.utils import secure_filename

from pdf_combiner import CombineError, SourceDocument, combine_documents, is_image_file
from redactor import Area, RedactError, Rule, redact, render_page
from redactor import analyze as analyze_for_redaction


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024


def _download_name(value: str) -> str:
    stem = Path(value or "combined-document.pdf").stem
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "", stem).strip(" .")
    return f"{stem or 'combined-document'}.pdf"


@app.get("/")
def index() -> str:
    return render_template("index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": "pdf-combiner"}


@app.post("/combine")
def combine() -> Response:
    uploads = request.files.getlist("files")
    if not uploads or not any(item.filename for item in uploads):
        return jsonify(error="Choose at least one PDF or image to combine."), 400

    try:
        titles = json.loads(request.form.get("titles", "[]"))
        page_ranges = json.loads(request.form.get("page_ranges", "[]"))
    except json.JSONDecodeError:
        return jsonify(error="The document options could not be read."), 400
    if not isinstance(titles, list) or not isinstance(page_ranges, list):
        return jsonify(error="The document options could not be read."), 400

    sources: list[SourceDocument] = []
    for index, upload in enumerate(uploads):
        filename = secure_filename(upload.filename or "document.pdf") or "document.pdf"
        if Path(filename).suffix.lower() != ".pdf" and not is_image_file(filename):
            return jsonify(error=f"{filename} is not a PDF or image file (PDF, PNG, JPG)."), 400
        title = str(titles[index]) if index < len(titles) else Path(filename).stem
        page_range = str(page_ranges[index]) if index < len(page_ranges) else ""
        sources.append(SourceDocument(upload.stream, filename, title, page_range))

    include_cover = request.form.get("include_cover", "true").lower() == "true"
    try:
        output, _ = combine_documents(
            sources,
            include_cover=include_cover,
            document_title=request.form.get("document_title", "Combined document"),
            subtitle=request.form.get("subtitle", ""),
        )
    except CombineError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        app.logger.exception("Unexpected PDF combining error")
        return jsonify(error="The PDFs could not be combined. One of the files may be damaged."), 500

    filename = _download_name(request.form.get("output_name", "combined-document.pdf"))
    return Response(
        output.getvalue(),
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


# --------------------------------------------------------------------------- redaction

class RedactionStore:
    """Uploaded PDFs held in memory only, forgotten after an hour or when replaced."""

    TTL_SECONDS = 60 * 60
    MAX_DOCUMENTS = 6

    def __init__(self) -> None:
        self._items: dict[str, dict] = {}
        self._lock = threading.Lock()

    def _expire(self) -> None:
        cutoff = time.monotonic() - self.TTL_SECONDS
        for key in [key for key, item in self._items.items() if item["touched"] < cutoff]:
            del self._items[key]
        while len(self._items) > self.MAX_DOCUMENTS:
            del self._items[min(self._items, key=lambda key: self._items[key]["touched"])]

    def add(self, original: bytes) -> str:
        key = uuid.uuid4().hex
        with self._lock:
            self._items[key] = {"original": original, "redacted": None, "touched": time.monotonic()}
            self._expire()
        return key

    def get(self, key: str) -> dict | None:
        with self._lock:
            self._expire()
            item = self._items.get(key)
            if item:
                item["touched"] = time.monotonic()
            return item

    def forget(self, key: str) -> None:
        with self._lock:
            self._items.pop(key, None)


redaction_store = RedactionStore()


def _redaction_item(doc_id: str):
    item = redaction_store.get(doc_id)
    if item is None:
        return None, (jsonify(error="This PDF is no longer loaded. Open it again."), 404)
    return item, None


def _parse_redaction_request(payload) -> tuple[list[Rule], list[Area], bool]:
    if not isinstance(payload, dict):
        raise RedactError("The redaction options could not be read.")
    rules = []
    for entry in payload.get("rules") or []:
        if isinstance(entry, dict) and str(entry.get("text", "")).strip():
            rules.append(Rule(str(entry["text"])[:500], str(entry.get("replacement") or "")[:200]))
    areas = []
    for entry in payload.get("areas") or []:
        try:
            areas.append(Area(int(entry["page"]), *(float(entry[key]) for key in ("x0", "y0", "x1", "y1"))))
        except (KeyError, TypeError, ValueError):
            raise RedactError("A drawn box could not be read.") from None
    return rules, areas, bool(payload.get("flatten"))


@app.post("/redact/upload")
def redact_upload() -> Response:
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify(error="Choose a PDF to redact."), 400
    if Path(upload.filename).suffix.lower() != ".pdf":
        return jsonify(error="That file is not a PDF."), 400
    data = upload.read()
    try:
        summary = analyze_for_redaction(data)
    except RedactError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        app.logger.exception("Unexpected error reading a PDF for redaction")
        return jsonify(error="This PDF could not be read. It may be damaged."), 400
    summary["id"] = redaction_store.add(data)
    return jsonify(summary)


@app.post("/redact/<doc_id>/apply")
def redact_apply(doc_id: str) -> Response:
    item, error = _redaction_item(doc_id)
    if error:
        return error
    try:
        rules, areas, flatten = _parse_redaction_request(request.get_json(silent=True))
        result = redact(item["original"], rules, areas, flatten=flatten)
    except RedactError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        app.logger.exception("Unexpected redaction error")
        return jsonify(error="The redactions could not be applied to this PDF."), 500
    item["redacted"] = result.pdf
    item["version"] = item.get("version", 0) + 1
    return jsonify(
        version=item["version"],
        matches={str(page): rects for page, rects in result.matches.items()},
        counts=result.counts,
        verification=result.verification,
        text=result.text,
    )


@app.get("/redact/<doc_id>/page/<int:number>.png")
def redact_page(doc_id: str, number: int) -> Response:
    item, error = _redaction_item(doc_id)
    if error:
        return error
    view = request.args.get("view", "original")
    data = item["redacted"] if view == "redacted" else item["original"]
    if data is None:
        return jsonify(error="Nothing has been redacted yet."), 409
    try:
        image = render_page(data, number)
    except RedactError as exc:
        return jsonify(error=str(exc)), 404
    # Each URL names one fixed rendering (the redacted one carries its version), so the browser may reuse it.
    return Response(image, mimetype="image/png", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/redact/<doc_id>/download")
def redact_download(doc_id: str) -> Response:
    item, error = _redaction_item(doc_id)
    if error:
        return error
    if item["redacted"] is None:
        return jsonify(error="Nothing has been redacted yet."), 409
    filename = _download_name(request.args.get("name", "") or "redacted-document")
    return Response(
        item["redacted"],
        mimetype="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )


@app.delete("/redact/<doc_id>")
def redact_forget(doc_id: str) -> Response:
    redaction_store.forget(doc_id)
    return jsonify(ok=True)


@app.errorhandler(413)
def too_large(_error):
    return jsonify(error="The selected files are larger than the 500 MB upload limit."), 413


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8080, debug=False)
