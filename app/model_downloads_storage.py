"""Verified Hugging Face snapshots on a shared volume. Readers never need network access."""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading


_COMMIT = re.compile(r"[0-9a-f]{40}")
_OFFICIAL_HUB = "https://huggingface.co"
_SHARD = re.compile(r"model-\d+-of-\d+\.safetensors")
BGE_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
BGE_SHA256 = "b5e0ce3470abf5ef3831aa1bd5553b486803e83251590ab7ff35a117cf6aad38"
_BGE = ("BAAI/bge-m3", BGE_REVISION)
_CONFIG_FILES = {"config.json", "generation_config.json", "tokenizer.json", "tokenizer_config.json",
                 "added_tokens.json", "special_tokens_map.json", "vocab.json", "vocab.txt", "merges.txt",
                 "spiece.model", "tokenizer.model", "sentencepiece.bpe.model", "chat_template.jinja",
                 "modules.json", "1_Pooling/config.json"}
_SINGLE = "model.safetensors"
_INDEX = "model.safetensors.index.json"
_BIN = "pytorch_model.bin"
_MARKER = "librarian-manifest.json"


class HubDownloadError(ValueError):
    """Transport/Hub failure safe for a job result or an administrator response."""

    def __init__(self, status_code=None):
        self.status_code = status_code if type(status_code) is int else None
        reason = f" (HTTP {self.status_code})" if self.status_code is not None else ""
        super().__init__("Не удалось получить данные из Hugging Face" + reason)


def validate(repo_id, revision=None):
    """Validate identifiers before job submission; no remote or filesystem lookups."""
    if not isinstance(repo_id, str) or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)?", repo_id, re.ASCII):
        raise ValueError("Требуется идентификатор репозитория Hugging Face")
    if ("--" in repo_id or ".." in repo_id or repo_id.endswith(".git")
            or any(part[0] in ".-" or part[-1] in ".-" for part in repo_id.split("/"))
            or len(repo_id.split("/")[-1]) > 96):
        raise ValueError("Недопустимый идентификатор репозитория Hugging Face")
    if revision is not None and (not isinstance(revision, str)
            or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", revision, re.ASCII)
            or any(part.startswith(".") or part.endswith(".lock") for part in revision.split("/"))
            or ".." in revision or revision.endswith(".")):
        raise ValueError("Недопустимая ревизия модели")


def _root():
    return Path(os.getenv("LIBRARIAN_MODEL_CACHE") or "/var/lib/librarian/models").resolve()


def _key(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _local(path):
    # Snapshots and aliases are real files. The configured mount itself may be a symlink.
    if path.resolve() != path:
        raise ValueError("Ссылка в каталоге установленной модели")
    return path


def _allowed_file(name, repo, commit):
    return (name in _CONFIG_FILES or name in {_SINGLE, _INDEX} or bool(_SHARD.fullmatch(name))
            or (name == _BIN and (repo, commit) == _BGE))


def _manifest(folder, repo=None):
    folder = _local(folder)
    manifest = json.loads(_local(folder / _MARKER).read_text("utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("format") != 1 or manifest.get("revision") != folder.name
            or not _COMMIT.fullmatch(folder.name) or not isinstance(manifest.get("repo_id"), str)
            or (repo is not None and repo != manifest["repo_id"])
            or folder.parent.name != _key(manifest["repo_id"])):
        raise ValueError("Повреждён манифест модели")
    files = manifest.get("files")
    kinds = manifest.get("kinds")
    if (not isinstance(files, list) or not isinstance(kinds, list) or not kinds
            or any(kind not in ("embedding", "llm") for kind in kinds)):
        raise ValueError("Повреждён манифест модели")
    listed = set()
    for item in files:
        if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                or type(item.get("size")) is not int or item["size"] <= 0
                or not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])):
            raise ValueError("Повреждён список файлов модели")
        name = item["name"]
        if not _allowed_file(name, manifest["repo_id"], folder.name) or name in listed:
            raise ValueError("Повреждён список файлов модели")
        local = _local(folder / name)
        if not local.is_file() or local.stat().st_size != item["size"]:
            raise ValueError("Файлы установленной модели повреждены")
        if name == _BIN and item["sha256"] != BGE_SHA256:
            raise ValueError("Недопустимый контрольный отпечаток весов")
        listed.add(name)
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if _local(p).is_file()}
    if (not listed.intersection({_BIN, _SINGLE, _INDEX}) or "config.json" not in listed
            or sum(item["size"] for item in files) != manifest.get("size_bytes") or actual != listed | {_MARKER}):
        raise ValueError("Неполный набор файлов модели")
    return {**manifest, "path": str(folder)}


