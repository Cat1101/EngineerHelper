import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from engineer_helper.knowledge_store import KnowledgeStore, digest

META = {
    "document_id": "norms",
    "title": "Справочник",
    "edition": "2007",
    "effective": "2007-01-01",
    "access": "plant",
    "rights": "Локально",
    "kind": "handbook",
    "extractor": "1",
    "format": "doc",
}


def fragments(data):
    yield {
        "key": "row",
        "page": 1,
        "region": [1, 2, 3, 4],
        "text": data.decode(),
        "links": ["note"],
    }
    yield {
        "key": "note",
        "page": 2,
        "region": [1, 2, 4, 6],
        "text": "Примечание",
    }


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "library.db"
        self.store = KnowledgeStore(self.path, access={"plant"})

    def test_revision_and_rollback_preserve_old_original_and_links(self):
        store = self.store
        old = store.stage(META, b"one", fragments, exported=b"10")
        extract = Mock(side_effect=AssertionError)
        self.assertEqual(
            store.stage(META, b"one", extract, exported=b"10"), old
        )
        extract.assert_not_called()
        key = store.preview(old)[0]["id"]
        with self.assertRaises(PermissionError):
            store.fragment(key)
        store.activate(old, "Технолог")
        new = store.stage(META, b"two", fragments, exported=b"20")
        self.assertEqual(store.editions()[0]["id"], old)
        store.activate(new, "Технолог")
        self.assertEqual(store.editions()[0]["id"], new)
        self.assertEqual(store.preview(new)[0]["text"], "20")
        self.assertNotEqual(store.preview(new)[0]["id"], key)
        item = store.fragment(key, original=True)
        self.assertEqual(item["original"], b"one")
        self.assertEqual(item["metadata"]["export_sha256"], digest(b"10"))
        self.assertEqual(store.fragment(item["links"][0])["page"], 2)
        store.activate(old, "Технолог")
        self.assertEqual(store.editions()[0]["id"], old)
        self.assertEqual(len(store.editions(active=False)), 2)

    def test_protected_edition_cannot_be_read_by_id(self):
        edition = self.store.stage(META, b"a", fragments, exported=b"14")
        self.store.activate(edition, "Автор")
        key = self.store.preview(edition)[0]["id"]
        for reader in [
            KnowledgeStore(self.path),
            KnowledgeStore(self.path, access={"plant"}, external=True),
        ]:
            self.assertEqual(reader.editions(), [])
            with self.assertRaises(PermissionError):
                reader.fragment(key)
            with self.assertRaises(PermissionError):
                reader.preview(edition)
            with self.assertRaises(PermissionError):
                reader.activate(edition, "Автор")

    def test_future_edition_can_be_previewed_but_not_activated(self):
        current = self.store.stage(META, b"a", fragments, exported=b"10")
        self.store.activate(current, "Автор")
        upcoming = self.store.stage(
            {**META, "effective": "9999-01-01"},
            b"b",
            fragments,
            exported=b"20",
        )
        self.assertEqual(self.store.preview(upcoming)[0]["text"], "20")
        with self.assertRaisesRegex(ValueError, "не вступила"):
            self.store.activate(upcoming, "Автор")
        self.assertEqual(self.store.editions()[0]["id"], current)

    def test_bad_import_does_not_replace_index(self):
        store = self.store
        old = store.stage(META, b"one", fragments, exported=b"10")
        store.activate(old, "Технолог")
        with self.assertRaises(ValueError):
            store.stage(
                META,
                b"two",
                lambda data: list(fragments(data))[:1],
                exported=b"15",
            )
        with self.assertRaises(ValueError):
            store.stage(META, b"two", fragments)
        for kind in ("drawing", "acceptance", "benchmark"):
            with self.assertRaises(ValueError):
                store.stage(
                    {**META, "kind": kind}, b"x", fragments, exported=b"2"
                )
        self.assertEqual(store.editions()[0]["id"], old)
        self.assertEqual(len(store.editions(active=False)), 1)
