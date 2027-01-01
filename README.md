# Pumice

A small Obsidian-like note-taking app. Notes are plain `.md` files in a folder
(the *vault*), so existing Obsidian vaults can be opened too. The only
dependency is PyQt5.

```sh
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m pumice ~/notes        # without a path: last vault, or a folder picker
```

## Features

- Markdown editor with highlighting, autosave and a live preview
  (headings, lists, task lists, tables, code blocks, images)
- `[[Note]]`, `[[Note#Heading|alias]]` and `![[image.png]]`, with completion
  after `[[`; clicking a link to a missing note creates it
- Backlinks panel, `#tags`, file tree with folders
- Search across all notes
- Renaming or moving updates wikilinks; deleting moves files to `.trash`
- If another program changes a note you are editing, its version is kept as
  `Name (conflict).md`

## Search syntax

All terms must match, ignoring case.

| Term           | Matches                      |
|----------------|------------------------------|
| `word`         | text or path contains it     |
| `"two words"`  | exact phrase                 |
| `-word`        | excludes notes containing it |
| `tag:project`  | `#project` and `#project/…`  |
| `file:name`    | note name contains it        |
| `path:folder/` | path contains it             |

## Shortcuts

| Key                 | Action                           |
|---------------------|----------------------------------|
| Ctrl+N              | New note                         |
| Ctrl+O / Ctrl+P     | Quick switcher (open or create)  |
| Ctrl+Shift+F        | Search all notes                 |
| Ctrl+F              | Find in note                     |
| Ctrl+E              | Toggle reading view              |
| Ctrl+\\             | Toggle split view                |
| Ctrl+click          | Follow a link in the editor      |
| Alt+Left / Right    | Back / forward                   |
| F2                  | Rename or move                   |
| Ctrl+B / Ctrl+I     | Bold / italic                    |
| Ctrl+Shift+O        | Open another vault               |

## Tests

```sh
python -m unittest
```

The GUI tests are skipped if PyQt5 is not installed.

## Limitations

The preview uses Qt's Markdown renderer: no math, Mermaid, callouts, plugins or
graph view, and embedded notes (`![[Note]]`) show as links.
