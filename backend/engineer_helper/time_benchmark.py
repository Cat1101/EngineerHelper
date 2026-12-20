"""Run the production pipeline and archive independent observations locally."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

from .knowledge_store import KnowledgeStore
from .knowledge_vectors import LocalEncoder
from .norm_sources import norm_sources
from .plant_catalog import Catalog
from .plant_documents import PlantDocuments
from .qwen import QwenClient, load_environment
from .route_knowledge import SearchLimits
from .server import AnalysisServer


def save(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def archive_sources(paths, root):
    root.mkdir(parents=True)
    hashes = {}
    for path in paths:
        target = root / path.name
        if target.exists():
            raise ValueError(f"Дублируется имя файла {path.name}")
        shutil.copyfile(path, target)
        hashes[path.name] = hashlib.sha256(target.read_bytes()).hexdigest()
    return hashes


class Trace:
    def __init__(self, directory):
        self.directory = directory
        self.calls = []
        self.local_seconds = {}

    @contextmanager
    def measure(self, server, name, method):
        target = getattr(server, name)
        original = getattr(target, method)

        def timed(*args, **kwargs):
            started = perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                elapsed = perf_counter() - started
                self.local_seconds[method] = (
                    self.local_seconds.get(method, 0) + elapsed
                )

        class Measured:
            def __getattr__(self, attr):
                return timed if attr == method else getattr(target, attr)

        setattr(server, name, Measured())
        try:
            yield
        finally:
            setattr(server, name, target)

    def client(self):
        client = QwenClient()
        client.model = os.environ["QWEN_PROCESS_MODEL"]
        send = client.session.post

        def record(url, *, json, timeout):
            name = f"call-{len(self.calls) + 1:02d}"
            save(self.directory / f"{name}.request.json", json)
            started = perf_counter()
            call = {"id": name, "cost": None, "timeout": timeout}
            self.calls.append(call)
            try:
                response = send(url, json=json, timeout=timeout)
                call["http"] = response.status_code
                path = self.directory / f"{name}.response.json"
                path.write_bytes(response.content)
                if response.ok:
                    usage = response.json().get("usage") or {}
                    call["usage"] = usage
                    call["cost"] = usage.get("cost")
                return response
            except Exception as error:
                call["exception"] = type(error).__name__
                raise
            finally:
                call["seconds"] = perf_counter() - started
                save(self.directory / "calls.json", self.calls)

        client.session.post = record
        return client


def run_case(server, pdf, variant, directory):
    directory.mkdir()
    trace = Trace(directory)
    started = perf_counter()
    meta = {
        "drawing": pdf.name,
        "variant": variant,
        "started": datetime.now(timezone.utc).isoformat(),
    }
    save(directory / "run.json", meta)
    try:
        with (
            trace.measure(server, "plant_documents", "search"),
            trace.measure(server, "catalog", "find_inventory"),
        ):
            result = server.process_draft(
                pdf.read_bytes(), 1, variant, client=trace.client()
            )
        save(directory / "draft.json", result)
        meta["operations"] = len(result["operations"])
        meta["surfaces"] = len(result["surfaces"])
    except Exception as error:  # noqa: BLE001 - archive failed trials too
        meta["error"] = f"{type(error).__name__} {error}"
    finally:
        meta["seconds"] = perf_counter() - started
        meta["requests"] = len(trace.calls)
        meta["local_seconds"] = trace.local_seconds
        costs = [call["cost"] for call in trace.calls]
        if costs and None not in costs:
            meta["cost"] = sum(float(value) for value in costs)
        save(directory / "run.json", meta)
        print(directory, meta, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--equipment", type=Path, required=True)
    parser.add_argument("--tools", type=Path, required=True)
    parser.add_argument("--capabilities", type=Path)
    parser.add_argument("--handbook", type=Path)
    parser.add_argument("--knowledge-db", type=Path)
    parser.add_argument("--knowledge-encoder", type=Path)
    parser.add_argument(
        "--knowledge-prefetch",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument(
        "--knowledge-rounds", type=int, choices=range(4), default=3
    )
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument(
        "--variant",
        action="append",
        default=[],
        help="1-based PDF index and execution ID, e.g. 1=shaft-1",
    )
    parser.add_argument("drawings", type=Path, nargs="+")
    args = parser.parse_args()
    variants = dict(pair.split("=", 1) for pair in args.variant)
    load_environment(Path(".env"))
    os.environ["QWEN_PROCESS_MODEL"] = args.model
    root = args.out
    root.mkdir(parents=True)
    paths = [args.equipment, args.tools, *args.drawings]
    documents = [args.equipment]
    if args.capabilities:
        documents.append(args.capabilities)
        paths.append(args.capabilities)
    if args.handbook:
        paths.append(args.handbook)
    hashes = archive_sources(paths, root / "sources")
    version = subprocess.check_output(
        [
            "git",
            "-c",
            f"safe.directory={Path.cwd().as_posix()}",
            "rev-parse",
            "HEAD",
        ],
        text=True,
    ).strip()
    save(
        root / "manifest.json",
        {
            "version": version,
            "model": args.model,
            "temperature": 0,
            "sha256": hashes,
            "reasoning_override": os.getenv("QWEN_PROCESS_REASONING_EFFORT"),
            "repeat": args.repeat,
            "variants": variants,
        },
    )
    settings = SimpleNamespace(
        knowledge=KnowledgeStore(
            args.knowledge_db, access=("general", "plant")
        )
        if args.knowledge_db
        else None,
        knowledge_qwen=bool(args.knowledge_db),
        knowledge_limits=SearchLimits(
            prefetch=args.knowledge_prefetch, rounds=args.knowledge_rounds
        ),
        encoder=LocalEncoder(args.knowledge_encoder)
        if args.knowledge_encoder
        else None,
        client_dir=Path("client"),
        plant_documents=PlantDocuments(root / "index.sqlite3", documents),
        norms=norm_sources(args.capabilities, args.handbook),
        plant_catalog=Catalog.from_paths(None, args.tools),
    )
    with AnalysisServer(("127.0.0.1", 0), settings) as server:
        for iteration in range(1, args.repeat + 1):
            for index, pdf in enumerate(args.drawings, 1):
                directory = root / f"part-{index}-run-{iteration}"
                run_case(server, pdf, variants.get(str(index)), directory)


if __name__ == "__main__":
    main()
