"""Exercise the release writer and its standalone patch without a Docker daemon."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = "app/__init__.py"
OLD_VERSION = b'__version__ = "1.2.0"\n'
NEW_VERSION = b'__version__ = "1.2.1"\n'
DEFAULT_BIND = b"${LIBRARIAN_HTTP_BIND:-0.0.0.0}"
CUSTOM_BIND = b"192.168.105.205"
COMPOSE = (
    b"name: librarian\nservices:\n  librarian-app:\n    image: librarian\n"
    b'    ports: ["${LIBRARIAN_HTTP_BIND:-0.0.0.0}:${LIBRARIAN_HTTP_PORT:-8000}:8000"]\n'
)
OLD_FILES = {
    VERSION_FILE: OLD_VERSION,
    "app/search.py": b"OLD = True\n",
    "app/removed.py": b"old implementation\n",
    "compose.yml": COMPOSE,
}
NEW_FILES = {
    VERSION_FILE: NEW_VERSION,
    "app/search.py": b"UPDATED = True\n",
    "app/added.py": b"new implementation\n",
    "compose.yml": COMPOSE + b"# new compose setting\n",
}
LOCAL = {
    ".env": b"LIBRARIAN_SECRET_KEY=installation-secret\nCOMPOSE_PROJECT_NAME=mine\n",
    "compose.override.yml": b"# local deployment settings\n",
    "documents/original.txt": b"original document\n",
    "mounted-models/weights.safetensors": b"already downloaded weights",
}


def write_files(root, files):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content)


def file_snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def invoke(args, cwd):
    return subprocess.run([sys.executable, "-B", *map(str, args)], cwd=cwd, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf8", errors="replace",
                          env={**os.environ, "PYTHONIOENCODING": "utf8", "PYTHONPATH": ""}, timeout=30)


class TestReleasePatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.workspace.cleanup)
        cls.tmp = Path(cls.workspace.name)
        cls.source = cls.tmp / "new source"
        cls.archive = cls.tmp / "librarian-1.2.0-src.tar.gz"
        with tarfile.open(cls.archive, "w:gz") as tar:
            for name, content in OLD_FILES.items():
                info = tarfile.TarInfo(f"librarian-1.2.0/{name}")
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
        write_files(cls.source, NEW_FILES | LOCAL)
        cls.output = cls.tmp / "release"
        cls.output.mkdir()
        cls.build_args = [ROOT / "scripts/build_release.py", "--base", cls.archive, "--root", cls.source,
                          "--add", "app/added.py", "--remove", "app/removed.py"]
        result = invoke([*cls.build_args, "--output", cls.output], cls.tmp)
        if result.returncode:
            raise RuntimeError(result.stderr + result.stdout)
        cls.patch = cls.output / "librarian-patch-1.2.0-to-1.2.1.sh"
        cls.full = cls.output / "librarian-1.2.1-src.tar.gz"

    def setUp(self):
        workspace = tempfile.TemporaryDirectory(dir=self.tmp)
        self.addCleanup(workspace.cleanup)
        self.project = Path(workspace.name)
        self.original = OLD_FILES | LOCAL | {"compose.yml": COMPOSE.replace(DEFAULT_BIND, CUSTOM_BIND)}
        write_files(self.project, self.original)
        (self.project / ".env").chmod(0o600)

    def run_patch(self, *options, success=True):
        result = invoke([self.patch, *options], self.project)
        transcript = result.stdout + result.stderr
        if success:
            self.assertEqual(result.returncode, 0, transcript)
        else:
            self.assertNotEqual(result.returncode, 0, transcript)
        self.assertNotIn("installation-secret", transcript)
        return transcript

    def test_archive_and_patch_are_reproducible_and_exclude_local_state(self):
        with tarfile.open(self.full) as tar:
            actual = {member.name.removeprefix("librarian-1.2.1/"): tar.extractfile(member).read()
                      for member in tar.getmembers() if member.isfile()}
        self.assertEqual(actual, NEW_FILES)
        rebuilt = self.project / "release"
        rebuilt.mkdir()
        result = invoke([*self.build_args, "--output", rebuilt], self.tmp)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        for item in (self.patch, self.full):
            self.assertEqual(item.read_bytes(), (rebuilt / item.name).read_bytes(), item.name)

    def test_preflight_in_place_update_repeat_and_rollback(self):
        before = file_snapshot(self.project)
        self.run_patch("--check")
        self.assertEqual(file_snapshot(self.project), before)
        with tempfile.TemporaryDirectory(prefix="library-本-", dir=self.tmp) as unicode_root:
            write_files(Path(unicode_root), self.original)
            checked = subprocess.run([sys.executable, "-B", str(self.patch), "--check"], cwd=unicode_root,
                                     capture_output=True, env={**os.environ, "PYTHONIOENCODING": "cp1251:strict"})
            self.assertEqual(checked.returncode, 0, checked.stderr.decode("cp1251", errors="replace"))
        self.run_patch("--files-only")
        self.run_patch("--files-only")
        expected = NEW_FILES | LOCAL
        expected["compose.yml"] = NEW_FILES["compose.yml"].replace(DEFAULT_BIND, CUSTOM_BIND)
        for name, contents in expected.items():
            self.assertEqual((self.project / name).read_bytes(), contents, name)
        self.assertFalse((self.project / "app/removed.py").exists())
        if os.name == "posix":
            self.assertEqual((self.project / ".env").stat().st_mode & 0o777, 0o600)
        self.run_patch("--rollback", "--files-only")
        self.assertFalse((self.project / "app/added.py").exists())
        for name, contents in before.items():
            self.assertEqual((self.project / name).read_bytes(), contents, name)

    def test_release_inventory_supplies_additions_and_removals(self):
        src = self.project / "src"
        out = self.project / "dist"
        manifest = "deploy/releases/1.2.1.json"
        raw = json.dumps({"base": "1.2.0", "add": ["app/added.py"], "remove": ["app/removed.py"]}).encode()
        expected = NEW_FILES | {manifest: raw}
        write_files(src, expected | LOCAL)
        result = invoke([ROOT / "scripts/build_release.py", "--base", self.archive, "--root", src,
                         "--output", out], self.tmp)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with tarfile.open(out / self.full.name) as tar:
            actual = {member.name.removeprefix("librarian-1.2.1/"): tar.extractfile(member).read()
                      for member in tar.getmembers() if member.isfile()}
        self.assertEqual(actual, expected)

    def test_local_source_conflict_blocks_all_replacements(self):
        (self.project / "app/search.py").write_bytes(b"site-specific search behaviour\n")
        before = file_snapshot(self.project)
        diagnostics = self.run_patch("--check", success=False)
        self.assertIn("search.py", diagnostics)
        self.run_patch("--files-only", success=False)
        for name, contents in before.items():
            self.assertEqual((self.project / name).read_bytes(), contents, name)
        self.assertFalse((self.project / "app/added.py").exists())

    def test_symlinked_source_is_never_replaced(self):
        outside = self.project / "unrelated.py"
        outside.write_bytes(OLD_FILES["app/search.py"])
        path = self.project / "app/search.py"
        path.unlink()
        try:
            path.symlink_to(outside)
        except OSError as error:
            if os.name != "nt" or getattr(error, "winerror", 0) != 1314:
                raise
            self.skipTest("Windows requires permission to create symbolic links")
        self.run_patch("--files-only", success=False)
        self.assertTrue(path.is_symlink())
        self.assertEqual(outside.read_bytes(), OLD_FILES["app/search.py"])
        self.assertEqual((self.project / VERSION_FILE).read_bytes(), OLD_VERSION)

    def test_new_release_file_conflicting_with_local_file_is_preserved(self):
        (self.project / "app/added.py").write_bytes(b"unrelated site-local file")
        self.run_patch("--files-only", success=False)
        self.assertEqual((self.project / "app/added.py").read_bytes(), b"unrelated site-local file")
        self.assertEqual((self.project / VERSION_FILE).read_bytes(), OLD_VERSION)

    def test_apply_resumes_after_partial_file_updates(self):
        # A process interruption between two file replacements leaves a mixed tree.
        (self.project / VERSION_FILE).write_bytes(NEW_VERSION)
        (self.project / "app/removed.py").unlink()
        self.run_patch("--files-only")
        self.assertEqual((self.project / "app/search.py").read_bytes(), NEW_FILES["app/search.py"])
        self.assertEqual((self.project / "app/added.py").read_bytes(), NEW_FILES["app/added.py"])
        self.assertEqual((self.project / ".env").read_bytes(), LOCAL[".env"])

    def run_deployment(self, fail="", *options):
        driver = r"""
