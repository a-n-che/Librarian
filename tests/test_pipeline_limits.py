"""Regression coverage for operational limits from a job's persisted settings snapshot."""

import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import conversion, jobs_worker


def job(parallel):
    return {"payload": {"settings_snapshot": {"pipeline.concurrency": parallel}}}


def test_worker_respects_large_values_and_auto_uses_actual_cpu(monkeypatch):
    values = {"/sys/fs/cgroup/cpu.max": "350000 100000", "/sys/fs/cgroup/pids.max": "512"}
    monkeypatch.setattr(jobs_worker, "_cgroup_value", lambda *names: values.get(names[0], ""))
    monkeypatch.setattr(jobs_worker.os, "sched_getaffinity", lambda _: set(range(32)), raising=False)
    assert jobs_worker._convert_slots(job(0)) == 4
    assert jobs_worker._convert_slots(job(29)) == 29
    values["/sys/fs/cgroup/pids.max"] = "21"
    assert jobs_worker._convert_slots(job(29)) == 10
    with pytest.raises(ValueError):
        jobs_worker._convert_slots(job(-1))


def test_pool_grows_with_received_jobs_and_available_processes(monkeypatch):
    monkeypatch.setenv("LIBRARIAN_WORKER_ROLE", "convert")
    values = {"/sys/fs/cgroup/pids.max": "512", "/sys/fs/cgroup/pids.current": "300"}
    monkeypatch.setattr(jobs_worker, "_cgroup_value", lambda *names: values.get(names[0], ""))
    scaler = SimpleNamespace(qty=0, processes=1, max_concurrency=2, update=Mock())
    sender = SimpleNamespace(controller=SimpleNamespace(autoscaler=scaler))
    request = SimpleNamespace(name="librarian.execute", args=(job(10**12), "convert"))
    jobs_worker._size_convert_pool(sender, request)
    scaler.update.assert_not_called()
    scaler.qty, scaler.processes, scaler.max_concurrency = 25, 25, 26
    jobs_worker._size_convert_pool(sender, request)
    scaler.update.assert_called_once_with(max=27)
    values["/sys/fs/cgroup/pids.current"] = "511"
    jobs_worker._size_convert_pool(sender, request)
    scaler.update.assert_called_with(max=25)


def test_large_timeouts_use_native_wait_windows_and_zero_waits_without_timeout():
    window = (2**32 - 2) // 1000
    proc = Mock()
    proc.wait.side_effect = [subprocess.TimeoutExpired("converter", window), 0, 0, 0]
    assert conversion._wait_for_conversion(proc, window + 10) == 0
    assert conversion._wait_for_conversion(proc, 10**150) == 0
    assert conversion._wait_for_conversion(proc, 0) == 0
    assert [call.args for call in proc.wait.call_args_list] == [(window,), (10,), (window,), ()]


def test_index_receives_original_conversion_budget(monkeypatch):
    from app import indexing

    index = Mock(return_value={"indexed": 1})
    monkeypatch.setattr(indexing, "index_kb", index)
    snapshot = {"pipeline.max_unpacked_mb": 20000}
    result = jobs_worker._run({"kb_id": "test", "type": "INDEX_KB", "payload": {"settings_snapshot": snapshot}},
                              "index", None)
    assert result == {"indexed": 1}
    assert index.call_args.kwargs["pipeline_snapshot"] is snapshot
