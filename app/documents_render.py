"""Build the static, script-free document preview in the conversion worker."""
from __future__ import annotations

import bisect
import hashlib
import html
import json
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import bleach
from markdown_it import MarkdownIt
from markdown_it.token import Token

from app.conversion_package import IMAGE_FORMATS, ConversionError, relative_path
from app.indexing_chunks import chunk_markdown


STYLE = """html { color-scheme: light dark; font: 1rem/1.6 system-ui,sans-serif }
html[data-theme=light] { color-scheme: light } html[data-theme=dark] { color-scheme: dark }
body { background: Canvas; color: CanvasText; margin: 0 auto; max-width: 76ch; padding: 1.5rem; overflow-wrap: anywhere }
nav { border-bottom: 1px solid GrayText; padding-bottom: .8rem }
a { color: LinkText } img { max-width: 100%; height: auto }
table { border-collapse: collapse; display: block; overflow-x: auto }
td,th { padding: .25rem .5rem; border: 1px solid GrayText }
blockquote { margin-inline: 0; padding-inline-start: 1rem; border-inline-start: .2rem solid GrayText }
pre { padding: .75rem; overflow: auto; border: 1px solid GrayText }
span[id^=chunk-] { scroll-margin-block-start: 1rem }
span[id^=chunk-]:target + *, :is(h1,h2,h3,h4,h5,h6):target { outline: 2px solid Highlight; outline-offset: .2rem }
"""
SAFE_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody",
             "tr", "td", "th", "strong", "em", "s", "blockquote", "code", "pre", "a",
             "img", "ul", "ol", "li", "hr", "br", "span"}


def chunk_signature(settings):
    keys = ("pipeline.chunking.target_size", "pipeline.chunking.overlap", "channels.summary.heading_depth")
    values = [settings.get(key, default) for key, default in zip(keys, (1000, 100, 3))]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()[:16]


def _local_image(root, value):
    try:
        url = urlsplit(value)
        if url.scheme or url.netloc or url.query or url.fragment:
            return False
        path_text = unquote(url.path)
        while path_text.startswith("./"):
            path_text = path_text[2:]
        rel = relative_path(path_text)
        path = (root / rel).resolve(strict=True)
        return (not any(part.startswith(".") for part in rel.parts) and
                path.is_relative_to(root) and path.suffix.lower() in IMAGE_FORMATS and path.is_file())
    except (ConversionError, OSError, ValueError, RuntimeError):
        return False


class _RawMarkup(HTMLParser):
    """Keep passive Markdown-embedded HTML, including tables emitted by converters."""

    blocked = {"script", "style", "iframe", "form", "object", "template", "noscript"}

    def __init__(self, root):
        super().__init__()
        self.root = root
        self.hidden = []
        self.fragments = []

    def handle_starttag(self, tag, attrs):
        if tag in self.blocked:
            self.hidden.append(tag)
            return
        if self.hidden or tag not in SAFE_TAGS:
            return
        kept = []
        for key, value in attrs:
            if value is None:
                continue
            allowed = (tag == "a" and key == "href" and value.startswith("#") or
                       tag == "img" and (key in ("alt", "title") or key == "src" and _local_image(self.root, value)) or
                       tag == "ol" and key == "start" and value.isdecimal())
            if allowed:
                kept.append(f' {key}="{html.escape(value, quote=True)}"')
        self.fragments.append(f"<{tag}{''.join(kept)}>")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
        elif tag in SAFE_TAGS and tag not in ("img", "br", "hr"):
            self.fragments.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.hidden:
            self.fragments.append(html.escape(data, quote=False))

    def filter(self, value):
        self.fragments.clear()
        self.feed(value)
        return "".join(self.fragments)


