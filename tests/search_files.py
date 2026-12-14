"""Create real source and published document fixtures on native test volumes."""
from zipfile import ZipFile

from app.documents_render import build_root


def volumes(tmp_path, monkeypatch):
    entry, results = tmp_path / "entry", tmp_path / "results"
    entry.mkdir()
    results.mkdir()
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(entry))
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(results))
    return entry, results


def publish(roots, kb_id, source_folder, filename, markdown):
    entry, results = roots
    source = entry / source_folder / filename
    source.parent.mkdir(exist_ok=True, parents=True)
    source.write_text(markdown, encoding="utf-8")
    root = results / str(kb_id) / (filename + ".md")
    root.mkdir(exist_ok=True, parents=True)
    build_root(markdown, root)
    archive = root.with_name(root.name + ".zip")
    with ZipFile(archive, "w") as opened:
        opened.writestr("document.md", markdown)
    return archive.name
