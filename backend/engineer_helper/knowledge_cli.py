"""Import and benchmark local sources without exposing control answers to search."""

import argparse
import json
from pathlib import Path
from statistics import median

from .knowledge_import import import_document
from .knowledge_search import search_knowledge
from .knowledge_store import KnowledgeStore
from .knowledge_vectors import LocalEncoder, build_vectors


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def trial(store, question, method, encoder):
    request = question["request"]
    result = search_knowledge(
        store, encoder=encoder, method=method, cache=False, **request
    )
    expected = question["expected"]
    hits = result["matches"]
    if expected is None:
        correct = not hits
    else:
        correct = any(
            all(hit.get(key) == value for key, value in expected.items())
            for hit in hits
        )
    return {
        "event": result["event"],
        "index": result["index"],
        "seconds": result["seconds"],
        "correct": correct,
        "type": "refusal"
        if expected is None
        else "cell"
        if "column" in expected
        else "fragment",
        "issues": result["issues"],
        "hits": [item["id"] for item in hits],
    }


def benchmark(store, questions, encoder):
    if not questions:
        raise ValueError("Нет независимых контрольных вопросов")
    results = {}
    for method in ("fts", "hybrid", "tables"):
        rows = [
            trial(store, question, method, encoder) for question in questions
        ]
        metrics = {}
        for group in ("fragment", "cell", "refusal"):
            sample = [
                item["correct"] for item in rows if item["type"] == group
            ]
            metrics[group] = {"correct": sum(sample), "total": len(sample)}
        results[method] = {
            "metrics": metrics,
            "median_seconds": median(row["seconds"] for row in rows),
            "trials": rows,
        }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--plant", action="store_true")
    parser.add_argument("--encoder", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    stage = commands.add_parser("stage")
    stage.add_argument("original", type=Path)
    stage.add_argument("description", type=Path)
    stage.add_argument("--export", type=Path)
    commands.add_parser("list")
    preview = commands.add_parser("preview")
    preview.add_argument("id")
    preview.add_argument("--offset", type=int, default=0)
    publish = commands.add_parser("activate")
    publish.add_argument("id")
    publish.add_argument("author")
    commands.add_parser("vectors")
    query = commands.add_parser("search")
    query.add_argument("question")
    compare = commands.add_parser("benchmark")
    compare.add_argument("questions", type=Path)
    compare.add_argument("out", type=Path)
    args = parser.parse_args()
    store = KnowledgeStore(
        args.db, access=("general", "plant") if args.plant else ("general",)
    )
    encoder = LocalEncoder(args.encoder) if args.encoder else None
    if args.action == "stage":
        spec = read(args.description)
        result = import_document(
            store,
            spec["metadata"],
            args.original.read_bytes(),
            exported=args.export.read_bytes() if args.export else None,
            options=spec.get("options"),
        )
    elif args.action == "list":
        result = {
            "editions": store.editions(active=False),
            "active": store.editions(),
        }
    elif args.action == "preview":
        result = store.preview(args.id, offset=args.offset)
    elif args.action == "activate":
        store.activate(args.id, args.author)
        result = store.editions()
    elif args.action == "vectors":
        if not encoder:
            parser.error("Для векторного индекса задайте --encoder")
        result = {"indexed": build_vectors(store, encoder)}
    elif args.action == "benchmark":
        data = benchmark(store, read(args.questions), encoder)
        with args.out.open("x", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
        result = {
            key: {k: v for k, v in run.items() if k != "trials"}
            for key, run in data.items()
        }
    else:
        result = search_knowledge(store, args.question, encoder=encoder)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
