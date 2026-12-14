import hashlib
import os

import pytest

from app import knowledge_files as files
from app.config import defaults
from app.errors import AppError
from app.knowledge import _index_options


def test_kb_text_and_index_options_match_published_contract():
    from jsonschema import Draft202012Validator
    from pydantic import ValidationError
    from app.contracts import openapi
    from app.knowledge import CreateKb, PatchKb

    models = openapi()["components"]["schemas"]
    extra = {"source_kind": "SUBFOLDER", "source_path": " books ", "is_public": False}
    for model, label, required in ((CreateKb, "KbCreateRequest", extra), (PatchKb, "KbPatchRequest", {})):
        validate = Draft202012Validator(models[label])
        body = dict(required, name="к" * 300, description="я" * 3000)
        assert validate.is_valid(body)
        result = model.model_validate(body)
        if model is CreateKb:
            assert result.source_path == " books "
        for field in ("name", "description"):
            for bad in ("", "   ", "на\x00звание"):
                changed = {**body, field: bad}
                assert not validate.is_valid(changed)
                with pytest.raises(ValidationError):
                    model.model_validate(changed)
        for size, overlap in ((1, 0), (12000, 11999)):
            options = {"pipeline.chunking.target_size": size, "pipeline.chunking.overlap": overlap}
            assert validate.is_valid({**body, "indexing_settings": options})
            assert _index_options(defaults(), options)["pipeline.chunking.overlap"] == overlap


def test_scan_is_recursive_stable_and_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(tmp_path))
    root = tmp_path / "Правила"
    (root / "Выпуски").mkdir(parents=True)
    md = root / "Выпуски" / "Текст.md"
    md.write_bytes(b"first")
    (root / "book.MD.ZIP").write_bytes(b"archive")
    job = {"payload": {"kb_source": root.name}}
    inventory = files.scan_source(job)
    assert files.scan_source(job) == inventory
    entries = {f["source_path"]: f for f in inventory["files"]}
    assert entries["book.MD.ZIP"]["format"] == "MD.ZIP"
    assert entries["Выпуски/Текст.md"]["checksum"] == hashlib.sha256(b"first").hexdigest()
    assert entries["Выпуски/Текст.md"]["size_bytes"] == 5
    md.write_bytes(b"other")
    assert files.scan_source(job) != inventory
    assert md.read_bytes() == b"other"


def test_unavailable_source_and_partial_walk_are_not_an_empty_inventory(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(tmp_path))
    root = tmp_path / "books"
    root.mkdir()
    job = {"payload": {"kb_source": root.name}}
    assert files.scan_source(job) == {"files": []}
    def broken_walk(*args, onerror, **kwargs):
        onerror(PermissionError("nested directory became unavailable"))
        yield
    monkeypatch.setattr(files.os, "walk", broken_walk)
    with pytest.raises(PermissionError):
        files.scan_source(job)
    root.rmdir()
    with pytest.raises(OSError):
        files.scan_source(job)


def test_free_folder_contains_an_entry_with_an_unportable_filename(tmp_path, monkeypatch):
    from app import knowledge

    folder = tmp_path / "books"
    folder.mkdir()
    (folder / "bad.md").write_bytes(b"x")
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(tmp_path))
    monkeypatch.setattr(knowledge, "_occupied", lambda conn: set())
    check = files._parts
    def reject_bad_file(path):
        if path == "bad.md":
            raise ValueError("unsupported filename")
        return check(path)
    monkeypatch.setattr(files, "_parts", reject_bad_file)
    assert knowledge.free_folders(None) == [{"name": "books", "file_count": 1}]
    report = files.scan_source({"payload": {"kb_source": "books"}})
    assert report["files"] == [] and report["read_errors"][0]["source_path"] == "bad.md"


@pytest.mark.parametrize("path", ["..", "a/b", "/a", "a\\b", "．．", "a／b", "a:b", "b\x00"])
def test_subfolder_requires_one_safe_component(tmp_path, monkeypatch, path):
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(tmp_path))
    with pytest.raises(ValueError):
        files.resolve_source_root("SUBFOLDER", path)


def test_full_paths_must_be_under_an_explicit_source_mount(tmp_path, monkeypatch):
    outside, entry = tmp_path / "other", tmp_path / "entry"
    outside.mkdir()
    entry.mkdir()
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(entry))
    monkeypatch.delenv("LIBRARIAN_EXTRA_SOURCE_ROOTS", raising=False)
    with pytest.raises(ValueError):
        files.resolve_source_root("FULL_PATH", str(outside))
    monkeypatch.setenv("LIBRARIAN_EXTRA_SOURCE_ROOTS", str(outside))
    assert files.resolve_source_root("FULL_PATH", str(outside)) == outside
    with pytest.raises(ValueError):
        files.resolve_source_root("FULL_PATH", "other")


def test_symlink_escapes_never_become_sources_or_document_reads(tmp_path, monkeypatch):
    entry, outside = tmp_path / "entry", tmp_path / "outside"
    entry.mkdir()
    outside.mkdir()
    secret = outside / "unrelated.md"
    secret.write_text("unrelated")
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(entry))
    link = entry / "alias"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt":
            raise
        # Windows directory junctions do not require SeCreateSymbolicLinkPrivilege.
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))
    with pytest.raises(ValueError):
        files.resolve_source_root("SUBFOLDER", link.name)
    with pytest.raises((ValueError, OSError)):
        with files.open_source_file(entry, "alias/unrelated.md"):
            pytest.fail("foreign source was opened")


def test_no_graph_channel_and_chunking_bounds():
    cfg = defaults()
    options = _index_options(cfg, {})
    assert options["pipeline.chunking.target_size"] == 1000
    for patch in ({"channels.graph.enabled": True}, {"pipeline.chunking.strategy": "foo"},
                  {"pipeline.chunking.overlap": 1000}, {"channels.fulltext.enabled": "yes"},
                  {"channels.vector.enabled": False, "channels.summary.enabled": True}):
        with pytest.raises(AppError) as error:
            _index_options(cfg, patch)
        assert error.value.status == 422