import json
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

patch_file, actions_file, fail, *options = sys.argv[1:]
sys.argv = [patch_file, *options]
actions = []
def docker(args, **kwargs):
    assert args[:2] == ["docker", "compose"]
    actions.append(args[2:])
    if args[2] == "config" and "--rollback" in options:
        assert b'__version__ = "1.2.0"' in Path("app/__init__.py").read_bytes()
        assert b"new compose setting" not in Path("compose.yml").read_bytes()
    if args[2] == fail:
        raise subprocess.CalledProcessError(2, args)
    return subprocess.CompletedProcess(args, 0, stdout="container-id" if args[2] == "ps" else "")

try:
    with patch("subprocess.run", docker):
        runpy.run_path(patch_file, run_name="__main__")
finally:
    Path(actions_file).write_text(json.dumps(actions), encoding="utf-8")
"""
        call_log = self.project / "qa-compose-actions.json"
        result = invoke(["-c", driver, self.patch, call_log, fail, *options], self.project)
        return result, [cmd[0] for cmd in json.loads(call_log.read_text("utf8"))]

    def test_build_failure_stops_before_switch_and_can_retry(self):
        result, attempts = self.run_deployment("build")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(attempts, ["config", "ps", "config", "ps", "build"])
        self.assertEqual((self.project / VERSION_FILE).read_bytes(), NEW_VERSION)
        result, retry = self.run_deployment()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(retry, ["config", "ps", "build", "up", "exec"])
        self.assertEqual((self.project / ".env").read_bytes(), LOCAL[".env"])

    def test_full_rollback_restores_working_compose_before_checking_it(self):
        self.run_patch("--files-only")
        result, calls = self.run_deployment("", "--rollback")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["config", "ps", "build", "up", "exec"])

    def test_rollback_preserves_later_local_modification(self):
        self.run_patch("--files-only")
        (self.project / "app/added.py").write_bytes(b"operator change after release")
        self.run_patch("--rollback", "--files-only", success=False)
        self.assertEqual((self.project / "app/added.py").read_bytes(), b"operator change after release")
        self.assertEqual((self.project / VERSION_FILE).read_bytes(), NEW_VERSION)


if __name__ == "__main__":
    unittest.main()
