"""Main window of Pumice."""
import re
import sys
import traceback
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

from PyQt5.QtCore import QDir, QEvent, QSettings, Qt, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import (QColor, QDesktopServices, QKeySequence, QPalette,
                         QTextCursor)
from PyQt5.QtWidgets import (QApplication, QDialog, QDockWidget, QFileDialog,
                             QFileSystemModel, QInputDialog, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMainWindow, QMenu,
                             QMessageBox, QShortcut, QSplitter, QTabWidget,
                             QTextEdit, QTreeView, QTreeWidget,
                             QTreeWidgetItem, QVBoxLayout, QWidget)

from .editor import ACCENT, Editor, Preview
from .vault import OpenNote, Vault, fuzzy_score, highlight_terms

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp"}
# Linked files that are safe to hand to the desktop (nothing executable).
OPENABLE_SUFFIXES = IMAGE_SUFFIXES | {".pdf", ".txt", ".mp3", ".wav", ".mp4"}
SEARCH_HELP = 'Search all notes: word "a phrase" -not tag:x file:x path:x'


class ResultTree(QTreeWidget):
    """Notes with their matching lines, for search results and backlinks."""
    opened = pyqtSignal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.itemClicked.connect(self._open)
        self.itemActivated.connect(self._open)

    def show_results(self, vault, results):
        self.clear()
        for path, lines in results[:200]:
            note = QTreeWidgetItem(self, [f"{vault.relative(path)[:-3]} "
                                          f"({len(lines)})"])
            note.setData(0, Qt.UserRole, (str(path), -1))
            for number, line in lines[:20]:
                child = QTreeWidgetItem(note, [line[:200]])
                child.setData(0, Qt.UserRole, (str(path), number))
                child.setToolTip(0, f"Line {number + 1}")
            note.setExpanded(True)

    def _open(self, item):
        path, line = item.data(0, Qt.UserRole)
        # Deferred: opening a note may rebuild the tree that sent the signal.
        QTimer.singleShot(0, lambda: self.opened.emit(path, line))


