import tempfile
import unittest

from pumice import markdown
from pumice.vault import OpenNote, Vault, fuzzy_score


class MarkdownTests(unittest.TestCase):
    def test_links_and_tags_ignore_code(self):
        text = ("[[Real]] #yes `[[no]] #no`\n```\n[[no]] #no\n```\n"
                "# Heading\n[x](#anchor) http://a.b/#frag #123")
        self.assertEqual([l.target for l in markdown.wiki_links(text)], ["Real"])
        self.assertEqual(markdown.tags(text), ["yes"])

    def test_preview_converts_obsidian_syntax(self):
        out = markdown.to_preview(
            "---\ntitle: x\n---\n[[My Note#Part|alias]] [[A#B]] #to/do ![[p.png]]",
            lambda target: "file:///p.png")
        self.assertEqual(
            out, "[alias](wikilink:My%20Note%23Part) [A \\> B](wikilink:A%23B) "
                 "[#to/do](tag:to%2Fdo) ![p.png](file:///p.png)")


class VaultTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.vault = Vault(folder.name)

    def test_names_cannot_escape_the_vault(self):
        for name in ["../x", "a/../../x", ".hidden", "", "a//b", "a:b"]:
            with self.assertRaises(ValueError, msg=name):
                self.vault.create(name)
        self.assertEqual(self.vault.relative(self.vault.create("a/b")), "a/b.md")

    def test_search(self):
        apple = self.vault.create("Apple", "red fruit #food/sweet\nmore")
        pie = self.vault.create("dir/Pie", "uses apple and\nred fruit")

        def found(query):
            return [path for path, _ in self.vault.search(query)]

        self.assertEqual(found("APPLE"), [apple, pie])
        self.assertEqual(found('"red fruit" apple'), [apple, pie])
        self.assertEqual(found("fruit -uses"), [apple])
        self.assertEqual(found("tag:#food"), [apple])
        self.assertEqual(found("path:dir/ file:pie"), [pie])
        self.assertEqual(found("   "), [])
        self.assertEqual(self.vault.search("uses")[0][1], [(0, "uses apple and")])

    def test_search_sees_changes_and_skips_trash(self):
        note = self.vault.create("n", "old")
        self.assertTrue(self.vault.search("old"))
        OpenNote(note).save("newer text")
        self.assertFalse(self.vault.search("old"))
        self.vault.trash(note)
        self.assertFalse(self.vault.search("newer"))

    def test_resolve_and_backlinks(self):
        root = self.vault.create("Note")
        nested = self.vault.create("sub/Note")
        other = self.vault.create("sub/Other", "x\nsee [[note]] and [[Other]]")
        top = self.vault.create("Top", "[[note]]")
        resolver = self.vault.resolver()
        self.assertEqual(resolver.resolve("sub/note"), nested)
        self.assertIsNone(resolver.resolve("missing"))
        self.assertEqual(resolver.resolve("", other), other)
        # A bare name matches the exact vault-root file first.
        self.assertEqual(self.vault.backlinks(root), [
            (top, [(0, "[[note]]")]),
            (other, [(1, "see [[note]] and [[Other]]")])])
        self.assertEqual(self.vault.backlinks(nested), [])

    def test_rename_updates_links(self):
        old = self.vault.create("Old")
        ref = self.vault.create("Ref")
        ref.write_bytes(b"[[Old#h|a]]\r\n![[old]] `[[Old]]` [[Other]]\r\n")
        self.vault.rename(old, self.vault.note_path("New"))
        self.assertEqual(
            ref.read_bytes(),
            b"[[New#h|a]]\r\n![[New]] `[[Old]]` [[Other]]\r\n")

    def test_folder_rename_updates_path_links(self):
        self.vault.create("a/Target")
        ref = self.vault.create("Ref", "[[a/Target]] [[Target]]")
        self.vault.rename(self.vault.root / "a", self.vault.folder_path("b"))
        self.assertEqual(ref.read_text(), "[[b/Target]] [[Target]]")

    def test_rename_refuses_to_overwrite(self):
        first = self.vault.create("first", "1")
        second = self.vault.create("second", "2")
        with self.assertRaises(FileExistsError):
            self.vault.rename(first, second)
        self.assertEqual(second.read_text(), "2")

    def test_save_preserves_format_and_external_edits(self):
        path = self.vault.create("n")
        path.write_bytes(b"\xef\xbb\xbfone\r\ntwo\r\n")
        note = OpenNote(path)
        self.assertEqual(note.text, "one\ntwo\n")
        self.assertIsNone(note.save("one\nTWO\n"))
        self.assertEqual(path.read_bytes(), b"\xef\xbb\xbfone\r\nTWO\r\n")
        path.write_bytes(b"external")
        conflict = note.save("mine\n")
        self.assertEqual(conflict.read_bytes(), b"external")
        self.assertEqual(OpenNote(path).text, "mine\n")

    def test_fuzzy_score(self):
        self.assertLess(fuzzy_score("note", "My Note"), fuzzy_score("nte", "Note"))
        self.assertIsNone(fuzzy_score("xyz", "Note"))


if __name__ == "__main__":
    unittest.main()
