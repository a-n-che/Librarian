"""The only module executed in the Docling Python environment."""

import sys
from pathlib import Path


def main(pdf: str, output: str, weights: str):
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    options = PdfPipelineOptions(artifacts_path=Path(weights), do_ocr=False)
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
    result = converter.convert(Path(pdf))
    if str(result.status.value).lower() != "success":
        raise RuntimeError("Docling did not finish the document")
    Path(output).write_text(result.document.export_to_markdown(), encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
