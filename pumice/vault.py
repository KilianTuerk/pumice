"""A vault is a folder of Markdown files (no Qt imports)."""
import os
import re
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path

from . import markdown

INVALID_NAME_RE = re.compile(r'[<>:"|?*#^\[\]\x00-\x1f]')
QUERY_RE = re.compile(r'(-?)(?:(tag|file|path):)?(?:"([^"]*)"?|(\S+))', re.I)


def write_bytes(path, data):
    """Replace a file atomically so a crash cannot truncate a note."""
    path = Path(os.path.realpath(path))
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            shutil.copymode(path, temp)
        else:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(temp, 0o666 & ~umask)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def unique_path(path):
    candidate, number = path, 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} {number}{path.suffix}")
        number += 1
    return candidate


def parse_query(query):
    """Split a query into (excluded, operator, value) terms."""
    terms = []
    for minus, operator, quoted, word in QUERY_RE.findall(query):
        value = (quoted or word).casefold()
        if operator.lower() == "tag":
            value = value.lstrip("#")
        if value:
            terms.append((bool(minus), operator.lower(), value))
    return terms


def highlight_terms(query):
    return [("#" if operator == "tag" else "") + value
            for excluded, operator, value in parse_query(query)
            if not excluded and operator in ("", "tag")]


def fuzzy_score(query, name):
    """Lower is better; None means the characters do not appear in order."""
    query, name = query.casefold(), name.casefold()
    found = name.find(query)
    if found >= 0:
        return (0, found, len(name))
    position = -1
    for char in query:
        position = name.find(char, position + 1)
        if position < 0:
            return None
    return (1, position, len(name))


class Resolver:
    """Finds the file a link points to, the way Obsidian does."""

    def __init__(self, root, files):
        self.root = root
        self.by_path = {}
        self.by_name = defaultdict(list)
        for path in files:
            relative = path.relative_to(root).as_posix().casefold()
            self.by_path[relative] = path
            self.by_name[relative.rsplit("/", 1)[-1]].append((relative, path))

    def resolve(self, target, source=None):
        target = target.strip().replace("\\", "/").lstrip("/").casefold()
        if not target:
            return source
        wanted = [target] if target.endswith(".md") else [target + ".md", target]
        for name in wanted:
            if name in self.by_path:
                return self.by_path[name]
            matches = [
                (relative, path)
                for relative, path in self.by_name.get(name.rsplit("/", 1)[-1], [])
                if ("/" + relative).endswith("/" + name)]
            if matches:
                # Prefer the linking note's folder, then the shallowest file.
                return min(matches, key=lambda item: (
                    source is None or item[1].parent != source.parent,
                    item[0].count("/"), item[0]))[1]
        return None

    def link_text(self, path, source, old_target):
        """Shortest link from source that still leads to path."""
        relative = path.relative_to(self.root).as_posix()
        if relative.lower().endswith(".md") and not old_target.lower().endswith(".md"):
            relative = relative[:-3]
        name = relative.rsplit("/", 1)[-1]
        if "/" not in old_target and self.resolve(name, source) == path:
            return name
        return relative


