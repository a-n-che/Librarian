"""Run with the dedicated OCR interpreter to exercise the pinned OCRmyPDF engine."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec("ocrmypdf"), "requires dedicated OCR environment")
class OcrDeadlineTest(unittest.TestCase):
    def test_native_tesseract_calls_defer_to_the_file_supervisor(self):
        from ocrmypdf import OcrOptions
        from ocrmypdf.api import setup_plugin_infrastructure

        from app import conversion_ocr_plugin

        manager = setup_plugin_infrastructure(plugins=[Path(conversion_ocr_plugin.__file__)])
        options = OcrOptions(input_file=Path("input.pdf"), output_file=Path("output.pdf"))
        engine = manager.get_ocr_engine(options=options)
        with tempfile.TemporaryDirectory() as tmp, patch("ocrmypdf._exec.tesseract.run") as run:
            run.return_value.stdout = b""
            image = Path(tmp, "page.png")
            hocr = Path(tmp, "page.hocr")
            hocr.touch()
            engine.get_deskew(image, options)
            engine.generate_hocr(image, hocr, Path(tmp, "page.txt"), options)
        self.assertEqual(run.call_count, 2)
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], [None, None])


if __name__ == "__main__":
    unittest.main()
