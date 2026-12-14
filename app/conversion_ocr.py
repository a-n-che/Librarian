"""Run the OCRmyPDF Python API under /opt/ocr/bin/python."""

import sys
from pathlib import Path


def main(source, output, *languages):
    import ocrmypdf

    return ocrmypdf.ocr(Path(source), Path(output), language=list(languages), mode="skip",
                        deskew=True, output_type="pdf", optimize=0, progress_bar=False, jobs=1,
                        plugins=[str(Path(__file__).with_name("conversion_ocr_plugin.py").resolve())])


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
