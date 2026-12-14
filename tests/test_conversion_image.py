"""Run inside the conversion image with pytest, or directly using Python's unittest."""

import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.conversion import convert_file


def text_pdf(file):
    # Minimal, real PDF with one text stream and a conventional xref table.
    stream = b"BT /F1 24 Tf 55 700 Td (Librarian conversion acceptance corpus) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    body = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(body))
        body.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    startxref = len(body)
    body.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for pos in offsets:
        body.extend(f"{pos:010} 00000 n \n".encode())
    body.extend(b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % startxref)
    file.write_bytes(body)


@unittest.skipUnless(Path("/opt/docling/bin/python").is_file() and Path("/opt/ocr/bin/ocrmypdf").is_file(),
                     "requires librarian-convert image and its local model weights")
class RealConversionImageTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.source = base / "entry" / "samples"
        self.source.mkdir(parents=True)
        self.results = base / "results"
        self.env = patch.dict(os.environ, {"LIBRARIAN_ENTRY_POINT": str(base / "entry"),
                                           "LIBRARIAN_RESULTS_DIR": str(self.results)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.kb = str(uuid4())

    def scan_image(self):
        from PIL import Image, ImageDraw, ImageFont

        page = Image.new("RGB", (1800, 1800), "white")
        drawing = ImageDraw.Draw(page)
        font = ImageFont.truetype("DejaVuSans.ttf", 60)
        lines = ["Librarian conversion acceptance corpus", "Документы библиотеки и история поиска"]
        for number, line in enumerate(lines):
            drawing.text((100, 180 + 115 * number), line, fill="black", font=font)
        return page

    def verify_doc(self, name, expected):
        meta = convert_file(kb_id=self.kb, kb_source="samples", source_path=name,
                            document_id=str(uuid4()), settings_snapshot={"pipeline.time_per_file_s": 600})
        self.assertEqual(meta["pages"], 1)
        archive = self.results / self.kb / meta["archive_name"]
        with zipfile.ZipFile(archive) as pkg:
            text = pkg.read("document.md").decode().casefold()
            self.assertIn(expected, text)
        self.assertTrue((self.results / self.kb / (name + ".md/index.html")).is_file())

    def test_native_pdf(self):
        text_pdf(self.source / "text.pdf")
        self.verify_doc("text.pdf", "acceptance")

    def test_scanned_pdf(self):
        self.scan_image().save(self.source / "scan.pdf", resolution=200)
        self.verify_doc("scan.pdf", "библиотеки")

    def test_djvu(self):
        bmp = self.source / "page.ppm"
        self.scan_image().save(bmp)
        subprocess.run(["c44", "-dpi", "200", str(bmp), str(self.source / "sample.djvu")], check=True)
        self.verify_doc("sample.djvu", "библиотеки")


if __name__ == "__main__":
    unittest.main()
