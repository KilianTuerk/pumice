"""Markdown editor and preview widgets."""
import re

from PyQt5.QtCore import QEvent, QStringListModel, Qt, pyqtSignal
from PyQt5.QtGui import (QColor, QFont, QFontDatabase, QSyntaxHighlighter,
                         QTextCharFormat, QTextCursor, QTextDocument,
                         QTextFormat)
from PyQt5.QtWidgets import QCompleter, QPlainTextEdit, QTextBrowser

from . import markdown

ACCENT = "#a88bfa"


def utf16_length(text):
    """Qt counts positions in UTF-16 units, Python in code points."""
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _style(color=None, bold=False, italic=False, mono=False):
    style = QTextCharFormat()
    if color:
        style.setForeground(QColor(color))
    if bold:
        style.setFontWeight(QFont.Bold)
    style.setFontItalic(italic)
    if mono:
        style.setFontFamily(
            QFontDatabase.systemFont(QFontDatabase.FixedFont).family())
    return style


class MarkdownHighlighter(QSyntaxHighlighter):
    RULES = [
        (re.compile(r"^#{1,6}\s.*"), _style(ACCENT, bold=True)),
        (re.compile(r"\*\*[^*]+\*\*|__[^_]+__"), _style(bold=True)),
        (re.compile(r"(?<![*\w])\*[^*\s][^*]*\*(?![*\w])"),
         _style(italic=True)),
        (re.compile(r"^\s*>.*"), _style("#8a8a8a", italic=True)),
        (re.compile(r"^\s*([-*+]|\d+\.)\s(\[[ xX]\])?"), _style("#e5a04b")),
        (re.compile(r"\[[^\[\]]*\]\([^)]*\)|https?://\S+"), _style("#5aa9e6")),
        (markdown.WIKILINK_RE, _style(ACCENT)),
        (markdown.TAG_RE, _style("#4cc2a0")),
        (re.compile(r"`[^`]+`"), _style("#e06c75", mono=True)),
    ]
    CODE = _style("#e06c75", mono=True)

    def highlightBlock(self, text):
        match = markdown.FENCE_RE.match(text)
        # State 1 is inside a ``` fence, state 2 inside a ~~~ fence.
        state = self.previousBlockState()
        if state > 0:
            closes = match and match[1][0] == "`~"[state - 1]
            self.setCurrentBlockState(0 if closes else state)
        elif match:
            self.setCurrentBlockState(1 if match[1][0] == "`" else 2)
        else:
            self.setCurrentBlockState(0)
            for pattern, style in self.RULES:
                for found in pattern.finditer(text):
                    self.setFormat(utf16_length(text[:found.start()]),
                                   utf16_length(found[0]), style)
            return
        self.setFormat(0, utf16_length(text), self.CODE)


class Editor(QPlainTextEdit):
    """Plain-text Markdown editor with [[ completion and Ctrl+click links."""
    link_clicked = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        font.setPointSize(11)
        self.setFont(font)
        self.setTabStopDistance(4 * self.fontMetrics().horizontalAdvance(" "))
        self.highlighter = MarkdownHighlighter(self.document())

        self.names = QStringListModel(self)
        self.completer = QCompleter(self.names, self)
        self.completer.setWidget(self)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchContains)
        self.completer.activated[str].connect(self._insert_completion)

    def plain_text(self):
        # toPlainText() would silently turn non-breaking spaces into spaces.
        text = self.document().toRawText()
        return text.replace("\u2029", "\n").replace("\u2028", "\n")

    def wrap_selection(self, marker):
        if self.isReadOnly():
            return
        cursor = self.textCursor()
        selected = cursor.selectedText()
        cursor.insertText(marker + selected + marker)
        if not selected:
            cursor.movePosition(QTextCursor.Left, QTextCursor.MoveAnchor,
                                len(marker))
        self.setTextCursor(cursor)

    def _text_before_cursor(self):
        cursor = self.textCursor()
        data = cursor.block().text().encode("utf-16-le", "surrogatepass")
        return data[:2 * cursor.positionInBlock()].decode("utf-16-le", "replace")

    def _update_completion(self):
        popup = self.completer.popup()
        match = re.search(r"\[\[([^\[\]|#]*)$", self._text_before_cursor())
        if not match or self.isReadOnly():
            popup.hide()
            return
        self.completer.setCompletionPrefix(match[1])
        if not self.completer.completionCount():
            popup.hide()
            return
        area = self.cursorRect()
        area.setWidth(min(400, popup.sizeHintForColumn(0)
                          + popup.verticalScrollBar().sizeHint().width()))
        self.completer.complete(area)
        popup.setCurrentIndex(self.completer.completionModel().index(0, 0))

    def _insert_completion(self, name):
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor,
                            utf16_length(self.completer.completionPrefix()))
        cursor.insertText(name)
        rest = cursor.block().text().encode("utf-16-le", "surrogatepass")
        if rest[2 * cursor.positionInBlock():].startswith("]]".encode("utf-16-le")):
            cursor.movePosition(QTextCursor.Right, QTextCursor.MoveAnchor, 2)
        else:
            cursor.insertText("]]")
        self.setTextCursor(cursor)

    def keyPressEvent(self, event):
        if self.completer.popup().isVisible() and event.key() in (
                Qt.Key_Enter, Qt.Key_Return, Qt.Key_Escape, Qt.Key_Tab,
                Qt.Key_Backtab):
            event.ignore()  # handled by the completer
            return
        super().keyPressEvent(event)
        if event.text():
            self._update_completion()

    def event(self, event):
        # Let the window's Ctrl+E win over the X11 "end of line" binding.
        if (event.type() == QEvent.ShortcutOverride
                and event.modifiers() == Qt.ControlModifier
                and event.key() == Qt.Key_E):
            event.ignore()
            return False
        return super().event(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if (event.button() != Qt.LeftButton
                or not event.modifiers() & Qt.ControlModifier):
            return
        cursor = self.cursorForPosition(event.pos())
        text = cursor.block().text()
        for link in markdown.wiki_links(text):
            if (utf16_length(text[:link.start]) <= cursor.positionInBlock()
                    <= utf16_length(text[:link.end])):
                self.link_clicked.emit(link.target + link.heading)
                return


class Preview(QTextBrowser):
    """Rendered Markdown using Qt's built-in CommonMark/GitHub parser."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.document().setDocumentMargin(16)

    def render(self, text, folders, image_url):
        position = self.verticalScrollBar().value()
        self.setSearchPaths(folders)
        document = self.document()
        document.clear()
        document.setMarkdown(markdown.to_preview(text, image_url),
                             QTextDocument.MarkdownDialectGitHub)
        self._shade_code_blocks()
        self.verticalScrollBar().setValue(position)

    def _shade_code_blocks(self):
        fence = getattr(QTextFormat, "BlockCodeFence", None)
        if fence is None:
            return
        block = self.document().begin()
        while block.isValid():
            style = block.blockFormat()
            if style.hasProperty(fence):
                style.setBackground(QColor("#2b2b2b"))
                QTextCursor(block).setBlockFormat(style)
            block = block.next()

    def scroll_to_heading(self, heading):
        document = self.document()
        block = document.begin()
        while block.isValid():
            if (block.blockFormat().headingLevel()
                    and block.text().strip().casefold() == heading.casefold()):
                top = document.documentLayout().blockBoundingRect(block).top()
                self.verticalScrollBar().setValue(int(top))
                return
            block = block.next()