class SearchPanel(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window_ = window
        self.box = QLineEdit()
        self.box.setPlaceholderText("Search all notes…")
        self.box.setToolTip(SEARCH_HELP)
        self.box.setClearButtonEnabled(True)
        self.count = QLabel()
        self.results = ResultTree()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        for widget in (self.box, self.count, self.results):
            layout.addWidget(widget)
        self.timer = QTimer(self, singleShot=True, interval=250)
        self.timer.timeout.connect(self.run)
        self.box.textChanged.connect(lambda _: self.timer.start())
        self.box.returnPressed.connect(self.run)

    def run(self):
        self.timer.stop()
        vault, query = self.window_.vault, self.box.text()
        if not vault or not query.strip():
            self.results.clear()
            self.count.clear()
            return
        self.window_.save(quiet=True)
        found = vault.search(query)
        self.count.setText(f"{len(found)} matching note(s)")
        self.results.show_results(vault, found)


class QuickSwitcher(QDialog):
    """Fuzzy "open or create a note" popup."""

    def __init__(self, names, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Open or create note")
        self.resize(500, 350)
        self.names = names
        self.box = QLineEdit()
        self.box.setPlaceholderText("Type a note name…")
        self.list = QListWidget()
        layout = QVBoxLayout(self)
        layout.addWidget(self.box)
        layout.addWidget(self.list)
        self.box.installEventFilter(self)
        self.box.textChanged.connect(self.refresh)
        self.box.returnPressed.connect(self.accept)
        self.list.itemActivated.connect(lambda _: self.accept())
        self.refresh("")

    def refresh(self, query):
        query = query.strip()
        scored = ((fuzzy_score(query, name), name) for name in self.names)
        matches = sorted(item for item in scored if item[0] is not None)
        entries = [(name, name) for _, name in matches[:50]]
        if query and query.casefold() not in {n.casefold() for n in self.names}:
            entries.append((f"Create note: {query}", query))
        self.list.clear()
        for label, name in entries:
            item = QListWidgetItem(label, self.list)
            item.setData(Qt.UserRole, name)
        self.list.setCurrentRow(0)

    def selected(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.KeyPress
                and event.key() in (Qt.Key_Up, Qt.Key_Down)):
            step = 1 if event.key() == Qt.Key_Down else -1
            row = self.list.currentRow() + step
            if 0 <= row < self.list.count():
                self.list.setCurrentRow(row)
            return True
        return super().eventFilter(watched, event)


class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.vault = None
        self.note = None
        self.back, self.forward = [], []
        self.mode = self.edit_mode = "split"
        self._loading = False
        self.setWindowTitle("Pumice")
        self.resize(1200, 750)

        self.save_timer = QTimer(self, singleShot=True, interval=1000)
        self.save_timer.timeout.connect(lambda: self.save(quiet=True))
        self.preview_timer = QTimer(self, singleShot=True, interval=200)
        self.preview_timer.timeout.connect(self.render)

        self._build_panes()
        self._build_sidebars()
        self._build_menus()
        self.close_note()

        for key, restore in (("geometry", self.restoreGeometry),
                             ("state", self.restoreState)):
            if settings.value(key) is not None:
                restore(settings.value(key))

    # ----- construction -------------------------------------------------

    def _build_panes(self):
        self.editor = Editor()
        self.editor.textChanged.connect(self._text_changed)
        self.editor.link_clicked.connect(self.follow_link)
        self.preview = Preview()
        self.preview.anchorClicked.connect(self.open_url)

        self.find_box = QLineEdit()
        self.find_box.setPlaceholderText("Find in note (Enter: next, Esc: close)")
        self.find_box.textChanged.connect(lambda text: self.highlight([text]))
        self.find_box.returnPressed.connect(self.find_next)
        self.find_box.hide()
        escape = QShortcut(QKeySequence("Escape"), self.find_box, self.hide_find)
        escape.setContext(Qt.WidgetShortcut)

        self.editor_pane = QWidget()
        layout = QVBoxLayout(self.editor_pane)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.editor)
        layout.addWidget(self.find_box)
        splitter = QSplitter()
        splitter.addWidget(self.editor_pane)
        splitter.addWidget(self.preview)
        splitter.setSizes([500, 500])
        self.setCentralWidget(splitter)

    def _build_sidebars(self):
        self.model = QFileSystemModel(self)
        self.model.setFilter(QDir.AllDirs | QDir.Files | QDir.NoDotAndDotDot)
        self.model.setNameFilters(["*.md"])
        self.model.setNameFilterDisables(False)
        self.tree = QTreeView()
        self.tree.setModel(self.model)
        self.tree.setHeaderHidden(True)
        for column in range(1, self.model.columnCount()):
            self.tree.hideColumn(column)
        self.tree.clicked.connect(self._tree_clicked)
        self.tree.activated.connect(self._tree_clicked)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)

        self.search_panel = SearchPanel(self)
        self.search_panel.results.opened.connect(self.open_search_result)
        self.sidebar = QTabWidget()
        self.sidebar.addTab(self.tree, "Files")
        self.sidebar.addTab(self.search_panel, "Search")

        self.backlinks = ResultTree()
        self.backlinks.opened.connect(self.open_search_result)

        self.docks = []
        for title, widget, area in (
                ("Notes", self.sidebar, Qt.LeftDockWidgetArea),
                ("Backlinks", self.backlinks, Qt.RightDockWidgetArea)):
            dock = QDockWidget(title, self)
            dock.setObjectName(title)
            dock.setWidget(widget)
            self.addDockWidget(area, dock)
            self.docks.append(dock)

    def _build_menus(self):
        def add(menu, text, slot, *shortcuts):
            action = menu.addAction(text)
            action.triggered.connect(lambda _checked=False: slot())
            action.setShortcuts([QKeySequence(s) for s in shortcuts])

        menu = self.menuBar().addMenu("&File")
        add(menu, "Open vault…", self.choose_vault, "Ctrl+Shift+O")
        add(menu, "New note…", self.new_note, "Ctrl+N")
        add(menu, "New folder…", self.new_folder, "Ctrl+Shift+N")
        add(menu, "Save", self.save, "Ctrl+S")
        add(menu, "Rename / move…", self.rename_selected, "F2")
        add(menu, "Delete note…", self.delete_current)
        add(menu, "Quit", self.close, "Ctrl+Q")

        menu = self.menuBar().addMenu("&Edit")
        add(menu, "Bold", lambda: self.editor.wrap_selection("**"), "Ctrl+B")
        add(menu, "Italic", lambda: self.editor.wrap_selection("*"), "Ctrl+I")
        add(menu, "Find in note", self.show_find, "Ctrl+F")
        add(menu, "Search all notes", self.show_search, "Ctrl+Shift+F")

        menu = self.menuBar().addMenu("&Go")
        add(menu, "Quick switcher…", self.quick_switch, "Ctrl+O", "Ctrl+P")
        add(menu, "Back", lambda: self._travel(self.back, self.forward),
            "Alt+Left")
        add(menu, "Forward", lambda: self._travel(self.forward, self.back),
            "Alt+Right")

        menu = self.menuBar().addMenu("&View")
        add(menu, "Toggle reading view", self.toggle_reading, "Ctrl+E")
        add(menu, "Toggle split view", self.toggle_split, "Ctrl+\\")
        for dock in self.docks:
            menu.addAction(dock.toggleViewAction())

    # ----- notes --------------------------------------------------------

    def warn(self, message):
        QMessageBox.warning(self, "Pumice", str(message))

    def choose_vault(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Open vault (a folder of Markdown notes)")
        return bool(folder) and self.open_vault(folder)

    def open_vault(self, folder):
        if not Path(folder).is_dir() or not self.save():
            return False
        self.close_note()
        self.back.clear()
        self.forward.clear()
        self.vault = Vault(folder)
        root = str(self.vault.root)
        self.model.setRootPath(root)
        self.tree.setRootIndex(self.model.index(root))
        self.search_panel.box.clear()
        self.search_panel.run()
        last = (self.settings.value("note")
                if self.settings.value("vault") == root else None)
        self.settings.setValue("vault", root)
        if last and (self.vault.root / last).is_file():
            self.open_note(self.vault.root / last)
        return True

    def open_note(self, path, record=True):
        if self.note and self.note.path == path:
            return True
        if not self.save():
            return False
        try:
            note = OpenNote(path)
        except (OSError, UnicodeDecodeError) as error:
            self.warn(f"Cannot open {path.name}: {error}")
            return False
        if record and self.note:
            self.back.append(self.note.path)
            self.forward.clear()
        self.show_note(note)
        return True

    def show_note(self, note):
        self.note = note
        self._loading = True
        self.editor.setPlainText(note.text)
        note.text = self.editor.plain_text()
        self._loading = False
        self.editor.setReadOnly(False)
        self.editor.setExtraSelections([])
        self.preview.clear()
        self.render()
        self.refresh_links()
        self.tree.setCurrentIndex(self.model.index(str(note.path)))
        self.setWindowTitle(
            f"{note.path.stem} - {self.vault.root.name} - Pumice")
        self.settings.setValue("note", self.vault.relative(note.path))

    def close_note(self):
        """Clear the panes without saving."""
        self.note = None
        self.save_timer.stop()
        self._loading = True
        self.editor.clear()
        self._loading = False
        self.editor.setReadOnly(True)
        self.preview.clear()
        self.backlinks.clear()
        self.setWindowTitle("Pumice")

    def save(self, quiet=False):
        """Write pending changes. Returns False if they could not be saved."""
        if not self.note:
            return True
        self.save_timer.stop()
        try:
            conflict = self.note.save(self.editor.plain_text())
        except (OSError, UnicodeError) as error:
            self.statusBar().showMessage(f"Not saved: {error}")
            if not quiet:
                self.warn(f"Could not save the note: {error}")
            return False
        if conflict:
            self.statusBar().showMessage(
                "The file changed outside Pumice; that version was kept as "
                + conflict.name)
        return True

    def _text_changed(self):
        if not self._loading:
            self.save_timer.start()
            self.preview_timer.start()

    def check_disk(self):
        """Pick up changes made by other programs if there are no local ones."""
        if (not self.note or self.editor.plain_text() != self.note.text
                or not self.note.changed_on_disk()):
            return
        position = self.editor.textCursor().position()
        try:
            self.show_note(OpenNote(self.note.path))
        except (OSError, UnicodeDecodeError):
            self.close_note()
            return
        cursor = self.editor.textCursor()
        cursor.setPosition(
            min(position, self.editor.document().characterCount() - 1))
        self.editor.setTextCursor(cursor)

    def refresh_links(self):
        notes = self.vault.notes()
        stems = Counter(p.stem.casefold() for p in notes)
        self.editor.names.setStringList([
            p.stem if stems[p.stem.casefold()] == 1
            else self.vault.relative(p)[:-3] for p in notes])
        if self.note:
            self.backlinks.show_results(
                self.vault, self.vault.backlinks(self.note.path))

    def create_note(self, name):
        """Open the named note, creating it first if necessary."""
        if not self.save():
            return
        try:
            path = self.vault.note_path(name)
            if not path.exists():
                self.vault.create(name)
        except (OSError, ValueError) as error:
            self.warn(error)
            return
        if self.open_note(path):
            if self.mode == "read":
                self.set_mode(self.edit_mode)
            self.editor.setFocus()

    def _ask_name(self, title, folder):
        folder = folder or self.vault.root
        prefix = ("" if folder == self.vault.root
                  else self.vault.relative(folder) + "/")
        name, accepted = QInputDialog.getText(
            self, title, f"Name (inside {prefix or 'vault root'}):")
        return prefix + name.strip() if accepted and name.strip() else None

    def new_note(self, folder=None):
        name = self._ask_name("New note", folder)
        if name:
            self.create_note(name)

    def new_folder(self, folder=None):
        name = self._ask_name("New folder", folder)
        if name:
            try:
                self.vault.folder_path(name).mkdir(parents=True)
            except (OSError, ValueError) as error:
                self.warn(error)

    def rename_selected(self):
        index = self.tree.currentIndex()
        if self.tree.hasFocus() and index.isValid():
            self.rename(Path(self.model.filePath(index)))
        elif self.note:
            self.rename(self.note.path)

    def rename(self, path):
        is_note = path.is_file()
        old_name = self.vault.relative(path)
        if is_note:
            old_name = old_name[:-3]
        name, accepted = QInputDialog.getText(
            self, "Rename / move", "New name (use / to move):", text=old_name)
        if not accepted or name.strip() in ("", old_name) or not self.save():
            return
        current = self.note.path if self.note else None
        try:
            new = (self.vault.note_path(name) if is_note
                   else self.vault.folder_path(name))
            moved = self.vault.rename(path, new)
        except (OSError, ValueError, UnicodeError) as error:
            self.warn(error)
            self.check_disk()
            return
        self.back = [moved(p) for p in self.back]
        self.forward = [moved(p) for p in self.forward]
        if current:
            self.close_note()  # reload: its path or its links may have changed
            self.open_note(moved(current), record=False)

    def delete_current(self):
        if self.note:
            self.delete(self.note.path)

    def delete(self, path):
        answer = QMessageBox.question(
            self, "Delete",
            f"Move {self.vault.relative(path)} to the vault's .trash folder?")
        if answer != QMessageBox.Yes or not self.save():
            return
        current = self.note.path if self.note else None
        try:
            self.vault.trash(path)
        except (OSError, ValueError) as error:
            self.warn(error)
            return
        if current and (current == path or path in current.parents):
            self.close_note()
        self.refresh_links()

    # ----- navigation ---------------------------------------------------

    def _travel(self, source, destination):
        while source:
            path = source.pop()
            current = self.note.path if self.note else None
            if path.is_file() and path != current:
                if self.open_note(path, record=False) and current:
                    destination.append(current)
                return

    def _tree_clicked(self, index):
        if not self.model.isDir(index):
            self.open_note(Path(self.model.filePath(index)))

    def _tree_menu(self, position):
        index = self.tree.indexAt(position)
        path = (Path(self.model.filePath(index)) if index.isValid()
                else self.vault.root)
        folder = path if path.is_dir() else path.parent
        menu = QMenu(self)
        actions = {menu.addAction("New note…"): lambda: self.new_note(folder),
                   menu.addAction("New folder…"):
                       lambda: self.new_folder(folder)}
        if index.isValid():
            actions[menu.addAction("Rename / move…")] = lambda: self.rename(path)
            actions[menu.addAction("Delete…")] = lambda: self.delete(path)
        chosen = menu.exec_(self.tree.viewport().mapToGlobal(position))
        if chosen:
            actions[chosen]()

    def quick_switch(self):
        notes = {self.vault.relative(p)[:-3]: p for p in self.vault.notes()}
        dialog = QuickSwitcher(list(notes), self)
        if dialog.exec_() != QDialog.Accepted or not dialog.selected():
            return
        name = dialog.selected()
        if name in notes:
            self.open_note(notes[name])
        else:
            self.create_note(name)

    def follow_link(self, reference):
        if not self.note:
            return
        target, _, heading = reference.partition("#")
        path = self.vault.resolver().resolve(target, self.note.path)
        if path is None:
            if Path(target).suffix.lower() in OPENABLE_SUFFIXES:
                self.statusBar().showMessage(f"File not found: {target}", 5000)
            else:
                self.create_note(target)
        elif path.suffix.lower() == ".md":
            if self.open_note(path) and heading:
                self.scroll_to(heading.split("#")[-1])
        elif path.suffix.lower() in OPENABLE_SUFFIXES:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            self.statusBar().showMessage(
                f"Not opening this file type: {path.name}", 5000)

    def open_url(self, url):
        """Handle a click on a link in the preview."""
        scheme = url.scheme()
        text = url.toString(QUrl.FullyEncoded)
        if scheme == "wikilink":
            self.follow_link(unquote(text[len("wikilink:"):]))
        elif scheme == "tag":
            self.show_search("tag:" + unquote(text[len("tag:"):]))
        elif scheme in ("http", "https", "mailto"):
            QDesktopServices.openUrl(url)
        elif not scheme and self.note:
            target = unquote(url.path(QUrl.FullyEncoded))
            heading = url.fragment()
            if target:
                local = (self.note.path.parent / target).resolve()
                if (local.suffix.lower() == ".md" and local.is_file()
                        and self.vault.contains(local)):
                    self.open_note(local)
                else:
                    self.follow_link(target)
            if heading:
                self.scroll_to(heading)

    def scroll_to(self, heading):
        self.preview.scroll_to_heading(heading)
        for number, line in enumerate(self.editor.plain_text().split("\n")):
            match = re.match(r"#{1,6}\s+(.*?)[\s#]*$", line)
            if match and match[1].casefold() == heading.casefold():
                self.go_to_line(number)
                return

    def go_to_line(self, number):
        block = self.editor.document().findBlockByNumber(number)
        if block.isValid():
            self.editor.setTextCursor(QTextCursor(block))
            self.editor.centerCursor()

    # ----- searching ----------------------------------------------------

    def show_search(self, query=None):
        self.docks[0].show()
        self.sidebar.setCurrentWidget(self.search_panel)
        box = self.search_panel.box
        if query:
            box.setText(query)
            self.search_panel.run()
        box.setFocus()
        box.selectAll()

    def open_search_result(self, path, line):
        query = (self.search_panel.box.text()
                 if self.sender() is self.search_panel.results else "")
        if not self.open_note(Path(path)):
            return
        if line >= 0:
            if self.mode == "read":
                self.set_mode("split")
            self.go_to_line(line)
        self.highlight(highlight_terms(query))

    def highlight(self, terms):
        selections = []
        document = self.editor.document()
        for term in filter(None, terms):
            cursor = document.find(term)
            while not cursor.isNull():
                selection = QTextEdit.ExtraSelection()
                selection.cursor = cursor
                selection.format.setBackground(QColor("#6b5b1e"))
                selections.append(selection)
                cursor = document.find(term, cursor)
        self.editor.setExtraSelections(selections)

    def show_find(self):
        if self.mode == "read":
            self.set_mode("split")
        self.find_box.show()
        self.find_box.setFocus()
        self.find_box.selectAll()
        self.highlight([self.find_box.text()])

    def hide_find(self):
        self.find_box.hide()
        self.editor.setExtraSelections([])
        self.editor.setFocus()

    def find_next(self):
        if not self.editor.find(self.find_box.text()):
            self.editor.moveCursor(QTextCursor.Start)
            self.editor.find(self.find_box.text())

    # ----- view ---------------------------------------------------------

    def set_mode(self, mode):
        """mode is "edit", "split" or "read"."""
        self.mode = mode
        if mode != "read":
            self.edit_mode = mode
        self.editor_pane.setVisible(mode != "read")
        self.preview.setVisible(mode != "edit")
        self.render()

    def toggle_reading(self):
        self.set_mode(self.edit_mode if self.mode == "read" else "read")

    def toggle_split(self):
        self.set_mode("edit" if self.mode == "split" else "split")

    def render(self):
        self.preview_timer.stop()
        if not self.note or self.mode == "edit":
            return
        resolver = None

        def image_url(target):
            nonlocal resolver
            resolver = resolver or self.vault.resolver()
            path = resolver.resolve(target, self.note.path)
            if not path or path.suffix.lower() not in IMAGE_SUFFIXES:
                return None
            url = QUrl.fromLocalFile(str(path)).toString(QUrl.FullyEncoded)
            return url.replace("(", "%28").replace(")", "%29")

        self.preview.render(
            self.editor.plain_text(),
            [str(self.note.path.parent), str(self.vault.root)], image_url)

    # ----- window events ------------------------------------------------

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and self.vault:
            if self.isActiveWindow():
                self.check_disk()
                self.refresh_links()
            else:
                self.save(quiet=True)

    def closeEvent(self, event):
        if not self.save(quiet=True):
            answer = QMessageBox.question(
                self, "Unsaved changes",
                "The note could not be saved. Quit and lose the changes?")
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("state", self.saveState())
        event.accept()


def apply_dark_theme(app):
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in (
            (QPalette.Window, "#262626"), (QPalette.WindowText, "#dcddde"),
            (QPalette.Base, "#1e1e1e"), (QPalette.AlternateBase, "#262626"),
            (QPalette.Text, "#dcddde"), (QPalette.Button, "#2f2f2f"),
            (QPalette.ButtonText, "#dcddde"), (QPalette.ToolTipBase, "#2f2f2f"),
            (QPalette.ToolTipText, "#dcddde"), (QPalette.Highlight, "#5b45a8"),
            (QPalette.HighlightedText, "#ffffff"), (QPalette.Link, ACCENT),
            (QPalette.LinkVisited, ACCENT)):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)


def main(argv=None):
    app = QApplication(sys.argv if argv is None else argv)
    app.setApplicationName("Pumice")
    apply_dark_theme(app)
    settings = QSettings("Pumice", "Pumice")
    window = MainWindow(settings)

    def report(kind, error, trace):
        # Without a hook PyQt aborts, losing whatever is not yet saved.
        traceback.print_exception(kind, error, trace)
        window.statusBar().showMessage(f"Unexpected error: {error}")

    sys.excepthook = report
    arguments = app.arguments()[1:]
    folder = arguments[0] if arguments else settings.value("vault")
    if arguments:
        Path(folder).mkdir(parents=True, exist_ok=True)
    window.show()
    if not (folder and window.open_vault(folder)) and not window.choose_vault():
        return 0
    return app.exec_()
