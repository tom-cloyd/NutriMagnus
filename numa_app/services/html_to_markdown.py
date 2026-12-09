"""Turn a printout page's HTML into Markdown, for the recipe print page's
"Export as Markdown" (the page's own HTML is what "Export as HTML" saves).

Covers what the printout templates use: headings, paragraphs, line breaks,
bold and italic, tables, lists. Anything else contributes its text. Built on
the standard library's HTMLParser, so it needs no extra package.

Docs: README-numa-documentation.md → `print.html`
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

_VOID = {"br", "hr", "img", "input", "meta", "link", "col", "area", "base", "wbr", "source"}
_SKIP = {"head", "style", "script", "title", "button", "select", "input", "textarea", "template"}
_BLOCK = {"html", "body", "div", "p", "section", "article", "aside", "nav", "header", "footer",
          "main", "form", "blockquote", "table", "ul", "ol", "li", "hr",
          "h1", "h2", "h3", "h4", "h5", "h6"}
_BR = "\x00"   # a hard line break, until a block is finished


class _Node:
    def __init__(self, tag: str, attrs: dict[str, str]):
        self.tag, self.attrs, self.children = tag, attrs, []


class _TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _escape(text: str) -> str:
    return re.sub(r"([\\*_`])", r"\\\1", text)


def _skipped(node: _Node) -> bool:
    return node.tag in _SKIP or "no-print" in node.attrs.get("class", "").split()


def _inline(node, pre: bool) -> str:
    """A node's text with inline markup; line breaks as _BR."""
    if isinstance(node, str):
        text = _escape(node)
        if pre:
            return text.replace("\r\n", "\n").replace("\n", _BR)
        return re.sub(r"\s+", " ", text)
    if _skipped(node):
        return ""
    if node.tag == "br":
        return _BR
    pre = pre or "pre-wrap" in node.attrs.get("style", "")
    inner = "".join(_inline(c, pre) for c in node.children)
    if node.tag in ("strong", "b", "em", "i") and inner.strip():
        mark = "**" if node.tag in ("strong", "b") else "*"
        lead = inner[: len(inner) - len(inner.lstrip())]
        trail = inner[len(inner.rstrip()):]
        return f"{lead}{mark}{inner.strip()}{mark}{trail}"
    return inner


def _finish(text: str) -> str:
    """Inline text to a finished block: hard breaks, a blank line (two breaks)
    as a paragraph break."""
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(rf"[ \t]*{_BR}[ \t]*", _BR, text.strip(" \t\n"))
    text = text.strip(_BR)
    text = re.sub(rf"{_BR}{{2,}}", "\n\n", text)
    text = text.replace(_BR, "  \n")
    # A line starting with a Markdown marker would become a heading, list item or quote.
    text = re.sub(r"(?m)^(\s*)([#>+-])(?=\s)", r"\1\\\2", text)
    return re.sub(r"(?m)^(\s*\d+)\.(?=\s)", r"\1\\.", text)


def _cell(node: _Node) -> str:
    text = _inline(node, False).strip(" \t\n" + _BR)
    text = re.sub(rf"\s*{_BR}\s*", "<br>", text)
    return re.sub(r"\s+", " ", text).replace("|", r"\|")


def _table(node: _Node) -> str:
    rows: list[list[str]] = []
    header = False

    def walk(n):
        nonlocal header
        for c in n.children:
            if isinstance(c, _Node) and not _skipped(c):
                if c.tag == "tr":
                    cells = [x for x in c.children if isinstance(x, _Node) and x.tag in ("td", "th")]
                    if cells:
                        if not rows and all(x.tag == "th" for x in cells):
                            header = True
                        rows.append([_cell(x) for x in cells])
                else:
                    walk(c)
    walk(node)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    head, body = (rows[0], rows[1:]) if header else ([""] * width, rows)
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] * width) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def _blocks(node: _Node, pre: bool = False) -> list[str]:
    """A container's children as a list of Markdown blocks."""
    out: list[str] = []
    run: list[str] = []

    def flush():
        text = _finish("".join(run))
        if text:
            out.append(text)
        run.clear()

    for c in node.children:
        if isinstance(c, str) or (c.tag not in _BLOCK and not _skipped(c)):
            run.append(_inline(c, pre))
            continue
        if _skipped(c):
            continue
        flush()
        out.extend(_block(c, pre))
    flush()
    return out


def _block(node: _Node, pre: bool) -> list[str]:
    tag = node.tag
    pre = pre or "pre-wrap" in node.attrs.get("style", "")
    if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        text = re.sub(r"\s+", " ", _inline(node, False).replace(_BR, " ")).strip()
        return [f"{'#' * int(tag[1])} {text}"] if text else []
    if tag == "hr":
        return ["---"]
    if tag == "table":
        table = _table(node)
        return [table] if table else []
    if tag in ("ul", "ol"):
        items = [c for c in node.children if isinstance(c, _Node) and c.tag == "li"]
        lines = []
        for n, li in enumerate(items, 1):
            marker = f"{n}." if tag == "ol" else "-"
            body = "\n\n".join(_blocks(li, pre)) or ""
            indent = " " * (len(marker) + 1)
            lines.append(f"{marker} " + body.replace("\n", "\n" + indent))
        return ["\n".join(lines)] if lines else []
    if tag == "blockquote":
        body = "\n\n".join(_blocks(node, pre))
        return ["> " + body.replace("\n", "\n> ")] if body else []
    return _blocks(node, pre)


def html_to_markdown(html: str) -> str:
    """The page's content as Markdown, ending with a newline."""
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    text = "\n\n".join(b for b in _blocks(builder.root) if b.strip())
    return text.strip() + "\n"
