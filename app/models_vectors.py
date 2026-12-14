"""Encode complete texts with a local Hugging Face embedding model."""
from collections import Counter


def _window_length(tokenizer, model):
    from transformers.tokenization_utils_base import LARGE_INTEGER

    limits = [tokenizer.model_max_length, getattr(model.config, "max_position_embeddings", None),
              getattr(model.config, "n_positions", None)]
    embeddings = getattr(model.base_model, "embeddings", None)
    positions = getattr(embeddings, "position_embeddings", None)
    if positions is not None and getattr(positions, "num_embeddings", None):
        # RoBERTa/XLM-R starts absolute positions at padding_idx+1. For
        # BGE-M3 this gives 8192 usable positions in an 8194-row table.
        offset = 0 if positions.padding_idx is None else positions.padding_idx + 1
        limits.append(positions.num_embeddings - offset)
    finite = [n for n in limits if isinstance(n, int) and 0 < n < LARGE_INTEGER]
    # Models without a declared context bound still need finite attention
    # buffers. This fallback controls work per forward pass only.
    return min(finite, default=512)


def _windows(texts, tokenizer, length, special):
    if length <= special:
        raise ValueError("Окно модели не вмещает токены текста")
    if tokenizer.is_fast:
        encoded = tokenizer(texts, max_length=length, truncation=True, return_overflowing_tokens=True,
                            padding=False, return_attention_mask=True)
        owners = encoded.pop("overflow_to_sample_mapping")
        for n, owner in enumerate(owners):
            yield owner, {key: sequences[n] for key, sequences in encoded.items()}
    else:
        # Slow tokenizers expose different overflow fields. Split their original
        # token IDs, then let the tokenizer add the correct wrapper to each piece.
        raw = tokenizer(texts, add_special_tokens=False, truncation=False, padding=False,
                        return_attention_mask=False, verbose=False)["input_ids"]
        stride = length - special
        for owner, ids in enumerate(raw):
            for start in range(0, max(1, len(ids)), stride):
                yield owner, tokenizer.prepare_for_model(ids[start:start + stride],
                                                          return_attention_mask=True, verbose=False)


def _batches(windows, pad_id):
    short = []
    for owner, inputs in windows:
        if pad_id is None or len(inputs["input_ids"]) > 512:
            # Avoid padding a batch of short queries to a full document window.
            yield [(owner, inputs)]
        else:
            short.append((owner, inputs))
            if len(short) == 16:
                yield short
                short = []
    if short:
        yield short


def encode(texts, tokenizer, model, device, *, mean_pooling):
    import torch
    from torch.nn.functional import normalize

    special = tokenizer.num_special_tokens_to_add(pair=False)
    windows = list(_windows(texts, tokenizer, _window_length(tokenizer, model), special))
    counts = Counter(owner for owner, _ in windows)
    vectors = [None] * len(texts)
    with torch.inference_mode():
        for batch in _batches(windows, tokenizer.pad_token_id):
            tokens = tokenizer.pad([row for _, row in batch], padding=len(batch) > 1,
                                   return_tensors="pt").to(device)
            hidden = model(**tokens).last_hidden_state
            mask = tokens.attention_mask
            if mean_pooling:
                valid = mask.unsqueeze(-1)
                pooled = (hidden * valid).sum(1) / valid.sum(1).clamp(min=1)
            else:
                # CLS precedes the content even with left-padded mixed lengths.
                pooled = hidden[torch.arange(len(batch), device=hidden.device), mask.argmax(dim=1)]
            units = normalize(pooled.float(), dim=1)
            for (owner, row), unit in zip(batch, units):
                if counts[owner] == 1:
                    vectors[owner] = unit
                else:
                    weight = len(row["input_ids"]) - special
                    if vectors[owner] is None:
                        vectors[owner] = unit * weight
                    else:
                        vectors[owner].add_(unit, alpha=weight)
        for owner, count in counts.items():
            if count > 1:
                vectors[owner] = normalize(vectors[owner], dim=0)
        return torch.stack(vectors).cpu().tolist()
