import logging
from types import SimpleNamespace

import pytest

from app import __version__, monitor


def test_application_probe_reports_running_build():
    result = monitor._check("app", {})
    assert result["state"] == "ok" and result["version"] == __version__


@pytest.mark.parametrize(("setting", "remaining", "threshold", "expected"), [
    (None, 101, 90, False), (None, 100, 90, True),
    ("75", 250, 75, True), ("75", 251, 75, False),
    ("0", 100, 90, True), ("invalid", 100, 90, True),
])
def test_usage_threshold_includes_exact_boundary(tmp_path, monkeypatch, setting, remaining, threshold, expected):
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(tmp_path))
    monkeypatch.delenv("LIBRARIAN_RESULTS_WARN_PERCENT", raising=False)
    if setting is not None:
        monkeypatch.setenv("LIBRARIAN_RESULTS_WARN_PERCENT", setting)
    monkeypatch.setattr(monitor.shutil, "disk_usage", lambda _: SimpleNamespace(total=1000, free=remaining))
    snap = monitor._disk_snapshot({})
    assert snap["warning"] is expected
    assert snap["warning_percent"] == threshold
    assert (snap["volume_free_bytes"], snap["volume_total_bytes"]) == (remaining, 1000)
    assert snap["checked_at"] and not snap["stale"]


def test_results_bytes_excludes_viewer_assets_and_unpublished_staging(tmp_path):
    generation = tmp_path / "kb" / ".librarian-data" / "digest" / "generation"
    (generation / "root").mkdir(parents=True)
    (generation / "document.zip").write_bytes(b"abc")
    (generation / "root" / "attachment.md.zip").write_bytes(b"not counted")
    staging = tmp_path / ".librarian-staging"
    staging.mkdir()
    (staging / "pending.md.zip").write_bytes(b"not published")
    (tmp_path / "kb" / "legacy.md.zip").write_bytes(b"defg")
    assert monitor._archive_bytes(tmp_path) == 7


def test_failed_volume_read_or_scan_preserves_last_complete_sample(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("LIBRARIAN_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LIBRARIAN_RESULTS_WARN_PERCENT", "90")
    usage = SimpleNamespace(total=1000, free=20)
    monkeypatch.setattr(monitor.shutil, "disk_usage", lambda _: usage)
    caplog.set_level(logging.INFO, logger=monitor.__name__)
    snap = monitor._disk_snapshot({})
    assert snap["warning"]
    unchanged = monitor._disk_snapshot(snap)
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    with monkeypatch.context() as m:
        def unavailable(_):
            raise PermissionError()
        m.setattr(monitor, "_archive_bytes", unavailable)
        assert monitor._disk_snapshot(unchanged) == {**unchanged, "stale": True}
        m.setattr(monitor.shutil, "disk_usage", unavailable)
        assert monitor._disk_snapshot(unchanged) == {**unchanged, "stale": True}
    usage.free = 510
    recovered = monitor._disk_snapshot(unchanged)
    assert recovered["warning"] is False and recovered["stale"] is False
    assert "recovered to 49%" in caplog.text

