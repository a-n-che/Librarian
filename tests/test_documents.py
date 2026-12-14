from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app import documents as docs
from app.documents_render import build_root
from app.errors import AppError


@pytest.fixture
def published(tmp_path, monkeypatch):
    kb, doc_id = str(uuid4()), str(uuid4())
    entry = tmp_path / "entry"
    source = entry / "rules"
    source.mkdir(parents=True)
    (source / "Порядок.md").write_bytes("Оригинал".encode())
    results = tmp_path / "results"
    root = results / kb / "Порядок.md.md"
    images = root / "images"
    images.mkdir(parents=True)
    (images / "a.png").write_bytes(b"image")
    markdown = ("# Порядок\n\nТекст ответа\n\n![Диаграмма](images/a.png)\n\n"
                "![Удалённое](https://example.org/p.png)\n\n<script>ignored()</script>\n\n## Детали")
    build_root(markdown, root)
    archive = root.with_name(root.name + ".zip")
    with ZipFile(archive, "w") as z:
        z.writestr("document.md", markdown)
    doc = dict(id=doc_id, kb_id=kb, source_path="Порядок.md", file_name="Порядок.md", checksum="hash",
               converted_at=None, status="INDEXED", kb_source="rules", source_kind="SUBFOLDER",
               archive_name=archive.name, indexing_settings={})
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(results))
    monkeypatch.setenv("LIBRARIAN_ENTRY_POINT", str(entry))
    actor = SimpleNamespace(can=lambda key, conn: key == kb)
    row = SimpleNamespace(first=lambda: doc)
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(mappings=lambda: row))
    monkeypatch.setattr(docs.db, "tx", lambda: nullcontext(conn))
    monkeypatch.setattr(docs, "principal", lambda _: actor)
    app = FastAPI()
    app.include_router(docs.router)

    @app.exception_handler(AppError)
    def api_error(request: Request, exc: AppError):
        return JSONResponse(exc.payload(), status_code=exc.status)

    return TestClient(app), actor, doc, root, markdown