def get_manifest(repo_id, revision=None):
    """Read metadata for an installed commit or ref, without contacting Hugging Face."""
    validate(repo_id, revision)
    base = _local(_root() / _key(repo_id))
    ref = revision or "main"
    commit = ref if _COMMIT.fullmatch(ref) else _local(base / "refs" / _key(ref)).read_text("ascii")
    if not _COMMIT.fullmatch(commit):
        raise ValueError("Повреждена локальная ссылка на модель")
    return _manifest(base / commit, repo_id)


def resolve(repo_id, revision=None):
    """Resolve a published model to an absolute directory ready for offline loading."""
    return get_manifest(repo_id, revision)["path"]


def list_installed():
    """Read only published manifests and stat file sizes; do not hash model weights."""
    root = _root()
    if not root.exists():
        return []
    manifests = []
    for marker in sorted(root.glob("*/*/" + _MARKER)):
        if _COMMIT.fullmatch(marker.parent.name):
            try:
                manifests.append(_manifest(marker.parent))
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return manifests


def _select(siblings, repo, commit):
    names = set(siblings)
    selected = _CONFIG_FILES.intersection(names)
    if "config.json" not in selected:
        raise ValueError("В репозитории отсутствует config.json")
    if _INDEX in names:
        selected.add(_INDEX)
        selected.update(name for name in names if _SHARD.fullmatch(name))
    elif _SINGLE in names:
        selected.add(_SINGLE)
    elif (repo, commit) == _BGE and _BIN in names:
        selected.add(_BIN)
    else:
        raise ValueError("В репозитории нет поддерживаемых весов safetensors")
    return sorted(selected)


def _digests(path, size, git_file):
    content = hashlib.sha256()
    blob = hashlib.sha1(f"blob {size}\0".encode("ascii"), usedforsecurity=False) if git_file else None
    with path.open("rb") as stream:
        while block := stream.read(4 * 1024 * 1024):
            if blob is not None:
                blob.update(block)
            content.update(block)
    return content.hexdigest(), blob.hexdigest() if blob is not None else None


def _shapes(folder, filenames):
    from safetensors import safe_open

    index = None
    if _INDEX in filenames:
        index = json.loads((folder / _INDEX).read_text("utf-8")).get("weight_map")
        shard_names = {name for name in filenames if _SHARD.fullmatch(name)}
        if not isinstance(index, dict) or not index or set(index.values()) != shard_names:
            raise ValueError("Неполный или недопустимый индекс частей safetensors")
    shapes = {}
    for name in filenames:
        if not name.endswith(".safetensors"):
            continue
        with safe_open(str(folder / name), framework="np") as weights:
            for key in weights.keys():
                if key in shapes or (index is not None and index.get(key) != name):
                    raise ValueError("Тензор записан в неверную часть safetensors")
                shapes[key] = tuple(weights.get_slice(key).get_shape())
    if not shapes or (index is not None and set(index) != set(shapes)):
        raise ValueError("В файлах отсутствуют ожидаемые тензоры")
    return shapes


def _matches(factory, config, shapes):
    import torch
    from app.models import _construction

    if type(config) not in factory._model_mapping:
        return False
    # Compare the whole architecture, without allocating or loading real tensors.
    # This thread's tensor factories use meta storage. Concurrent inference on
    # the active model must keep allocating real tensors while an admin downloads
    # a different checkpoint.
    with _construction, torch.device("meta"):
        model = factory.from_config(config, trust_remote_code=False)
    model.tie_weights()
    prefix = model.base_model_prefix + "."
    present, required = set(), set()
    for name, parameter in model.named_parameters(remove_duplicate=False):
        base_name = name.removeprefix(prefix)
        if base_name.startswith("pooler.") and factory.__name__ == "AutoModel":
            continue  # the embedding path consumes last_hidden_state
        required.add(id(parameter))
        if any(shapes.get(key) == tuple(parameter.shape) for key in (name, base_name, prefix + name)):
            present.add(id(parameter))
    return bool(required) and required == present


