import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from deploy import init_env, install


def prompts(answers):
    items = iter(answers)
    return lambda _: next(items)


def unexpected(*args, **kwargs):
    pytest.fail("Unexpected prompt or Docker command")


def test_defaults_configure_models_without_starting(tmp_path):
    messages = []
    assert install.install(tmp_path, ask=prompts([str(tmp_path), "", "", "2"]),
                           secret=unexpected, say=messages.append, run=unexpected) == 0
    content = (tmp_path / ".env").read_text("utf-8")
    assert 'LIBRARIAN_INITIAL_LLM_MODE="off"' in content and 'LIBRARIAN_BUNDLE_LLM="0"' in content
    assert 'LIBRARIAN_INITIAL_EMBEDDING_MODE="local"' in content and 'LIBRARIAN_BUNDLE_EMBEDDING="1"' in content
    assert "LIBRARIAN_LLM_MODE=" not in content and "LIBRARIAN_EMBEDDING_MODE=" not in content
    token = next(line.split("=", 1)[1] for line in content.splitlines() if line.startswith("LIBRARIAN_SETUP_TOKEN="))
    assert len(token) >= 32 and token not in "\n".join(messages)
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600


def test_standalone_script_from_another_directory(tmp_path):
    # Exercise the actual user entry point with just the standard library.
    project = tmp_path / "project"
    scripts = project / "deploy"
    scripts.mkdir(parents=True)
    for name in ("install.py", "init_env.py"):
        shutil.copy(Path(install.__file__).with_name(name), scripts / name)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ""}
    result = subprocess.run([sys.executable, "-S", str(scripts / "install.py")],
                            cwd=tmp_path, env=env, input=f"{tmp_path}\n\n\n2\n",
                            capture_output=True, text=True, encoding="utf-8", check=True)
    assert (project / ".env").is_file() and not (tmp_path / ".env").exists()
    assert "Настройки и сгенерированные учётные данные сохранены в .env." in result.stdout


@pytest.mark.parametrize("embedding", ["1", "2"])
def test_qwen_and_embedding_bundle_flags_are_independent(tmp_path, embedding):
    answers = [str(tmp_path), "3", embedding]
    if embedding == "2":
        answers += ["https://embeddings.example/v1", "external-encoder"]
    assert install.install(tmp_path, ask=prompts(answers + ["2"]), secret=lambda _: "",
                           say=lambda _: None, run=unexpected) == 0
    content = (tmp_path / ".env").read_text("utf-8")
    assert 'LIBRARIAN_BUNDLE_LLM="1"' in content and 'LIBRARIAN_INITIAL_LLM_MODE="local"' in content
    expected = 1 if embedding == "1" else 0
    assert f'LIBRARIAN_BUNDLE_EMBEDDING="{expected}"' in content


def test_remote_providers_commands_and_configuration(tmp_path, monkeypatch):
    messages, calls = [], []
    secret1 = "A$not_expanded#'" + '"' + "\\"
    secret2 = "B" + "\\" + "'" + "$$"
    monkeypatch.setenv("LIBRARIAN_LLM_MODE", "local")
    monkeypatch.setenv("LIBRARIAN_INITIAL_LLM_MODE", "local")
    monkeypatch.setenv("LIBRARIAN_BUNDLE_LLM", "1")
    monkeypatch.setenv("LIBRARIAN_HTTP_PORT", "9422")
    monkeypatch.setenv("COMPOSE_FILE", "compose.yml:site.yml")

    def run(cmd, *, env, cwd, check):
        assert (tmp_path / ".env").is_file() and cwd == tmp_path and check is True
        assert env["COMPOSE_FILE"] == "compose.yml:site.yml" and env["LIBRARIAN_HTTP_PORT"] == "9422"
        assert "LIBRARIAN_BUNDLE_LLM" not in env and "LIBRARIAN_LLM_MODE" not in env
        assert "LIBRARIAN_INITIAL_LLM_MODE" not in env
        calls.append(cmd)

    # Retry an invalid directory, menu entry, endpoint and model ID.
    answers = [str(tmp_path / "absent"), str(tmp_path), "other", "2", "file:///tmp/no",
               "https://llm.example/v1?private=redacted-query", "",
               "2", "http://emb.example:8080/v1", "", "vendor/bge", ""]
    assert install.install(tmp_path, ask=prompts(answers), secret=prompts([secret1, secret2]),
                           say=messages.append, run=run) == 0
    assert calls == [["docker", "compose", "config", "--quiet"], ["docker", "compose", "build"],
                     ["docker", "compose", "up", "-d", "--wait", "--wait-timeout", "600"],
                     [sys.executable, str(tmp_path / "deploy" / "check_stack.py")]]
    contents = (tmp_path / ".env").read_text("utf-8")
    for name, value in (("LIBRARIAN_INITIAL_LLM_API_KEY", secret1), ("LIBRARIAN_INITIAL_EMBEDDING_API_KEY", secret2),
                        ("LIBRARIAN_INITIAL_LLM_MODEL", ""), ("LIBRARIAN_INITIAL_EMBEDDING_MODEL", "vendor/bge"),
                        ("LIBRARIAN_BUNDLE_LLM", "0"), ("LIBRARIAN_BUNDLE_EMBEDDING", "0")):
        assert f"{name}={init_env.dotenv_value(value)}" in contents.splitlines()
    transcript = "\n".join(messages)
    assert all(value not in transcript for value in (secret1, secret2, "redacted-query"))


