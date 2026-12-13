"""Audit independent benchmark series from archives without new model calls."""

import json
from hashlib import sha256
from pathlib import Path


def source_issues(root, hashes):
    originals = (root / "sources").resolve()
    if not hashes:
        return ["Нет контрольных сумм входных файлов"]
    issues = []
    for name, expected in hashes.items():
        path = (originals / name).resolve()
        if path.parent != originals or not path.is_file():
            issues.append(f"Нет исходного файла в архиве · {name}")
        elif sha256(path.read_bytes()).hexdigest() != expected:
            issues.append(f"Изменён входной файл · {name}")
    return issues


def configuration(record):
    manifest = record["manifest"]
    draft = record.get("draft", {})
    retrieval = draft.get("retrieval") or {}
    versions = dict(draft.get("versions") or {})
    # Each part has its own PDF. Verify its digest against the manifest
    # separately instead of demanding that different parts share a PDF.
    versions.pop("drawing", None)
    return {
        "code": manifest["version"],
        "model": manifest["model"],
        "temperature": manifest["temperature"],
        "reasoning": manifest.get("reasoning_override"),
        "sources": manifest.get("sha256"),
        "versions": versions,
        "drawing_fingerprint": "drawing" in (draft.get("versions") or {}),
        "parameter_version": draft.get("parameter_version"),
        "retrieval": {
            name: retrieval.get(name)
            for name in ("index", "limits", "local_nii_revision")
        },
    }


def response_ids(directory, meta):
    ids = []
    for file in sorted(directory.glob("call-*.response.json")):
        try:
            response = json.loads(file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return []
        identifier = response.get("id") if isinstance(response, dict) else None
        if not isinstance(identifier, str) or not identifier.strip():
            return []
        ids.append(identifier)
    return ids if len(ids) == meta.get("requests") else []


def audit_series(parts, expected_parts, *, selected=None):
    """Count only independently evidenced runs with the same configuration."""
    issues = []
    catalog = set(range(expected_parts))
    expected = catalog if selected is None else set(selected)
    if not expected or not expected.issubset(catalog):
        raise ValueError("Проверьте состав контрольных листов")
    if set(parts) != expected:
        issues.append("Не все контрольные листы представлены")
    settings = set()
    seen = set()
    verified = set()
    total = 0
    assignments = set()
    for index, runs in parts.items():
        title = f"Лист {index + 1}"
        if len(runs) != 3:
            issues.append(f"{title} · запусков {len(runs)} из 3")
        drawings = set()
        for number, record in enumerate(runs, 1):
            total += 1
            meta = record["meta"]
            drawings.add((meta["drawing"], meta.get("variant")))
            label = f"{title}, запуск {number}"
            directory = Path(record["path"])
            root = directory.parent
            config = configuration(record)
            settings.add(json.dumps(config, sort_keys=True))
            if config["drawing_fingerprint"]:
                recorded = record["draft"]["versions"]["drawing"]
                expected_hash = (config["sources"] or {}).get(meta["drawing"])
                if not expected_hash or recorded != expected_hash:
                    issues.append(
                        f"{label} · чертёж не совпадает с манифестом"
                    )
            if root not in verified:
                issues.extend(source_issues(root, config["sources"]))
                verified.add(root)
            if (
                not record.get("draft")
                or meta.get("error")
                or record["api_failures"]
            ):
                issues.append(f"{label} · сбой или неполный ответ")
            ids = response_ids(directory, meta)
            if not ids:
                issues.append(f"{label} · нет полного набора ID ответов")
            elif len(ids) != len(set(ids)) or seen.intersection(ids):
                issues.append(f"{label} · повторно использованы ответы API")
            seen.update(ids)
        if len(drawings) != 1:
            issues.append(f"{title} · разные чертежи или исполнения")
        if assignments.intersection(drawings):
            issues.append(f"{title} · чертёж с этим исполнением уже учтён")
        assignments.update(drawings)
    if len(settings) > 1:
        issues.append("Различаются версии, условия запуска или индексы")
    return {
        "selected_parts": [index + 1 for index in sorted(expected)],
        "catalog_size": expected_parts,
        "runs": total,
        "distinct_responses": len(seen),
        "complete": total > 0 and not issues,
        "issues": list(dict.fromkeys(issues)),
    }