def _pooling_supported(folder, config):
    modules_file = folder / "modules.json"
    if modules_file.exists():
        modules = json.loads(modules_file.read_text("utf-8"))
        supported = {"sentence_transformers.models.Transformer": "",
                     "sentence_transformers.models.Pooling": "1_Pooling",
                     "sentence_transformers.models.Normalize": None}
        for module in modules:
            kind = module.get("type")
            if kind not in supported or (supported[kind] is not None and module.get("path") != supported[kind]):
                return False
            if kind.endswith(".Pooling") and not (folder / "1_Pooling/config.json").exists():
                return False
    pooling = folder / "1_Pooling/config.json"
    if not pooling.exists():
        return True
    rules = json.loads(pooling.read_text("utf-8"))
    active = {key for key, value in rules.items() if key.startswith("pooling_mode_") and value}
    return (active in ({"pooling_mode_cls_token"}, {"pooling_mode_mean_tokens"})
            and rules.get("word_embedding_dimension") in (None, getattr(config, "hidden_size", None)))


def _kinds(folder, filenames, pipeline_tag):
    from transformers import AutoConfig, AutoModel, AutoModelForCausalLM, AutoTokenizer, GenerationConfig

    options = {"local_files_only": True, "trust_remote_code": False}
    if "tokenizer_config.json" in filenames:
        rules = json.loads((folder / "tokenizer_config.json").read_text("utf-8"))
        for key, value in rules.items():
            if key.endswith("_file") and value is not None and value not in filenames:
                raise ValueError("Токенизатор ссылается на файл за пределами набора")
    config = AutoConfig.from_pretrained(folder, **options)
    tokenizer = AutoTokenizer.from_pretrained(folder, **options)
    if "generation_config.json" in filenames:
        GenerationConfig.from_pretrained(folder, local_files_only=True)
    if not tokenizer("Проверка модели")["input_ids"]:
        raise ValueError("Токенизатор не формирует токены текста")
    if getattr(config, "quantization_config", None):
        raise ValueError("Предварительно квантованные веса не поддерживаются локальной средой")
    pooling_ok = _pooling_supported(folder, config)
    if _BIN in filenames:
        # _install verifies both the immutable revision and the canonical file digest.
        if config.model_type == "xlm-roberta" and pooling_ok:
            return ["embedding"]
        raise ValueError("Конфигурация не соответствует закреплённой модели BGE")
    shapes = _shapes(folder, filenames)
    kinds = []
    generative = pipeline_tag == "text-generation" or any(
        name.endswith(("ForCausalLM", "LMHeadModel", "ForConditionalGeneration"))
        for name in (config.architectures or []))
    embedding_job = pipeline_tag in {"feature-extraction", "sentence-similarity"} or (folder / "modules.json").exists()
    if pooling_ok and (not generative or embedding_job) and _matches(AutoModel, config, shapes):
        kinds.append("embedding")
    if tokenizer.chat_template and _matches(AutoModelForCausalLM, config, shapes):
        tokenizer.apply_chat_template([{"role": "system", "content": "Инструкция"},
                                       {"role": "user", "content": "Вопрос"}],
                                      add_generation_prompt=True, tokenize=True)
        kinds.append("llm")
    if not kinds:
        raise ValueError("Веса не соответствуют поддерживаемой архитектуре модели")
    return kinds


def _require_kind(kinds, required):
    if required is not None and required not in kinds:
        raise ValueError("Модель не поддерживает выбранную роль")


def _hub_call(operation, **kwargs):
    """Provider error bodies can echo credentials. Publish only the HTTP status."""
    try:
        return operation(**kwargs)
    except Exception as exc:
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            raise OSError(errno.ENOSPC, "Недостаточно места для файлов модели") from None
        status = getattr(getattr(exc, "response", None), "status_code", None)
        raise HubDownloadError(status) from None


def _receive(repo, commit, name, incoming, size, report, token):
    from huggingface_hub import hf_hub_download

    # Hugging Face Hub 0.36 has no per-file progress-class argument on its
    # public download API. Its staging files contain the bytes received so far.
    stop = threading.Event()
    errors = []
    def monitor():
        previous = 0
        while not stop.wait(0.75):
            try:
                received = 0
                for partial in incoming.rglob("*.incomplete"):
                    stat = partial.stat()
                    allocated = stat.st_blocks * 512 if hasattr(stat, "st_blocks") else stat.st_size
                    received += min(stat.st_size, allocated)
                received = min(received, size - 1)
                if received > previous:
                    report(received)
                    previous = received
            except FileNotFoundError:
                continue  # the downloader renamed a completed file
            except Exception as exc:
                errors.append(exc)
                return
    thread = threading.Thread(target=monitor, name="hf-transfer-progress", daemon=True)
    thread.start()
    try:
        downloaded = _hub_call(hf_hub_download, repo_id=repo, filename=name, revision=commit,
                               local_dir=incoming, etag_timeout=15, token=token,
                               endpoint=_OFFICIAL_HUB if token else None)
    finally:
        stop.set()
        thread.join()
    if errors:
        raise errors[0]
    return Path(downloaded)