def test_cancel_or_interrupt_before_save_leaves_no_configuration(tmp_path):
    assert install.install(tmp_path, ask=prompts([str(tmp_path), "", "", "3"]), secret=unexpected,
                           say=lambda _: None, run=unexpected) == 0
    assert not list(tmp_path.iterdir())

    def interrupted(_):
        raise EOFError
    with pytest.raises(EOFError):
        install.install(tmp_path, ask=prompts([str(tmp_path), "2", "https://llm.example/v1", "m"]),
                        secret=interrupted, say=lambda _: None, run=unexpected)
    assert not list(tmp_path.iterdir())


def test_resume_after_failed_build_keeps_operator_config(tmp_path):
    steps = []
    def fail_build(cmd, **kwargs):
        steps.append(cmd)
        if cmd[-1] == "build":
            raise subprocess.CalledProcessError(7, cmd)
    assert install.install(tmp_path, ask=prompts([str(tmp_path), "", "", "1"]),
                           secret=unexpected, run=fail_build, say=lambda _: None) == 1
    assert len(steps) == 2
    file = tmp_path / ".env"
    operator = file.read_text("utf-8").replace("LIBRARIAN_HTTP_PORT=8000", "LIBRARIAN_HTTP_PORT=14200")
    operator += "# site-local settings\nCOMPOSE_PROJECT_NAME=alternate\n"
    file.write_text(operator, encoding="utf-8")
    saved = file.read_bytes()
    steps.clear()
    assert install.install(tmp_path, ask=prompts([""]), secret=unexpected,
                           run=unexpected, say=lambda _: None) == 0
    assert install.install(tmp_path, ask=prompts(["1"]), secret=unexpected,
                           run=lambda cmd, **kwargs: steps.append(cmd), say=lambda _: None) == 0
    assert file.read_bytes() == saved and len(steps) == 4


def test_atomic_env_rejects_replacement_and_removes_failed_staging(tmp_path, monkeypatch):
    init_env.create_env(tmp_path, tmp_path)
    before = (tmp_path / ".env").read_bytes()
    with pytest.raises(FileExistsError):
        init_env.create_env(tmp_path, tmp_path)
    assert (tmp_path / ".env").read_bytes() == before
    assert not list(tmp_path.glob(".env.install-*"))
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    def cannot_publish(*_):
        raise OSError("simulated publication failure")
    monkeypatch.setattr(os, "rename" if os.name == "nt" else "link", cannot_publish)
    with pytest.raises(OSError):
        init_env.create_env(fresh, tmp_path)
    assert not list(fresh.iterdir())


def test_compose_reads_credentials_literally(tmp_path):
    cli = os.getenv("LIBRARIAN_TEST_COMPOSE") or shutil.which("docker-compose")
    if not cli:
        pytest.skip("Set LIBRARIAN_TEST_COMPOSE to run the real Compose parser")
    (tmp_path / "compose.yml").write_text("services:\n  probe:\n    image: busybox:1.36\n", encoding="utf-8")
    sample = "$HOME # '\\" + '"' + "Ж $$" + "{SHELL:-default}" + "\\"
    init_env.create_env(tmp_path, tmp_path, {"LIBRARIAN_LLM_API_KEY": sample})
    env = os.environ.copy()
    for key in ("LIBRARIAN_LLM_API_KEY", "COMPOSE_FILE", "COMPOSE_ENV_FILES", "COMPOSE_DISABLE_ENV_FILE"):
        env.pop(key, None)
    result = subprocess.run([cli, "config", "--environment"], cwd=tmp_path, env=env,
                            capture_output=True, check=True, text=True, encoding="utf-8")
    actual = next((line.partition("=")[2] for line in result.stdout.splitlines()
                   if line.startswith("LIBRARIAN_LLM_API_KEY=")), None)
    assert actual == sample


