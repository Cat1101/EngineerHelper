"""Optional local multilingual E5 embeddings. No downloads at run time."""

from hashlib import sha256
from pathlib import Path

import numpy as np

from .knowledge_store import canonical, digest


def checksum(path):
    result = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


class LocalEncoder:
    def __init__(self, directory):
        import onnxruntime as rt
        from tokenizers import Tokenizer

        root = Path(directory)
        model = root / "model.onnx"
        tokenizer = root / "tokenizer.json"
        self.version = (
            f"e5-mean-v1-256:{checksum(model)}:{checksum(tokenizer)}"
        )
        self.tokenizer = Tokenizer.from_file(str(tokenizer))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
        options = rt.SessionOptions()
        options.intra_op_num_threads = 3
        self.session = rt.InferenceSession(
            str(model), options, providers=["CPUExecutionProvider"]
        )

    def encode(self, texts, *, query=False):
        prefix = "query: " if query else "passage: "
        tokens = self.tokenizer.encode_batch([prefix + text for text in texts])
        ids = np.asarray([item.ids for item in tokens], dtype=np.int64)
        masks = np.asarray(
            [item.attention_mask for item in tokens], dtype=np.int64
        )
        inputs = {
            "input_ids": ids,
            "attention_mask": masks,
            "token_type_ids": np.zeros_like(ids),
        }
        outputs = self.session.run(None, inputs)[0]
        weights = masks[:, :, None].astype(np.float32)
        pooled = (outputs * weights).sum(axis=1) / weights.sum(axis=1)
        return pooled / np.maximum(
            np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12
        )


def index_version(store, encoder=None):
    revisions = [item["id"] for item in store.editions()]
    version = encoder.version if encoder else "fts5"
    return digest(canonical(["knowledge-v1", revisions, version]).encode())


def build_vectors(store, encoder):
    if store.external:
        raise PermissionError("Индекс доступен для записи только локально")
    with store.connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS embeddings (
            model TEXT, fragment TEXT, vector BLOB NOT NULL,
            PRIMARY KEY(model,fragment))""")
        rows = list(
            db.execute(
                """
            SELECT f.id, json_extract(f.payload,'$.text') AS text
            FROM fragments f JOIN active a ON a.edition=f.edition
            JOIN editions e ON e.id=f.edition
            LEFT JOIN embeddings v ON v.fragment=f.id AND v.model=?
            WHERE (e.access=? OR e.access=?) AND v.fragment IS NULL
            ORDER BY length(text),f.id""",
                (encoder.version, *store.filters()[:2]),
            )
        )
    staged = []
    for start in range(0, len(rows), 32):
        batch = rows[start : start + 32]
        vectors = encoder.encode([row["text"] for row in batch])
        if len(vectors) != len(batch) or not np.isfinite(vectors).all():
            raise ValueError("Неполный векторный индекс")
        for row, vector in zip(batch, vectors):
            staged.append(
                (encoder.version, row["id"], vector.astype("<f4").tobytes())
            )
    with store.connect() as db:
        db.executemany(
            "INSERT OR IGNORE INTO embeddings VALUES (?,?,?)", staged
        )
    return len(staged)


def vector_search(store, encoder, query, kinds, limit):
    with store.connect() as db:
        rows = list(
            db.execute(
                """
            SELECT f.id, v.vector, json_extract(e.metadata,'$.kind') AS kind
            FROM fragments f JOIN active a ON a.edition=f.edition
            JOIN editions e ON e.id=f.edition
            LEFT JOIN embeddings v ON v.fragment=f.id AND v.model=?
            WHERE (e.access=? OR e.access=?) AND (e.external OR NOT ?)
            ORDER BY f.id""",
                (encoder.version, *store.filters()),
            )
        )
    if kinds:
        rows = [row for row in rows if row["kind"] in kinds]
    if not rows:
        return []
    if any(not row["vector"] for row in rows):
        raise ValueError(
            "Индекс этой модели ещё не собран для активных редакций"
        )
    matrix = np.stack(
        [np.frombuffer(row["vector"], dtype="<f4") for row in rows]
    )
    scores = matrix @ encoder.encode([query], query=True)[0]
    return [
        rows[index]["id"]
        for index in np.argsort(-scores, kind="stable")[:limit]
    ]
