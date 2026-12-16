"""Small, dependency-free Markdown renderer for game notes.

The parser produces a list of blocks whose inline content is safe Pango
markup.  Everything is escaped before formatting, so raw HTML in notes can
never inject markup into the GTK label.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass


@dataclass
class MarkdownBlock:
    kind: str  # paragraph | heading | code | list_item | quote | hr
    text: str = ""
    markup: str = ""
    level: int = 0
    marker: str = ""


_FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s*(?:-\s*){3,}$|^\s*(?:\*\s*){3,}$|^\s*(?:_\s*){3,}$")
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_TASK_RE = re.compile(r"^\[([ xX])\]\s+(.*)$")
_QUOTE_RE = re.compile(r"^\s{0,3}>\s?(.*)$")
_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(((?:https?://|mailto:)[^\s)]+)\)")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"']+")


def _escape(value: str) -> str:
    return html.escape(value, quote=False)


def _format_emphasis(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)
    text = re.sub(
        r"(?<!\*)\*(?!\*)([^*\n]+?)(?<!\*)\*(?!\*)",
        r"<i>\1</i>",
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z0-9_])_(?!_)([^_\n]+?)_(?![A-Za-z0-9_])",
        r"<i>\1</i>",
        text,
    )
    return text


def render_inline(text: str) -> str:
    """Convert inline Markdown to Pango markup (safely escaped)."""
    tokens: list[str] = []

    def stash(markup: str) -> str:
        index = len(tokens)
        tokens.append(markup)
        return f"\x01{index}\x01"

    value = str(text or "")
    value = _CODE_SPAN_RE.sub(
        lambda m: stash(f"<tt>{_escape(m.group(1))}</tt>"), value
    )

    def link_repl(match: re.Match) -> str:
        label = _escape(match.group(1))
        label = _format_emphasis(label)
        url = html.escape(match.group(2), quote=True)
        return stash(f'<a href="{url}">{label}</a>')

    value = _LINK_RE.sub(link_repl, value)

    def bare_repl(match: re.Match) -> str:
        url = match.group(0).rstrip(".,;:!?)]}")
        if not url:
            return ""
        suffix = match.group(0)[len(url):]
        safe = html.escape(url, quote=True)
        return stash(f'<a href="{safe}">{_escape(url)}</a>') + suffix

    value = _BARE_URL_RE.sub(bare_repl, value)
    value = _escape(value)
    value = _format_emphasis(value)
    # Restore placeholders (links may contain code tokens, so loop).
    for _ in range(3):
        changed = False
        for index, markup in enumerate(tokens):
            token = f"\x01{index}\x01"
            if token in value:
                value = value.replace(token, markup)
                changed = True
        if not changed:
            break
    return value


def parse_markdown(text: str) -> list[MarkdownBlock]:
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[MarkdownBlock] = []
    paragraph: list[str] = []
    quote: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            raw = "\n".join(paragraph).strip()
            if raw:
                blocks.append(
                    MarkdownBlock(
                        kind="paragraph",
                        text=raw,
                        markup=render_inline(raw),
                    )
                )
            paragraph.clear()

    def flush_quote() -> None:
        if quote:
            raw = "\n".join(quote).strip()
            if raw:
                blocks.append(
                    MarkdownBlock(
                        kind="quote",
                        text=raw,
                        markup=render_inline(raw),
                    )
                )
            quote.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE_RE.match(line)
        if fence:
            flush_paragraph()
            flush_quote()
            marker = fence.group(1)
            fence_char = marker[0]
            fence_len = len(marker)
            code_lines: list[str] = []
            i += 1
            while i < len(lines):
                closing = lines[i].strip()
                if (
                    closing
                    and set(closing) == {fence_char}
                    and len(closing) >= fence_len
                ):
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            code_text = "\n".join(code_lines)
            blocks.append(
                MarkdownBlock(
                    kind="code",
                    text=code_text,
                    markup=_escape(code_text),
                )
            )
            continue

        if not line.strip():
            flush_paragraph()
            flush_quote()
            i += 1
            continue

        if _HR_RE.match(line):
            flush_paragraph()
            flush_quote()
            blocks.append(MarkdownBlock(kind="hr"))
            i += 1
            continue

        heading = _HEADING_RE.match(line)
        if heading:
            flush_paragraph()
            flush_quote()
            content = heading.group(2)
            blocks.append(
                MarkdownBlock(
                    kind="heading",
                    text=content,
                    markup=render_inline(content),
                    level=len(heading.group(1)),
                )
            )
            i += 1
            continue

        quote_match = _QUOTE_RE.match(line)
        if quote_match:
            flush_paragraph()
            quote.append(quote_match.group(1))
            i += 1
            continue

        list_match = _LIST_RE.match(line)
        if list_match:
            flush_paragraph()
            flush_quote()
            indent = len(list_match.group(1).replace("\t", "    "))
            token = list_match.group(2)
            content = list_match.group(3)
            if token[0].isdigit():
                label = token
            else:
                label = "•"
            task = _TASK_RE.match(content)
            if task:
                checked = task.group(1).lower() == "x"
                label = "☑" if checked else "☐"
                content = task.group(2)
            blocks.append(
                MarkdownBlock(
                    kind="list_item",
                    text=content,
                    markup=render_inline(content),
                    level=min(indent // 2, 4),
                    marker=label,
                )
            )
            i += 1
            continue

        flush_quote()
        paragraph.append(line)
        i += 1

    flush_paragraph()
    flush_quote()
    return blocks
