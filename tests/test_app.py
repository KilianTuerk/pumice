"""GUI smoke tests; skipped when PyQt5 is not installed."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QSettings
    from PyQt5.QtWidgets import QApplication
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt5 is not installed")
class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from pumice.app import MainWindow
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "vault"
        self.root.mkdir()
        (self.root / "Home.md").write_bytes(b"# Home\n[[Other]] #tag\n")
        settings = QSettings(str(self.root.parent / "settings.ini"),
                             QSettings.IniFormat)
        self.window = MainWindow(settings)
        self.addCleanup(self.window.close)
        self.window.open_vault(self.root)
        self.window.open_note(self.root / "Home.md")

    def test_preview_link_creates_note_and_saves_edits(self):
        window = self.window
        self.assertIn("wikilink:Other", window.preview.document().toHtml())
        window.editor.appendPlainText("edited\u00a0text")
        window.follow_link("Other")
        self.assertEqual(window.note.path, self.root / "Other.md")
        self.assertIn("edited\u00a0text",
                      (self.root / "Home.md").read_text(encoding="utf-8"))
        self.assertEqual(window.backlinks.topLevelItemCount(), 1)

    def test_search_finds_unsaved_text(self):
        self.window.editor.appendPlainText("needle")
        self.window.show_search("needle")
        results = self.window.search_panel.results
        self.assertEqual(results.topLevelItemCount(), 1)
        self.assertEqual(results.topLevelItem(0).child(0).text(0), "needle")


if __name__ == "__main__":
    unittest.main()
