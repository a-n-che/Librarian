"""Install immutable model snapshots into Docker image layers at build time."""
import argparse
import json
import os
from pathlib import Path

MODELS_DIR = Path("/opt/models")


def fetch(repo, revision, folder, patterns):
    from huggingface_hub import snapshot_download

    snapshot_download(
        repo_id=repo,
        revision=revision,
        local_dir=str(folder),
        allow_patterns=[*patterns, "LICENSE*", "NOTICE*", "README.md"],
    )


def require_files(folder, files):
    for name in files:
        file = folder / name
        if not file.is_file() or file.stat().st_size == 0:
            raise RuntimeError(f"Incomplete model snapshot: {file}")


def fetch_embedding(folder):
    fetch(
        "BAAI/bge-m3",
        "5617a9f61b028005a4858fdac845db406aefb181",
        folder,
        ["config.json", "tokenizer*", "sentencepiece.bpe.model", "special_tokens_map.json", "pytorch_model.bin"],
    )
    require_files(folder, ["pytorch_model.bin", "sentencepiece.bpe.model", "tokenizer.json", "config.json"])


def fetch_llm(folder):
    fetch(
        "Qwen/Qwen2.5-7B-Instruct",
        "a09a35458c702b33eeacc393d103063234e8bc28",
        folder,
        ["*.json", "merges.txt", "model-*.safetensors"],
    )
    require_files(folder, ["tokenizer.json", "tokenizer_config.json", "config.json", "model.safetensors.index.json"])
    index = json.loads((folder / "model.safetensors.index.json").read_text("utf-8"))
    shards = set(index["weight_map"].values())
    if not shards:
        raise RuntimeError("Empty Qwen checkpoint index")
    require_files(folder, shards)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("target", choices=["embedding", "llm", "search", "convert"])
    target = parser.parse_args(argv).target
    if target == "convert":
        root = Path("/opt/docling-models")
        fetch(
            "docling-project/docling-layout-heron",
            "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8",
            root / "docling-project--docling-layout-heron",
            ["*.json", "model.safetensors"],
        )
        fetch(
            "docling-project/docling-models",
            "fc0f2d45e2218ea24bce5045f58a389aed16dc23",
            root / "docling-project--docling-models",
            ["model_artifacts/tableformer/*"],
        )
        return

    for model, download in (("embedding", fetch_embedding), ("llm", fetch_llm)):
        if target not in (model, "search"):
            continue
        flag = os.getenv("BUNDLE_" + model.upper()) or os.getenv("BUNDLE_SEARCH_MODELS", "1")
        if flag not in ("0", "1"):
            parser.error(f"bundle flag for {model} must be 0 or 1")
        folder = MODELS_DIR / model
        folder.mkdir(parents=True, exist_ok=True)
        if flag == "1":
            download(folder)


if __name__ == "__main__":
    main()
