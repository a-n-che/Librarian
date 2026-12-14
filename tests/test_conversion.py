"""S-8 pipeline tests. Native adapter cases use the same binaries as the image."""

import hashlib
import io
import os
import shutil
import stat
import subprocess
import zipfile
from uuid import uuid4

import pytest

from app.conversion import ConversionError, _prepare, convert_file, delete_results
from app.conversion_package import unpack_ready


@pytest.fixture
def setup(tmp_path, monkeypatch):
    entry = tmp_path / "entry"
    source = entry / "papers"
    source.mkdir(parents=True)
    results = tmp_path / "results"
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(entry))
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(results))
    return source, results, str(uuid4()), str(uuid4())


def prepared(tmp_path, rel, settings=None, **kw):
    work = tmp_path / ("work-" + uuid4().hex)
    work.mkdir()
    result = _prepare({"kb_source": "papers", "source_path": rel, "settings_snapshot": settings or {}, **kw}, work)
    return result, work / "staged"


def png_bytes():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (3, 2), "white").save(buffer, "PNG")
    return buffer.getvalue()


def test_markdown_and_sibling_reference_image(setup, tmp_path):
    source, *_ = setup
    (source / "media").mkdir()
    png = png_bytes()
    (source / "media" / "pic.png").write_bytes(png)
    body = "# Глава\n\n![Схема][id]\n\n[id]: media/pic.png\n"
    (source / "book.md").write_text(body, encoding="utf-8")
    meta, staged = prepared(tmp_path, "book.md")
    assert meta["checksum"] == hashlib.sha256(body.replace("\n", os.linesep).encode()).hexdigest()
    assert meta["warnings"] == []
    with zipfile.ZipFile(staged / "document.zip") as package:
        assert package.read("media/pic.png") == png
        assert package.getinfo("media/pic.png").compress_type == zipfile.ZIP_STORED
    assert (staged / "root/media/pic.png").read_bytes() == png
    assert 'id="chunk-1"' in (staged / "root/index.html").read_text(encoding="utf-8")


def test_broken_image_keeps_text(setup, tmp_path):
    source, *_ = setup
    (source / "bad.png").write_bytes(b"broken")
    (source / "doc.md").write_text("OK\n\n![missing](bad.png)\n", encoding="utf-8")
    meta, staged = prepared(tmp_path, "doc.md")
    assert meta["warnings"][0]["code"] == "FAILED"
    assert not (staged / "root/bad.png").exists()
    assert "OK" in (staged / "root/index.html").read_text(encoding="utf-8")


def test_growing_sibling_image_is_limited_while_copying(tmp_path, monkeypatch):
    from app import knowledge_files
    from app.conversion_package import copy_sibling_images

    # Model a shared input that grows right after the initial size check.
    source = tmp_path / "small.png"
    source.touch()
    with source.open("rb") as original:
        class GrowingImage(io.BytesIO):
            def fileno(self):
                return original.fileno()

        monkeypatch.setattr(knowledge_files, "open_source_file", lambda *_: GrowingImage(b"x" * 100))
        package = tmp_path / "package"
        package.mkdir()
        with pytest.raises(ConversionError, match="распакованного объёма"):
            copy_sibling_images("![pic](small.png)", tmp_path, tmp_path, package, 80, [])
        assert not (package / "small.png").exists()


def test_ready_package_does_not_reconvert(setup, tmp_path):
    source, *_ = setup
    with zipfile.ZipFile(source / "ready.md.zip", "w") as pkg:
        pkg.writestr("читатель.md", "# Текст\n\n![pic](images/a.png)")
        pkg.writestr("images/a.png", png_bytes())
    meta, staged = prepared(tmp_path, "ready.md.zip")
    assert meta["format"] == "MD.ZIP"
    assert (staged / "document.zip").read_bytes() == (source / "ready.md.zip").read_bytes()
    with zipfile.ZipFile(staged / "document.zip") as result:
        assert set(result.namelist()) == {"читатель.md", "images/a.png"}
    assert meta["archive_size"] == (staged / "document.zip").stat().st_size


def test_archive_budget_is_checked_before_read(setup, tmp_path, monkeypatch):
    source, *_ = setup
    with zipfile.ZipFile(source / "large.zip", "w", compression=zipfile.ZIP_DEFLATED) as pkg:
        pkg.writestr("a.md", "0" * 1024)
    def unexpected(*args, **kwargs):
        pytest.fail("attempted to decompress over-limit package")
    monkeypatch.setattr(zipfile.ZipFile, "open", unexpected)
    with pytest.raises(ConversionError, match="лимит") as err:
        unpack_ready(source / "large.zip", tmp_path, 16, [])
    assert err.value.code == "TIMEOUT"


def test_job_snapshot_enforces_or_disables_each_size_budget(setup, tmp_path):
    from PIL import Image

    source, *_ = setup
    image = io.BytesIO()
    Image.new("RGB", (1024, 512), "white").save(image, "BMP")
    with zipfile.ZipFile(source / "book.md.zip", "w") as package:
        package.writestr("book.md", "![Figure](images/a.bmp)")
        package.writestr("images/a.bmp", image.getvalue())
    for file_mb, unpacked_mb, error in [(1, 0, "исходного файла"), (0, 1, "распакованного объёма")]:
        with pytest.raises(ConversionError, match=error):
            prepared(tmp_path, "book.md.zip", {"pipeline.max_file_size_mb": file_mb,
                                                "pipeline.max_unpacked_mb": unpacked_mb})
    for file_mb, unpacked_mb in [(0, 0), (20000, 30000)]:
        meta, _ = prepared(tmp_path, "book.md.zip", {"pipeline.max_file_size_mb": file_mb,
                                                    "pipeline.max_unpacked_mb": unpacked_mb})
        assert meta["status"] == "CONVERTED"


