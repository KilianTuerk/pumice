"""Wikilinks, tags and preview preprocessing (no Qt imports)."""
import re
from dataclasses import dataclass
from urllib.parse import quote

FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
INLINE_CODE_RE = re.compile(
    r"(?<!`)(`+)(?!`)(?:(?!\n[ \t\r]*\n).)+?(?<!`)\1(?!`)", re.S)
WIKILINK_RE = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
TAG_RE = re.compile(r"(?<![\w#/&\\])#([\w/-]*[^\W\d][\w/-]*)")
# Places where "#word" is part of a link or HTML rather than a tag.
NOT_TAG_RE = re.compile(
    r"!?\[\[[^\[\]\n]*\]\]|\[[^\[\]\n]*\]\([^)\n]*\)|<[^<>\n]*>|\bhttps?://\S+")
FRONT_MATTER_RE = re.compile(
    r"\A\ufeff?---[ \t]*\r?\n.*?^---[ \t]*(?:\r?\n|\Z)", re.S | re.M)


@dataclass(frozen=True)
class Link:
    """A [[target#heading|alias]] link found at text[start:end]."""
    start: int
    end: int
    embed: bool
    target: str
    heading: str
    separator: str
    alias: str


def _blank(text):
    return re.sub(r"[^\r\n]", " ", text)


def mask_code(text):
    """Return text of the same length with all code replaced by spaces."""
    out = []
    fence = None
    for line in text.splitlines(keepends=True):
        match = FENCE_RE.match(line.rstrip("\r\n"))
        if fence:
            out.append(_blank(line))
            if (match and match[1].startswith(fence)
                    and not match[2].strip()):
                fence = None
        elif match and not (match[1][0] == "`" and "`" in match[2]):
            fence = match[1]
            out.append(_blank(line))
        else:
            out.append(line)
    return INLINE_CODE_RE.sub(lambda m: _blank(m[0]), "".join(out))


def wiki_links(text):
    links = []
    for found in WIKILINK_RE.finditer(mask_code(text)):
        match = WIKILINK_RE.match(text, found.start(), found.end())
        if not match:
            continue
        # Inside tables the alias separator is written as "\|".
        ref, separator, alias = re.match(
            r"(.*?)(?:(\\?\|)(.*))?$", match[2]).groups()
        target, hash_sign, heading = ref.partition("#")
        links.append(Link(match.start(), match.end(), bool(match[1]),
                          target.strip(), hash_sign + heading.strip(),
                          separator or "", alias or ""))
    return links


def format_link(link, target):
    return (f"{'!' if link.embed else ''}[[{target}{link.heading}"
            f"{link.separator}{link.alias}]]")


def replace_spans(text, edits):
    """Apply non-overlapping (start, end, replacement) edits."""
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _tag_matches(text):
    return TAG_RE.finditer(NOT_TAG_RE.sub(lambda m: _blank(m[0]),
                                          mask_code(text)))


def tags(text):
    return [match[1] for match in _tag_matches(text)]


def _escape(label):
    return re.sub(r"([\\`*_\[\]<>~])", r"\\\1", label)


def to_preview(text, image_url=lambda target: None):
    """Turn Obsidian syntax into plain Markdown with clickable links.

    image_url maps an embedded file name to a URL, or None if it is not an
    image in the vault.
    """
    text = FRONT_MATTER_RE.sub("", text, count=1)
    edits = []
    for link in wiki_links(text):
        url = image_url(link.target) if link.embed else None
        if url:
            replacement = f"![{_escape(link.target)}]({url})"
        else:
            parts = [link.target, *link.heading.split("#")]
            label = link.alias or " > ".join(p for p in parts if p)
            href = quote(link.target + link.heading, safe="")
            replacement = f"[{_escape(label)}](wikilink:{href})"
        edits.append((link.start, link.end, replacement))
    for match in _tag_matches(text):
        edits.append((match.start(), match.end(),
                      f"[#{_escape(match[1])}](tag:{quote(match[1], safe='')})"))
    return replace_spans(text, edits)