def test_viewer_and_source(published):
    client, _, doc, _, markdown = published
    url = f"/api/documents/md/{doc['id']}/"
    page = client.get(url, params={"theme": "dark"})
    assert page.status_code == 200
    assert 'data-theme="dark"' in page.text
    assert 'id="chunk-1"' in page.text and 'href="#heading-2"' in page.text
    assert "example.org" not in page.text and "<script" not in page.text
    assert "Изображение недоступно" in page.text and 'src="images/a.png"' in page.text
    for asset in ("", "index.html", "images/a.png", "style.css"):
        response = client.get(url + asset)
        assert response.status_code == 200
        assert response.headers["content-security-policy"].startswith("default-src 'none'")
        assert client.get(url + asset, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
    source = client.get(f"/api/documents/{doc['id']}/source")
    assert source.content == "Оригинал".encode()
    assert "attachment" in source.headers["content-disposition"]
    assert client.get(url + "?download=1").content.startswith(b"PK")
    assert docs.read_markdown(doc) == markdown


def test_authorization_precedes_cache_and_assets(published):
    client, actor, doc, _, _ = published
    url = f"/api/documents/md/{doc['id']}/"
    etag = client.get(url).headers["etag"]
    actor.can = lambda key, conn: False
    for suffix in ("", "images/a.png", "?download=1"):
        assert client.get(url + suffix, headers={"If-None-Match": etag}).status_code == 403
    assert client.get(f"/api/documents/{doc['id']}/source").status_code == 403


def test_absolute_source_path_only_in_admin_representation(published):
    client, actor, doc, _, _ = published
    url = f"/api/documents/md/{doc['id']}/"
    actor.role = "ADMIN"
    admin = client.get(url)
    assert 'name="source-path"' in admin.text
    actor.role = "USER"
    reader = client.get(url, headers={"If-None-Match": admin.headers["etag"]})
    assert reader.status_code == 200 and 'name="source-path"' not in reader.text


def test_download_availability_tracks_independent_files_and_cache(published, tmp_path):
    client, _, doc, root, _ = published
    url = f"/api/documents/md/{doc['id']}/"
    original = tmp_path / "entry" / doc["kb_source"] / doc["source_path"]
    archive = root.with_name(root.name + ".zip")

    def check(source, zipped, previous=None):
        headers = {"If-None-Match": previous} if previous else {}
        page = client.get(url, headers=headers)
        assert page.status_code == 200
        assert f'<meta name="source-available" content="{source}">' in page.text
        assert f'<meta name="archive-available" content="{zipped}">' in page.text
        assert "Текст ответа" in page.text
        etag = page.headers["etag"]
        assert client.get(url, headers={"If-None-Match": etag}).status_code == 304
        return etag

    etag = check("true", "true")
    original.unlink()
    etag = check("false", "true", etag)
    archive.unlink()
    etag = check("false", "false", etag)
    doc["indexing_settings"] = {"pipeline.chunking.target_size": 25}
    original.write_bytes(b"restored")
    check("true", "false", etag)


def test_generation_pinned_assets_survive_conversion(published, tmp_path):
    import hashlib
    import os
    import re
    import shutil
    from app.conversion_store import publish

    client, _, doc, root, _ = published
    stage = tmp_path / "staged"
    shutil.copytree(root, stage / "root")
    archive = root.with_name(root.name + ".zip")
    shutil.copyfile(archive, stage / "document.zip")
    updated = tmp_path / "updated"
    shutil.copytree(stage, updated)
    (updated / "root/images/a.png").write_bytes(b"updated")
    archive.unlink()
    shutil.rmtree(root)

    def install_generation(directory):
        if os.name == "nt":
            # On Windows the test account cannot create Linux publication links.
            # Stage the persisted and current layouts and request the pinned root.
            key = hashlib.sha256(doc["source_path"].encode()).hexdigest()
            generation = root.parent / ".librarian-data" / key / uuid4().hex
            generation.parent.mkdir(parents=True, exist_ok=True)
            directory.rename(generation)
            shutil.copytree(generation / "root", root, dirs_exist_ok=True)
            return f"index.html?rev={generation.name}"
        publish(doc["kb_id"], doc["id"], doc["source_path"], directory, lambda: None)
        return ""

    initial = install_generation(stage)
    base = f"/api/documents/md/{doc['id']}/"
    original = client.get(base + initial)
    url = re.search(r'src="(images/a\.png\?rev=[0-9a-f]{32})"', original.text).group(1)
    install_generation(updated)
    assert client.get(base + url).content == b"image"
    assert client.get(base + "images/a.png").content == b"updated"
    assert client.get(base + "images/a.png?rev=invalid").status_code == 404


def test_invalid_asset_paths_and_storage_failure(published, tmp_path, monkeypatch):
    client, _, doc, root, _ = published
    for asset in ("../outside.png", ".private.png", "images/../index.html", "c:/image.png"):
        with pytest.raises(AppError, match="не найден"):
            docs.result_path(doc, asset=asset)
    assert client.get(f"/api/documents/md/{doc['id']}/archive.zip").status_code == 404
    (root / "style.css").unlink()
    assert client.get(f"/api/documents/md/{doc['id']}/style.css").status_code == 404
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(tmp_path / "missing-volume"))
    assert client.get(f"/api/documents/md/{doc['id']}/").status_code == 503


def test_reindex_updates_preview_anchors(published):
    client, _, doc, root, _ = published
    stored = (root / "index.html").read_bytes()
    url = f"/api/documents/md/{doc['id']}/"
    before = client.get(url)
    doc["indexing_settings"] = {"pipeline.chunking.target_size": 25, "pipeline.chunking.overlap": 3}
    after = client.get(url, headers={"If-None-Match": before.headers["etag"]})
    assert after.status_code == 200
    assert after.text.count('id="chunk-') > before.text.count('id="chunk-')
    assert (root / "index.html").read_bytes() == stored


def test_embedded_passive_html_and_relative_images(tmp_path):
    content = ('<table><tr><td style="color:red">План</td></tr></table>\n\n'
               'Текст <em>выделен</em> <script>hidden_value()</script>\n\n'
               '![Схема](./images/d.png)')
    (tmp_path / "images").mkdir()
    (tmp_path / "images/d.png").write_bytes(b"image")
    build_root(content, tmp_path)
    page = (tmp_path / "index.html").read_text("utf-8")
    assert "<td>План</td>" in page and "<em>выделен</em>" in page
    assert "hidden_value" not in page and "color:red" not in page
    assert 'src="./images/d.png"' in page