def render_html(markdown: str, root: Path, settings: dict) -> str:
    root = root.resolve()
    parser = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    tokens = parser.parse(markdown)
    headings = []
    starts = {}
    for index, token in enumerate(tokens):
        if token.type == "html_block":
            token.content = _RawMarkup(root).filter(token.content)
        if token.map and token.type != "inline":
            starts.setdefault(token.map[0] + 1, index)
        if token.type == "heading_open":
            inline = tokens[index + 1]
            label = "".join(child.content for child in inline.children or []
                            if child.type in ("text", "code_inline", "image")) or inline.content
            identifier = f"heading-{len(headings) + 1}"
            headings.append((identifier, label))
            token.attrSet("id", identifier)
        raw_filter = _RawMarkup(root)
        for child in token.children or []:
            if child.type == "html_inline":
                child.content = raw_filter.filter(child.content)
            elif raw_filter.hidden:
                child.type, child.content = "text", ""
            if child.type == "image" and not _local_image(root, child.attrGet("src") or ""):
                child.type = "text"
                child.content = f"[Изображение недоступно: {child.content}]" if child.content else "[Изображение недоступно]"

    # Install trusted anchors at block boundaries without reparsing chunks or duplicating overlaps.
    start_lines = sorted(starts)
    by_token = {}
    chunks = chunk_markdown(markdown, settings)
    for chunk in chunks:
        if start_lines:
            line = start_lines[max(0, bisect.bisect_right(start_lines, chunk["start_line"]) - 1)]
            by_token.setdefault(starts[line], []).append(chunk["seq"])
    # Summary hits reference a section, even though their text lives in PostgreSQL.
    # Reserve the same bottom-up sequence as the indexer's summary_chunks.
    if chunks and start_lines:
        sections = {(): 1}
        depth = settings.get("channels.summary.heading_depth", 3)
        for chunk in chunks:
            path = tuple(chunk["heading_chain"][:depth])
            for level in range(1, len(path) + 1):
                sections.setdefault(path[:level], chunk["start_line"])
        for seq, path in enumerate(sorted(sections, key=len, reverse=True), len(chunks) + 1):
            i = max(0, bisect.bisect_right(start_lines, sections[path]) - 1)
            by_token.setdefault(starts[start_lines[i]], []).append(seq)
    expanded = []
    for index, token in enumerate(tokens):
        for seq in by_token.get(index, []):
            anchor = Token("chunk_anchor", "span", 0)
            anchor.content = f'<span id="chunk-{seq}"></span>'
            expanded.append(anchor)
        expanded.append(token)
    parser.renderer.rules["chunk_anchor"] = lambda items, i, *_: items[i].content
    raw = parser.renderer.render(expanded, parser.options, {})

    def allowed(tag, attr, value):
        if attr == "id":
            return (tag == "span" and value.startswith("chunk-") or
                    tag in ("h1", "h2", "h3", "h4", "h5", "h6") and value.startswith("heading-"))
        if tag == "img":
            return attr in ("alt", "title") or attr == "src" and _local_image(root, value)
        return (tag == "a" and attr == "href" and value.startswith("#") or
                tag == "ol" and attr == "start" and value.isdecimal())

    # Bleach classifies relative URLs as HTTP. The attribute callback limits these
    # to fragment links and images verified inside this document's directory.
    content = bleach.clean(raw, tags=SAFE_TAGS, attributes=allowed, protocols=["http"], strip=True)
    toc = ""
    if headings:
        items = "".join(f'<li><a href="#{key}">{html.escape(label)}</a></li>' for key, label in headings)
        toc = f'<nav aria-label="Оглавление"><strong>Оглавление</strong><ul>{items}</ul></nav>'
    title = html.escape(headings[0][1]) if headings else "Документ"
    return (f'<!doctype html><html lang="ru" data-theme="auto"><head><meta charset="utf-8">'
            f'<meta name="chunk-settings" content="{chunk_signature(settings)}">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title}</title><link rel="stylesheet" href="style.css"></head>'
            f'<body>{toc}<main>{content}</main></body></html>')


def build_root(markdown: str, root: Path, indexing_settings: dict | None = None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(render_html(markdown, root, indexing_settings or {}), encoding="utf-8")
    (root / "style.css").write_text(STYLE, encoding="utf-8")