@pytest.mark.parametrize("member", ["../img.png", "a\\b.png", "/etc/file.png", "a/．．/bad.png", "style.js"])
def test_bad_member_rejected_before_publication(setup, tmp_path, member):
    source, *_ = setup
    with zipfile.ZipFile(source / "bad.md.zip", "w") as pkg:
        pkg.writestr("a.md", "OK")
        info = zipfile.ZipInfo(member)
        info.filename = member  # Windows ZipInfo otherwise rewrites backslashes in the fixture.
        pkg.writestr(info, b"untrusted")
    with pytest.raises(ConversionError) as exc:
        prepared(tmp_path, "bad.md.zip")
    assert exc.value.code == "CORRUPTED"


def test_links_and_corrupt_packages(setup, tmp_path):
    source, *_ = setup
    info = zipfile.ZipInfo("images/link.png")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(source / "bad.md.zip", "w") as pkg:
        pkg.writestr("a.md", "OK")
        pkg.writestr(info, "other-file")
    with pytest.raises(ConversionError):
        prepared(tmp_path, "bad.md.zip")


def test_changed_and_unsupported_input(setup, tmp_path):
    source, *_ = setup
    (source / "x.md").write_text("new")
    with pytest.raises(ConversionError, match="изменился"):
        prepared(tmp_path, "x.md", checksum="a" * 64)
    with pytest.raises(ConversionError) as err:
        prepared(tmp_path, "x.xls")
    assert err.value.code == "UNSUPPORTED"


def test_file_deadline_terminates_child_without_publication(setup, tmp_path, monkeypatch):
    source, results, kb, doc = setup
    (source / "book.md").write_text("# Test", encoding="utf-8")
    slow_start = tmp_path / "slow-start"
    slow_start.mkdir()
    (slow_start / "sitecustomize.py").write_text("import time\ntime.sleep(20)\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(slow_start) + os.pathsep + os.getenv("PYTHONPATH", ""))
    with pytest.raises(ConversionError) as err:
        convert_file(kb_id=kb, document_id=doc, kb_source="papers", source_path="book.md",
                     settings_snapshot={"pipeline.time_per_file_s": 1})
    assert err.value.code == "TIMEOUT"
    assert not (results / kb).exists()


def require_links(tmp_path):
    try:
        (tmp_path / "test-link").symlink_to(tmp_path / "target")
    except OSError as err:
        if os.name != "nt":
            raise
        pytest.skip(f"volume does not support symbolic link creation: {err}")


def test_worker_process_atomic_replace_and_cleanup(setup, tmp_path):
    require_links(tmp_path)
    source, results, kb, doc = setup
    (source / "book.md").write_text("# First", encoding="utf-8")
    args = dict(kb_id=kb, document_id=doc, kb_source="papers", source_path="book.md", settings_snapshot={})
    first = convert_file(**args)
    archive = results / kb / first["archive_name"]
    old_root = (results / kb / "book.md.md").resolve()
    (source / "book.md").write_text("# Second", encoding="utf-8")
    second = convert_file(**args)
    assert first["checksum"] != second["checksum"]
    assert "First" in (old_root / "index.html").read_text(encoding="utf-8")
    assert "Second" in (results / kb / "book.md.md/index.html").read_text(encoding="utf-8")
    with zipfile.ZipFile(archive) as z:
        assert z.read("document.md") == b"# Second"
    delete_results(kb, [{"id": str(uuid4()), "source_path": "book.md", "checksum": first["checksum"]}])
    assert archive.is_file()
    delete_results(kb, [{"id": doc, "source_path": "book.md", "checksum": second["checksum"]}])
    assert not archive.exists()
    with pytest.raises(ConversionError, match="удалены"):
        convert_file(**args)
    delete_results(kb)
    delete_results(kb)
    assert not (results / kb).exists()


@pytest.mark.parametrize(("ext", "body"), [
    ("rtf", r"{\rtf1\ansi A sample paragraph.}"),
    ("html", "<html><body><h1>A sample paragraph.</h1></body></html>"),
    ("fb2", '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0"><body><section><p>A sample paragraph.</p></section></body></FictionBook>'),
])
@pytest.mark.skipif(shutil.which("pandoc") is None, reason="Pandoc is supplied in the convert image")
def test_real_pandoc_routes(setup, tmp_path, ext, body):
    source, *_ = setup
    (source / ("book." + ext)).write_text(body, encoding="utf-8")
    meta, stage = prepared(tmp_path, "book." + ext)
    assert meta["format"] == ext.upper()
    with zipfile.ZipFile(stage / "document.zip") as bundle:
        assert b"A sample paragraph" in bundle.read("document.md")


@pytest.mark.parametrize("ext", ["docx", "epub", "fb2", "rtf"])
@pytest.mark.skipif(shutil.which("pandoc") is None, reason="Pandoc is supplied in the convert image")
def test_real_office_images_are_preserved(setup, tmp_path, ext):
    source, *_ = setup
    original = png_bytes()
    (source / "diagram.png").write_bytes(original)
    (source / "a.md").write_text("# Report\n\n![Diagram](diagram.png)\n", encoding="utf-8")
    subprocess.run(["pandoc", "a.md", "--metadata", "title=Report", "-o", "book." + ext], cwd=source, check=True)
    meta, staged = prepared(tmp_path, "book." + ext)
    assert meta["warnings"] == []
    with zipfile.ZipFile(staged / "document.zip") as result:
        image = next(name for name in result.namelist() if name.endswith(".png"))
        assert result.read(image) == original
        assert image.encode() in result.read("document.md")
