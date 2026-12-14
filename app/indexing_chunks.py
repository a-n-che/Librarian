"""Markdown section boundaries shared by the indexer and document viewer."""
from __future__ import annotations

import bisect
import re


def _sections(markdown, heading_depth):
    headings = []
    start = offset = 0
    fence = None
    for line in markdown.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if marker and fence is None:
            fence = marker[1]
        elif marker and fence and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
            fence = None
        elif not fence:
            match = re.match(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*$", line.rstrip("\r\n"))
            if match and len(match[1]) <= heading_depth:
                if start < offset:
                    yield start, offset, [title for _, title in headings]
                level = len(match[1])
                title = re.sub(r"[ \t]+#+$", "", match[2]).strip()
                headings = [(n, t) for n, t in headings if n < level]
                headings.append((level, title))
                start = offset
        offset += len(line)
    if start < len(markdown):
        yield start, len(markdown), [title for _, title in headings]


def chunk_markdown(text, settings):
    """Return stable one-based sequence and line numbers; offsets refer to original text."""
    target = max(1, int(settings.get("pipeline.chunking.target_size", 1000)))
    overlap = max(0, min(int(settings.get("pipeline.chunking.overlap", 100)), target - 1))
    newlines = [m.start() for m in re.finditer("\n", text)]
    chunks = []
    # Legacy chunk anchors use H1–H3. Deeper section boundaries are opt-in.
    heading_depth = max(3, settings.get("channels.summary.heading_depth", 3))
    for start, end, chain in _sections(text, heading_depth):
        while start < end:
            limit = min(end, start + target)
            if limit < end:
                # Prefer a paragraph break. Avoid splitting off a tiny leading fragment.
                floor = start + max(overlap + 1, target // 2)
                for delimiter in ("\n\n", "\n", " "):
                    at = text.rfind(delimiter, floor, limit)
                    if at >= 0:
                        limit = at + len(delimiter)
                        break
            body = text[start:limit]
            if body.strip():
                offset = start + len(body) - len(body.lstrip())
                chunks.append({
                    "seq": len(chunks) + 1, "heading_chain": chain,
                    "start_offset": offset, "start_line": bisect.bisect_left(newlines, offset) + 1,
                    "body": body.strip(), "record_type": "TEXT",
                })
            if limit == end:
                break
            start = max(start + 1, limit - overlap)
    return chunks


def _summary_batches(pieces):
    # A summary request is a unit of work. Preserve long pieces across requests.
    batch_size = 8000
    batch = ""
    for piece in pieces:
        if batch and len(batch) + 1 + len(piece) > batch_size:
            yield batch
            batch = ""
        for offset in range(0, len(piece), batch_size):
            segment = piece[offset:offset + batch_size]
            if len(segment) == batch_size:
                yield segment
            else:
                batch = batch + "\n" + segment if batch else segment
    if batch:
        yield batch


def summary_chunks(chunks, settings, summarize):
    """Reduce each section's own text and child summaries bottom-up, including the root."""
    depth = settings.get("channels.summary.heading_depth", 3)
    nodes = {(): []}
    for chunk in chunks:
        path = tuple(chunk["heading_chain"][:depth])
        for level in range(1, len(path) + 1):
            nodes.setdefault(path[:level], [])
        nodes[path].append(chunk["body"])
    summaries = []
    for path in sorted(nodes, key=len, reverse=True):
        pieces = nodes[path]
        if not pieces:
            continue
        batches = list(_summary_batches(pieces))
        while True:
            reduced = [summarize(batch, settings) for batch in batches]
            if any(not result for result in reduced):
                return []
            if len(reduced) == 1:
                body = reduced[0]
                break
            next_batches = list(_summary_batches(reduced))
            if len(next_batches) > 1 and sum(map(len, next_batches)) >= sum(map(len, batches)):
                # A provider that echoes or expands every part cannot reduce this section.
                return []
            batches = next_batches
        summaries.append({"seq": len(chunks) + len(summaries) + 1,
                          "body": body, "record_type": "SUMMARY", "heading_chain": list(path),
                          "summary_level": max(1, len(path))})
        if path:
            nodes[path[:-1]].append(body)
    return summaries
