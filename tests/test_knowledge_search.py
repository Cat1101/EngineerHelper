import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from engineer_helper.knowledge_search import search_knowledge
from engineer_helper.knowledge_store import KnowledgeStore
from engineer_helper.knowledge_vectors import build_vectors


class Encoder:
    version = "test"

    def encode(self, texts, *, query=False):
        return np.array(
            [
                [1, 0] if "масса" in text or "вес" in text else [0, 1]
                for text in texts
            ],
            dtype=np.float32,
        )


class SearchTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "sources.db"
        self.store = KnowledgeStore(self.path)
        self.encoder = Encoder()
        self.publish("масса отливки 20 кг")

    def publish(self, text):
        meta = {
            "document_id": "rules",
            "kind": "standard",
            "title": "Справочник",
            "edition": "1",
            "format": "pdf",
            "access": "general",
            "rights": "Тест",
            "extractor": "1",
        }
        key = self.store.stage(
            meta,
            text.encode(),
            lambda data: [
                {
                    "key": "1",
                    "text": data.decode(),
                    "page": 1,
                    "region": [1, 2, 3, 4],
                },
                {
                    "key": "2",
                    "text": "скорость",
                    "page": 2,
                    "region": [1, 2, 3, 4],
                },
            ],
        )
        self.store.activate(key, "Автор")

    def test_exact_fallback_and_cache_isolation(self):
        source = search_knowledge(self.store, "масса")
        self.assertTrue(source["issues"])
        self.assertEqual(source["matches"][0]["page"], 1)
        self.assertTrue(search_knowledge(self.store, "масса")["cached"])
        for store in [
            KnowledgeStore(self.path, access={"plant"}),
            KnowledgeStore(self.path, external=True),
        ]:
            limited = search_knowledge(store, "масса")
            self.assertFalse(limited["matches"])
            self.assertFalse(limited["cached"])
        self.publish("длина")
        self.assertFalse(search_knowledge(self.store, "масса")["matches"])

    def test_rebuild_and_model_invalidation(self):
        self.assertEqual(build_vectors(self.store, self.encoder), 2)
        self.assertEqual(build_vectors(self.store, self.encoder), 0)
        exact = search_knowledge(self.store, "вес", method="fts")
        self.assertFalse(exact["matches"])
        hybrid = search_knowledge(self.store, "вес", encoder=self.encoder)
        self.assertEqual(hybrid["matches"][0]["key"], "1")
        self.encoder.version = "new"
        changed = search_knowledge(self.store, "масса", encoder=self.encoder)
        self.assertNotEqual(changed["index"], hybrid["index"])
        self.assertTrue(changed["issues"])
        self.assertTrue(changed["matches"])
        self.assertEqual(build_vectors(self.store, self.encoder), 2)
        self.assertFalse(
            search_knowledge(self.store, "масса", encoder=self.encoder)[
                "issues"
            ]
        )