class Vault:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self._cache = {}

    def files(self):
        found = []
        for folder, folders, names in os.walk(self.root):
            folders[:] = [f for f in folders if not f.startswith(".")]
            found.extend(Path(folder, n) for n in names if not n.startswith("."))
        return sorted(found)

    def notes(self):
        return [p for p in self.files() if p.suffix.lower() == ".md"]

    def relative(self, path):
        return Path(path).relative_to(self.root).as_posix()

    def contains(self, path):
        return self.root in Path(path).resolve().parents

    def resolver(self):
        return Resolver(self.root, self.files())

    def text(self, path):
        """Cached, lossy read used for searching; never write this back."""
        try:
            stat = path.stat()
            key = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            if self._cache.get(path, (None,))[0] != key:
                text = path.read_bytes().decode("utf-8-sig", errors="replace")
                self._cache[path] = (key, text.replace("\r\n", "\n"))
            return self._cache[path][1]
        except OSError:
            return ""

    def folder_path(self, name):
        """Validate a user-supplied name and return its path in the vault."""
        parts = [p.strip() for p in name.strip().replace("\\", "/").split("/")]
        for part in parts:
            if not part or part.startswith(".") or INVALID_NAME_RE.search(part):
                raise ValueError(f"Invalid name: {name!r}")
        path = self.root.joinpath(*parts)
        if not self.contains(path):
            raise ValueError(f"Name leads outside the vault: {name!r}")
        return path

    def note_path(self, name):
        name = name.strip()
        if name.lower().endswith(".md"):
            name = name[:-3]
        path = self.folder_path(name)
        return path.with_name(path.name + ".md")

    def create(self, name, text=""):
        path = self.note_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "x", encoding="utf-8") as stream:
            stream.write(text)
        return path

    def rename(self, old, new):
        """Move a note or folder and repair the wikilinks that pointed to it.

        Returns a function mapping old paths to new ones.
        """
        if old == self.root or not self.contains(old):
            raise ValueError("Only items inside the vault can be renamed")
        if old in new.parents:
            raise ValueError("A folder cannot be moved into itself")
        if new.exists() and not os.path.samefile(old, new):
            raise FileExistsError(f"{self.relative(new)} already exists")

        def moved(path):
            if path == old:
                return new
            if old in path.parents:
                return new / path.relative_to(old)
            return path

        files = self.files()
        resolver = Resolver(self.root, files)
        destinations = {}
        for note in files:
            if note.suffix.lower() != ".md":
                continue
            try:
                text = note.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            destinations[note] = [
                resolver.resolve(link.target, note) if link.target else None
                for link in markdown.wiki_links(text)]

        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)

        resolver = Resolver(self.root, [moved(f) for f in files])
        for note, targets in destinations.items():
            source = moved(note)
            text = source.read_bytes().decode("utf-8")
            edits = []
            for link, target in zip(markdown.wiki_links(text), targets):
                if target is None:
                    continue
                wanted = moved(target)
                if resolver.resolve(link.target, source) != wanted:
                    name = resolver.link_text(wanted, source, link.target)
                    edits.append((link.start, link.end,
                                  markdown.format_link(link, name)))
            if edits:
                write_bytes(source,
                            markdown.replace_spans(text, edits).encode("utf-8"))
        return moved

    def trash(self, path):
        """Move to the vault's .trash folder instead of deleting."""
        if path == self.root or not self.contains(path):
            raise ValueError("Only items inside the vault can be deleted")
        bin_folder = self.root / ".trash"
        bin_folder.mkdir(exist_ok=True)
        destination = unique_path(bin_folder / path.name)
        path.rename(destination)
        return destination

    def backlinks(self, path):
        """Return [(note, [(line_number, line)])] for notes linking to path."""
        resolver = self.resolver()
        results = []
        for note in self.notes():
            if note == path:
                continue
            text = self.text(note)
            numbers = sorted({
                text.count("\n", 0, link.start)
                for link in markdown.wiki_links(text)
                if link.target and resolver.resolve(link.target, note) == path})
            if numbers:
                lines = text.split("\n")
                results.append((note, [(n, lines[n].strip()) for n in numbers]))
        return results

    def search(self, query):
        """Return [(path, [(line_number, line)])] for notes matching all terms."""
        terms = parse_query(query)
        if not terms:
            return []
        wanted = highlight_terms(query)
        results = []
        for note in self.notes():
            text = self.text(note)
            folded = text.casefold()
            relative = self.relative(note).casefold()
            name = note.stem.casefold()
            note_tags = None
            for excluded, operator, value in terms:
                if operator == "file":
                    hit = value in name
                elif operator == "path":
                    hit = value in relative
                elif operator == "tag":
                    if note_tags is None:
                        note_tags = [t.casefold() for t in markdown.tags(text)]
                    hit = any(t == value or t.startswith(value + "/")
                              for t in note_tags)
                else:
                    hit = value in folded or value in relative
                if hit == excluded:
                    break
            else:
                lines = [(number, line.strip())
                         for number, line in enumerate(text.split("\n"))
                         if any(w in line.casefold() for w in wanted)]
                title_match = any(w in name for w in wanted)
                results.append((not title_match, -len(lines), relative,
                                note, lines))
        return [(note, lines) for *_, note, lines in sorted(results)]


class OpenNote:
    """A note being edited; keeps its BOM, newline style and on-disk state."""

    def __init__(self, path):
        self.path = path
        self.disk = path.read_bytes()
        raw = self.disk.decode("utf-8")
        self.bom = "\ufeff" if raw.startswith("\ufeff") else ""
        self.newline = "\r\n" if "\r\n" in raw else "\n"
        self.text = raw[len(self.bom):].replace("\r\n", "\n")

    def changed_on_disk(self):
        try:
            return self.path.read_bytes() != self.disk
        except FileNotFoundError:
            return True

    def save(self, text):
        """Write text. Returns the path of a conflict copy if one was needed."""
        if text == self.text:
            return None  # never rewrite a note the user has not edited
        data = (self.bom + text.replace("\n", self.newline)).encode("utf-8")
        try:
            current = self.path.read_bytes()
        except FileNotFoundError:
            current = None
        conflict = None
        if current not in (None, self.disk, data):
            # Someone else edited the file; keep their version next to ours.
            conflict = unique_path(
                self.path.with_name(f"{self.path.stem} (conflict).md"))
            write_bytes(conflict, current)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_bytes(self.path, data)
        self.disk, self.text = data, text
        return conflict
