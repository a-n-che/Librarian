"""Validate document packages and copy only supported, intact image files."""

from __future__ import annotations

import os
import shutil
import stat
import unicodedata
import zipfile
from contextlib import nullcontext
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit


class ConversionError(Exception):
    def __init__(self, code: str, message: str, tool: str = "package"):
        super().__init__(message)
        self.code = code
        self.tool = tool


IMAGE_FORMATS = {
    ".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".gif": "GIF",
    ".webp": "WEBP", ".bmp": "BMP", ".tif": "TIFF", ".tiff": "TIFF",
    ".jp2": "JPEG2000", ".jpx": "JPEG2000",
}


def relative_path(raw: str) -> Path:
    """Reject alternate separators, aliases, Unicode traversal and drive paths."""
    parts = raw.split("/")
    for part in parts:
        normal = unicodedata.normalize("NFKC", part)
        if (not normal or normal in (".", "..") or normal.startswith(".librarian-")
                or any(char in normal for char in '/\\:')
                or any(unicodedata.category(char) == "Cc" for char in normal)
                or PureWindowsPath(normal).drive):
            raise ConversionError("CORRUPTED", "Недопустимый относительный путь")
    return Path(*parts)


def warning(message: str, tool: str = "images") -> dict:
    return {"stage": "convert", "code": "FAILED", "tool": tool, "message": message}


def image_is_valid(path: Path) -> bool:
    from PIL import Image, UnidentifiedImageError

    expected = IMAGE_FORMATS.get(path.suffix.lower())
    if not expected:
        return False
    try:
        with Image.open(path) as picture:
            if picture.format != expected:
                return False
            picture.verify()
            return True
    except (OSError, SyntaxError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return False


def validated_entries(archive: zipfile.ZipFile, limit: int) -> list[tuple[zipfile.ZipInfo, Path]]:
    total = 0
    seen = set()
    result = []
    for info in archive.infolist():
        # orig_filename retains any text after an embedded NUL, unlike filename.
        rel = relative_path(info.orig_filename.removesuffix("/"))
        normal = unicodedata.normalize("NFKC", rel.as_posix()).casefold()
        kind = stat.S_IFMT(info.external_attr >> 16)
        if normal in seen or kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise ConversionError("CORRUPTED", "Повторяющееся имя или особый файл в архиве")
        seen.add(normal)
        if info.flag_bits & 1:
            raise ConversionError("PROTECTED", "Архив защищён паролем")
        total += info.file_size
        if limit and total > limit:
            raise ConversionError("TIMEOUT", "Превышен лимит распакованного объёма")
        if not info.is_dir():
            result.append((info, rel))
    return result


def unpack_ready(source: Path, package: Path, limit: int, warnings: list) -> Path:
    with zipfile.ZipFile(source) as archive:
        entries = validated_entries(archive, limit)
        markdowns = [rel for _, rel in entries if rel.suffix.lower() == ".md"]
        if len(markdowns) != 1 or len(markdowns[0].parts) != 1:
            raise ConversionError("CORRUPTED", "Пакет должен содержать один Markdown-файл в корне")
        for info, rel in entries:
            if rel != markdowns[0] and rel.suffix.lower() not in IMAGE_FORMATS:
                raise ConversionError("CORRUPTED", "Недопустимый файл в пакете Markdown")
            target = package / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as reader, target.open("xb") as writer:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
            if rel != markdowns[0] and not image_is_valid(target):
                target.unlink()
                warnings.append(warning(f"Повреждённое изображение: {rel.as_posix()}"))
    markdown = package / markdowns[0]
    for url in image_urls(markdown.read_text(encoding="utf-8-sig")):
        destination = urlsplit(url)
        if destination.scheme or destination.netloc:
            raise ConversionError("CORRUPTED", "Внешняя ссылка на изображение в пакете")
        rel = relative_path(unquote(destination.path).removeprefix("./"))
        if not (package / rel).is_file():
            warnings.append(warning("Отсутствует изображение в пакете"))
    return markdown


def image_urls(markdown):
    from markdown_it import MarkdownIt

    urls = {child.attrGet("src") for token in MarkdownIt().parse(markdown)
            for child in token.children or [] if child.type == "image"}
    return sorted(url for url in urls if url)


def copy_sibling_images(markdown: str, root: Path, relative_parent: Path, package: Path, limit: int, warnings: list):
    """Resolve Markdown image nodes (including references) without fetching network URLs."""
    from .knowledge_files import open_source_file

    size = len(markdown.encode("utf-8"))
    for url in image_urls(markdown):
        parsed = urlsplit(url)
        created = None
        try:
            if parsed.scheme or parsed.netloc:
                raise ValueError("external")
            raw = unquote(parsed.path)
            while raw.startswith("./"):
                raw = raw[2:]
            try:
                rel = relative_path(raw)
            except ConversionError as err:
                raise ValueError("invalid image path") from err
            if rel.suffix.lower() not in IMAGE_FORMATS:
                raise ValueError("unsupported image")
            if (package / rel).exists():
                continue
            with open_source_file(root, (relative_parent / rel).as_posix()) as source:
                if limit and size + os.fstat(source.fileno()).st_size > limit:
                    raise ConversionError("TIMEOUT", "Превышен лимит распакованного объёма")
                target = package / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    created = target
                    while data := source.read(1024 * 1024):
                        size += len(data)
                        if limit and size > limit:
                            raise ConversionError("TIMEOUT", "Превышен лимит распакованного объёма")
                        output.write(data)
                if not image_is_valid(target):
                    raise ValueError("invalid image")
                created = None
        except (ValueError, OSError):
            warnings.append(warning("Изображение недоступно или повреждено"))
        finally:
            if created is not None:
                created.unlink(missing_ok=True)


def pack(package: Path, archive: Path, root: Path, markdown: Path, limit: int, *, validated_archive=None):
    if validated_archive is not None:
        # A valid supplied package stays byte-for-byte identical (FR-19).
        shutil.copyfile(validated_archive, archive)
        output = nullcontext()
    else:
        output = zipfile.ZipFile(archive, "w", allowZip64=True)
    size = 0
    with output as dest:
        for file in sorted(package.rglob("*")):
            if not file.is_file():
                continue
            rel = file.relative_to(package)
            size += file.stat().st_size
            if limit and size > limit:
                raise ConversionError("TIMEOUT", "Превышен лимит распакованного объёма")
            is_md = file == markdown
            if dest is not None:
                dest.write(file, rel.as_posix(), zipfile.ZIP_DEFLATED if is_md else zipfile.ZIP_STORED)
            if not is_md:
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, target)
