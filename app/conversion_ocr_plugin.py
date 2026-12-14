"""Make the converter's file deadline the sole OCR deadline (OCRmyPDF 17.14)."""

from ocrmypdf import hookimpl


@hookimpl(tryfirst=True)
def get_ocr_engine(options):
    # This hook also runs in OCRmyPDF's page workers, after options validation.
    # Tesseract's stock 180-second timeout substitutes an empty text layer;
    # passing None to its process waits leaves termination to the file supervisor.
    if options is not None:
        options.tesseract.timeout = None
        options.tesseract.non_ocr_timeout = None
    # Pluggy then supplies the normal built-in Tesseract engine.
