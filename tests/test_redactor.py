import io
import unittest
import zlib

import pikepdf
from pypdf import PdfReader
from reportlab.pdfgen import canvas

import redactor
from app import app


def sensitive_pdf() -> bytes:
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream)
    pdf.setTitle("Records for Jane Doe")
    pdf.setAuthor("Jane Doe")
    pdf.drawString(72, 720, "Patient: Jane Doe, SSN 123-45-6789")
    pdf.drawString(72, 700, "Email jane.doe@example.com phone (555) 123-4567")
    pdf.drawString(72, 680, "Card 4111 1111 1111 1111, visit on 03/14/2024")
    pdf.drawString(72, 660, "Diagnosis notes stay readable.")
    pdf.linkURL("mailto:jane.doe@example.com", (72, 690, 300, 710))
    pdf.bookmarkPage("p1")
    pdf.addOutlineEntry("Jane Doe record", "p1")
    pdf.showPage()
    pdf.drawString(72, 720, "Page two mentions JANE DOE again.")
    pdf.save()
    return stream.getvalue()


def all_raw_bytes(data: bytes) -> bytes:
    """Every stream in the file, decoded, plus the file itself."""
    chunks = [data]
    with pikepdf.open(io.BytesIO(data)) as pdf:
        for obj in pdf.objects:
            if isinstance(obj, pikepdf.Stream):
                try:
                    chunks.append(obj.read_bytes())
                except pikepdf.PdfError:
                    chunks.append(obj.read_raw_bytes())
    return b"".join(chunks)


class AnalyzeTests(unittest.TestCase):
    def test_detects_common_sensitive_values(self):
        result = redactor.analyze(sensitive_pdf())
        found = {(item["category"], item["value"]) for item in result["suggestions"]}
        self.assertIn(("email", "jane.doe@example.com"), found)
        self.assertIn(("ssn", "123-45-6789"), found)
        self.assertIn(("card", "4111 1111 1111 1111"), found)
        self.assertIn(("phone", "(555) 123-4567"), found)
        self.assertIn(("date", "03/14/2024"), found)
        self.assertEqual(result["page_count"], 2)
        date = next(item for item in result["suggestions"] if item["category"] == "date")
        self.assertFalse(date["enabled"])
        self.assertEqual(date["replacement"], "[DATE 1]")

    def test_card_numbers_must_pass_luhn(self):
        self.assertTrue(redactor._luhn_ok("4111111111111111"))
        self.assertFalse(redactor._luhn_ok("4111111111111112"))

    def test_rejects_non_pdf(self):
        with self.assertRaises(redactor.RedactError):
            redactor.analyze(b"not a pdf at all")


class RedactTests(unittest.TestCase):
    def setUp(self):
        self.data = sensitive_pdf()

    def test_removed_text_is_gone_from_the_file_not_just_covered(self):
        rules = [
            redactor.Rule("Jane Doe", "Patient A"),
            redactor.Rule("123-45-6789"),
            redactor.Rule("jane.doe@example.com", "[EMAIL]"),
        ]
        result = redactor.redact(self.data, rules, [])
        raw = all_raw_bytes(result.pdf).lower()
        for secret in (b"jane", b"doe", b"6789", b"example.com"):
            self.assertNotIn(secret, raw, secret)
        self.assertTrue(result.verification["ok"], result.verification)
        self.assertEqual(result.counts["Jane Doe"], 2)  # case-insensitive, both pages

        text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(result.pdf)).pages)
        self.assertIn("Patient A", text)
        self.assertIn("[EMAIL]", text)
        self.assertIn("Diagnosis notes stay readable.", text)

    def test_metadata_links_and_bookmarks_are_stripped(self):
        result = redactor.redact(self.data, [], [])
        with pikepdf.open(io.BytesIO(result.pdf)) as pdf:
            info = {key: str(value) for key, value in pdf.docinfo.items()} if "/Info" in pdf.trailer else {}
            self.assertFalse(any("Jane" in value for value in info.values()), info)
            self.assertNotIn("/Outlines", pdf.Root)
            self.assertNotIn("/Metadata", pdf.Root)
            for page in pdf.pages:
                self.assertFalse(page.obj.get("/Annots"))
        self.assertEqual(result.verification["leftovers"], [])

    def test_drawn_area_removes_text_underneath(self):
        # "Diagnosis notes" line sits at y=660 from the bottom: 842-660 = 182 from the top.
        result = redactor.redact(self.data, [], [redactor.Area(0, 60, 168, 400, 188)])
        text = PdfReader(io.BytesIO(result.pdf)).pages[0].extract_text()
        self.assertNotIn("Diagnosis", text)
        self.assertIn("Patient", text)

    def test_longer_rule_wins_over_overlapping_shorter_rule(self):
        result = redactor.redact(self.data, [redactor.Rule("Jane", "J."), redactor.Rule("Jane Doe", "Patient A")], [])
        matches = result.matches[0]
        full = [m for m in matches if m["rule"] == "Jane Doe"]
        short = [m for m in matches if m["rule"] == "Jane"]
        self.assertEqual(len(full), 1)
        # The only separate "Jane" hit is inside the email address on the next line, not inside "Jane Doe".
        self.assertEqual(len(short), 1)
        self.assertGreater(short[0]["y0"], full[0]["y1"] - 1)

    def test_flatten_leaves_no_text_layer(self):
        result = redactor.redact(self.data, [redactor.Rule("Jane Doe")], [], flatten=True)
        reader = PdfReader(io.BytesIO(result.pdf))
        self.assertEqual(len(reader.pages), 2)
        self.assertEqual("".join(page.extract_text() for page in reader.pages).strip(), "")
        self.assertTrue(result.verification["ok"])

    def test_missing_rule_is_reported_with_zero_count(self):
        result = redactor.redact(self.data, [redactor.Rule("Nobody Here")], [])
        self.assertEqual(result.counts["Nobody Here"], 0)


class RedactRouteTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.client = app.test_client()

    def upload(self):
        response = self.client.post(
            "/redact/upload",
            data={"file": (io.BytesIO(sensitive_pdf()), "jane-doe-records.pdf")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def test_full_flow(self):
        summary = self.upload()
        doc_id = summary["id"]
        self.assertEqual(self.client.get(f"/redact/{doc_id}/download").status_code, 409)

        rules = [{"text": item["value"], "replacement": item["replacement"]} for item in summary["suggestions"]]
        rules.append({"text": "Jane Doe", "replacement": ""})
        response = self.client.post(
            f"/redact/{doc_id}/apply",
            json={"rules": rules, "areas": [{"page": 1, "x0": 10, "y0": 10, "x1": 50, "y1": 50}], "flatten": False},
        )
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(response.json["verification"]["ok"])
        self.assertIn("0", response.json["matches"])

        page = self.client.get(f"/redact/{doc_id}/page/0.png?view=redacted")
        self.assertEqual(page.mimetype, "image/png")

        download = self.client.get(f"/redact/{doc_id}/download?name=for-ai")
        self.assertEqual(download.mimetype, "application/pdf")
        self.assertIn('filename="for-ai.pdf"', download.headers["Content-Disposition"])
        self.assertNotIn(b"jane", all_raw_bytes(download.data).lower())

        self.client.delete(f"/redact/{doc_id}")
        self.assertEqual(self.client.get(f"/redact/{doc_id}/download").status_code, 404)

    def test_rejects_bad_upload(self):
        response = self.client.post(
            "/redact/upload", data={"file": (io.BytesIO(b"x"), "notes.txt")}, content_type="multipart/form-data"
        )
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
