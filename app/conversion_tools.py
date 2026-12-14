"""Format-specific converter adapters. The caller runs these in a bounded process group."""

import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from .conversion_package import ConversionError, image_is_valid, validated_entries, warning


def command(args, tool, work, *, stdout=None, code="FAILED"):
    environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "CUDA_VISIBLE_DEVICES",
                   "OMP_NUM_THREADS", "LD_LIBRARY_PATH", "TESSDATA_PREFIX") if key in os.environ}
    # Native libraries can write transient caches. Scope their home to this job,
    # outside the generated package, and never pass broker or database credentials.
    tool_home = work.parent / ".tool-home" if work.name == "package" else work / ".tool-home"
    tool_home.mkdir(exist_ok=True)
    environment.update({key: str(tool_home) for key in ("HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR")})
    environment.update({"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "HF_HUB_OFFLINE": "1",
                        "TRANSFORMERS_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1"})
    try:
        with tempfile.TemporaryFile() as log:
            result = subprocess.run([str(arg) for arg in args], cwd=work, stdin=subprocess.DEVNULL,
                                    stdout=stdout if stdout is not None else subprocess.DEVNULL,
                                    stderr=log, env=environment, check=False)
            if result.returncode:
                # The diagnostic is inspected locally. Content and host paths do not enter the logs.
                log.seek(0)
                detail = log.read(8192).decode("utf-8", errors="replace").lower()
                if "password" in detail or tool == "ocrmypdf" and result.returncode == 8:
                    code = "PROTECTED"
                raise ConversionError(code, f"{tool}: код завершения {result.returncode}", tool)
    except FileNotFoundError as exc:
        raise ConversionError("FAILED", f"В образе отсутствует {tool}", tool) from exc


def pandoc(source, fmt, package, limit, warnings):
    if fmt == "DOCX":
        with source.open("rb") as stream:
            if stream.read(8) == bytes.fromhex("D0CF11E0A1B11AE1"):
                # Encrypted OOXML is stored in a Compound File, not a ZIP.
                stream.seek(0)
                marker = "EncryptedPackage".encode("utf-16-le")
                tail = b""
                while chunk := stream.read(65536):
                    block = tail + chunk
                    if marker in block:
                        raise ConversionError("PROTECTED", "Документ защищён паролем", "pandoc")
                    tail = block[-len(marker):]
    if fmt in ("DOCX", "EPUB"):
        with zipfile.ZipFile(source) as book:
            validated_entries(book, limit)
    reader = fmt.lower()
    args = ["pandoc", "--sandbox", "-f", reader, "-t", "gfm", "--wrap=none"]
    if fmt != "HTML":
        (package / "images").mkdir()
        args.extend(["--lua-filter", Path(__file__).with_name("conversion_media.lua").resolve()])
    markdown = package / "document.md"
    command([*args, "-o", markdown, source], "pandoc", package, code="CORRUPTED")
    marker = package / "missing-images.log"
    if marker.exists():
        warnings.append(warning("Часть изображений недоступна", "pandoc"))
        marker.unlink()
    for image in (package / "images").glob("*"):
        if not image_is_valid(image):
            image.unlink()
            warnings.append(warning(f"Повреждённое изображение: {image.name}", "pandoc"))
    return markdown


def pdf(source, fmt, package, work, languages, warnings):
    if fmt == "DJVU":
        output = work / "decoded.pdf"
        command(["ddjvu", "-format=pdf", source, output], "ddjvu", work, code="CORRUPTED")
        source = output

    with tempfile.TemporaryFile() as details:
        command(["pdfinfo", source], "pdfinfo", work, stdout=details, code="CORRUPTED")
        details.seek(0)
        info = details.read().decode("utf-8", errors="replace")
    if re.search(r"^Encrypted:\s+yes", info, re.MULTILINE):
        raise ConversionError("PROTECTED", "PDF защищён паролем", "pdfinfo")
    pages = re.search(r"^Pages:\s+(\d+)", info, re.MULTILINE)
    if not pages:
        raise ConversionError("CORRUPTED", "Не удалось определить число страниц", "pdfinfo")
    probe = work / "probe.txt"
    command(["pdftotext", "-enc", "UTF-8", source, probe], "pdftotext", work, code="CORRUPTED")
    page_texts = probe.read_text(encoding="utf-8").split("\f")
    if page_texts and not page_texts[-1].strip():
        page_texts.pop()
    prepared = source
    if not page_texts or any(not page.strip() for page in page_texts):
        prepared = work / "ocr.pdf"
        command(["/opt/ocr/bin/python", Path(__file__).with_name("conversion_ocr.py").resolve(),
                 source, prepared, *languages], "ocrmypdf", work)

    markdown = package / "document.md"
    command(["/opt/docling/bin/python", Path(__file__).with_name("conversion_docling.py").resolve(),
             prepared, markdown, "/opt/docling-models"], "docling", work)
    images = package / "images"
    images.mkdir()
    # Poppler keeps native JPEG and JP2 streams, and writes lossless PNG/TIFF otherwise.
    command(["pdfimages", "-png", "-tiff", "-j", "-jp2", source, images / "figure"], "pdfimages", work)
    retained = []
    for image in sorted(images.iterdir()):
        if image_is_valid(image):
            retained.append(f"![{image.stem}](images/{image.name})")
        else:
            image.unlink()
            warnings.append(warning(f"Не удалось извлечь изображение {image.name}", "pdfimages"))
    content = markdown.read_text(encoding="utf-8")
    figures = iter(retained)
    content = re.sub(r"<!--\s*image\s*-->", lambda _: next(figures, ""), content)
    markdown.write_text("\n\n".join([content, *figures]), encoding="utf-8")
    return markdown, int(pages.group(1))