def _install(repo, commit, siblings, staging, progress, required_kind, pipeline_tag, token):
    filenames = _select(siblings, repo, commit)
    if any(type(siblings[name].size) is not int or siblings[name].size <= 0 for name in filenames):
        raise ValueError("В реестре отсутствует размер файла модели")
    total = sum(siblings[name].size for name in filenames)
    done = 0
    files = []
    content = staging / "model"
    content.mkdir()
    incoming = staging / "incoming"
    progress(0, total)
    for name in filenames:
        meta = siblings[name]
        downloaded = _receive(repo, commit, name, incoming, meta.size, lambda n: progress(done + n, total), token)
        path = _local(incoming / name)
        if not path.is_file() or not downloaded.samefile(path) or path.stat().st_size != meta.size:
            raise ValueError("Получен неполный файл модели")
        digest, blob = _digests(path, meta.size, git_file=not meta.lfs)
        if meta.lfs:
            verified = digest == meta.lfs.sha256
        else:
            verified = blob == meta.blob_id
        if not verified or (name == _BIN and digest != BGE_SHA256):
            raise ValueError("Контрольная сумма файла модели не совпала")
        destination = content / name
        destination.parent.mkdir(exist_ok=True)
        os.replace(path, destination)
        files.append({"name": name, "size": meta.size, "sha256": digest})
        done += meta.size
        progress(done, total)
    kinds = _kinds(content, filenames, pipeline_tag)
    _require_kind(kinds, required_kind)
    manifest = {"format": 1, "repo_id": repo, "revision": commit, "kinds": kinds,
                "size_bytes": total, "files": files}
    (content / _MARKER).write_text(json.dumps(manifest, ensure_ascii=False), "utf-8")
    return content


def fetch(repo_id, revision=None, progress=None, *, required_kind=None):
    """Download and atomically publish one immutable revision; preserve prior refs on failure."""
    from filelock import FileLock
    from huggingface_hub import HfApi

    validate(repo_id, revision)
    if required_kind not in (None, "llm", "embedding"):
        raise ValueError("Недопустимая роль модели")
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    repo = _local(root / _key(repo_id))
    repo.mkdir(exist_ok=True)
    ref = revision or "main"
    report = progress or (lambda done, total: None)
    token = os.getenv("LIBRARIAN_HF_TOKEN") or False
    if token and (not token.isascii() or not token.isprintable() or any(c.isspace() for c in token)):
        raise ValueError("Недопустимый формат LIBRARIAN_HF_TOKEN")
    with FileLock(str(_local(repo / ".install.lock")), timeout=60):
        # Process termination can interrupt TemporaryDirectory's cleanup. Under
        # this repository's exclusive lock no other installation owns a stage.
        for stage in repo.glob(".stage-*"):
            if stage.resolve() == stage and stage.is_dir():
                shutil.rmtree(stage)
        # A pinned, installed revision can also be reused while the Hub is offline.
        if _COMMIT.fullmatch(ref) and (repo / ref).exists():
            installed = _manifest(repo / ref, repo_id)
            _require_kind(installed["kinds"], required_kind)
            report(installed["size_bytes"], installed["size_bytes"])
            return installed
        api = HfApi(endpoint=_OFFICIAL_HUB if token else None, token=token)
        info = _hub_call(api.model_info, repo_id=repo_id, revision=ref, files_metadata=True,
                         timeout=15, token=token)
        commit = info.sha
        if not isinstance(commit, str) or not _COMMIT.fullmatch(commit) or (_COMMIT.fullmatch(ref) and ref != commit):
            raise ValueError("Реестр вернул недопустимую ревизию")
        target = _local(repo / commit)
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=repo) as directory:
            staging = Path(directory)
            if not target.exists():
                siblings = {file.rfilename: file for file in info.siblings}
                content = _install(repo_id, commit, siblings, staging, report, required_kind, info.pipeline_tag, token)
                os.replace(content, target)
            installed = _manifest(target, repo_id)
            _require_kind(installed["kinds"], required_kind)
            if ref != commit:
                refs = _local(repo / "refs")
                refs.mkdir(exist_ok=True)
                alias = staging / "ref"
                alias.write_text(commit, "ascii")
                os.replace(alias, _local(refs / _key(ref)))
        report(installed["size_bytes"], installed["size_bytes"])
        return installed