@pytest.mark.parametrize("bad", ["a\nb", "a\rb", "a\x00b"])
def test_dotenv_rejects_multiline_or_nul_input(bad):
    with pytest.raises(ValueError):
        init_env.dotenv_value(bad)


def test_explicit_model_migration_preserves_other_lines_and_secret_bytes(tmp_path):
    path = tmp_path / ".env"
    extra = b"# SITE\r\nLIBRARIAN_BUNDLE_LLM=0\r\nLIBRARIAN_HTTP_PORT=8019\r\n"
    old = extra + b'LIBRARIAN_LLM_MODE="api"\r\nLIBRARIAN_LLM_API_KEY="$$a#b"'
    path.write_bytes(old)
    assert init_env.migrate_model_settings(path) == 2
    assert path.read_bytes() == extra + b'LIBRARIAN_INITIAL_LLM_MODE="api"\r\nLIBRARIAN_INITIAL_LLM_API_KEY="$$a#b"'
    backup = tmp_path / ".env.before-model-settings"
    assert backup.read_bytes() == old
    if os.name == "posix":
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert init_env.migrate_model_settings(path) == 0
    assert backup.read_bytes() == old


def test_migration_rejects_conflict_without_modification(tmp_path):
    path = tmp_path / ".env"
    prior = b'LIBRARIAN_LLM_MODE=api\nLIBRARIAN_INITIAL_LLM_MODE=off\n'
    path.write_bytes(prior)
    with pytest.raises(ValueError):
        init_env.migrate_model_settings(path)
    assert path.read_bytes() == prior
    assert not (tmp_path / ".env.before-model-settings").exists()


@pytest.mark.parametrize("gpu", [False, True])
def test_compose_model_store_and_migrated_initial_settings(tmp_path, gpu):
    import json

    cli = os.getenv("LIBRARIAN_TEST_COMPOSE") or shutil.which("docker-compose")
    if not cli:
        pytest.skip("Set LIBRARIAN_TEST_COMPOSE to run the real Compose parser")
    root = Path(install.__file__).resolve().parents[1]
    files = ["compose.yml", "compose.gpu.yml"] if gpu else ["compose.yml"]
    args = []
    for name in files:
        shutil.copyfile(root / name, tmp_path / name)
        args += ["-f", name]
    init_env.create_env(tmp_path, tmp_path, {"LIBRARIAN_LLM_MODE": "off", "LIBRARIAN_EMBEDDING_MODE": "api",
                                             "LIBRARIAN_EMBEDDING_URL": "https://test.invalid/v1"})
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LIBRARIAN_", "COMPOSE_"))}

    def services():
        data = subprocess.check_output([cli, *args, "config", "--format", "json"], cwd=tmp_path, env=env)
        return json.loads(data)["services"]

    previous = services()
    assert previous["librarian-app"]["environment"]["LIBRARIAN_LLM_MODE"] == "off"
    assert init_env.migrate_model_settings(tmp_path / ".env") == 3
    active = services()
    for service, writable in [("librarian-app", True), ("librarian-index", False)]:
        values = active[service]["environment"]
        assert values["LIBRARIAN_LLM_MODE"] == values["LIBRARIAN_EMBEDDING_MODE"] == ""
        assert values["LIBRARIAN_MODEL_CACHE"] == "/var/lib/librarian/models"
        mounting = [v for v in active[service]["volumes"] if v["target"] == values["LIBRARIAN_MODEL_CACHE"]]
        assert len(mounting) == 1 and mounting[0]["source"] == "model-data"
        assert mounting[0].get("read_only", False) is (not writable)
        assert not any(v["target"].startswith("/opt/models") for v in active[service]["volumes"])
    assert active["librarian-app"]["environment"]["LIBRARIAN_INITIAL_EMBEDDING_URL"] == "https://test.invalid/v1"
    assert active["librarian-app"]["environment"]["LIBRARIAN_INITIAL_LLM_MODE"] == "off"
    assert not any(k.startswith("LIBRARIAN_INITIAL_") for k in active["librarian-index"]["environment"])
    assert "LIBRARIAN_HF_TOKEN" in active["librarian-app"]["environment"]
    assert all("LIBRARIAN_HF_TOKEN" not in service.get("environment", {})
               for name, service in active.items() if name != "librarian-app")
