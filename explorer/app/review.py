"""Local, append-only review history. Never write to the graph or the corpus."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from rdflib import URIRef
from rdflib.namespace import DCTERMS

from . import corpus, views
from .graph_service import GraphService

STORE = ".evidence-review"
STATES = ("pending", "accepted", "rejected", "deferred")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(out.name)
    try:
        with out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _archive(service, path):
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    name = digest + path.suffix.lower()
    target = service.root / STORE / "files" / name
    if not target.exists():
        _atomic(target, data)
    elif target.is_symlink() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
        raise ValueError(f"Snapshot file damaged: {name}. Restore from backup before scanning.")
    return digest


def archived_path(root, name):
    """Only captured, supported document types can be requested from the viewer."""
    if not re.fullmatch(r"[0-9a-f]{64}\.(pdf|html?)", name):
        return None
    path = root.resolve() / STORE / "files" / name
    return path if path.resolve() == path and path.is_file() else None


def _capture(service):
    service.reload(force=True)
    graph = service.graph
    claims = defaultdict(dict)
    for iri, snippets in views.evidence_index(service).items():
        for snippet in snippets:
            claims[snippet][iri] = service.labels.get(iri, iri)

    # Do not infer replacement from a newer date or a similar title.
    replacements = defaultdict(set)
    for new, old in graph.subject_objects(DCTERMS.replaces):
        replacements[str(old)].add(str(new))
    for old, new in graph.subject_objects(DCTERMS.isReplacedBy):
        replacements[str(old)].add(str(new))

    documents = {}
    for doc in views.documents(service):
        path = (service.root / doc["localPath"]).resolve()
        if not path.is_relative_to(service.root / "corpus") or path.suffix.lower() not in (".pdf", ".html", ".htm"):
            raise ValueError(f"Invalid archive path: {doc['localPath']}")
        doc["observedRecords"] = sorted(str(n) for n in graph.subjects(
            views.A("observedInDocument"), URIRef(doc["iri"])))
        doc["actualSha256"] = _archive(service, path) if doc["exists"] else None
        doc["archiveStatus"] = ("missing" if not doc["exists"] else
                                "unrecorded digest" if not doc["sha256"] else
                                "matches" if doc["actualSha256"] == doc["sha256"] else "digest mismatch")
        documents[doc["iri"]] = doc

    excerpts = {}
    for row in views.all_evidence(service):
        iri = row["iri"]
        row.pop("supports")
        row.pop("document")
        row["source"] = views._one(service, URIRef(iri), views.A("extractedFrom"))
        row["claims"] = claims[iri]
        excerpts[iri] = row
    sources = {p.name: _archive(service, p) for p in service.sources}
    if service._stamps != service._current_stamps():
        raise ValueError("Graph changed during scan. Scan again.")
    return {"document": documents, "excerpt": excerpts, "ontology": sources,
            "replacements": {key: sorted(value) for key, value in replacements.items()}}


def _side(snapshot, kind, iri):
    record = snapshot[kind].get(iri)
    if record is None:
        return None
    if kind == "excerpt":
        return {**record, "document": snapshot["document"].get(record["source"])}
    excerpts = [s for s in snapshot["excerpt"].values() if s["source"] == iri]
    return {**record, "excerpts": sorted(s["iri"] for s in excerpts),
            "claims": {key: label for s in excerpts for key, label in s["claims"].items()}}


def _changes(previous, current, number):
    for kind in ("document", "excerpt"):
        before = previous[kind] if previous else {}
        after = current[kind]
        for iri in sorted(before.keys() | after.keys()):
            old, new = before.get(iri), after.get(iri)
            replaces = current["replacements"].get(iri, [])
            prior = previous["replacements"].get(iri, []) if previous else []
            if not previous:
                # Even the initial inventory can reveal missing or altered files.
                if kind != "document" or new["archiveStatus"] == "matches":
                    continue
                change = "archive warning"
            elif set(replaces) - set(prior):
                change = "superseded"
            elif old is None:
                change = "added"
            elif new is None:
                change = "removed"
            elif old != new or prior != replaces:
                change = "changed"
            else:
                continue
            left = _side(previous, kind, iri) if previous else None
            right = _side(current, kind, iri)
            fields = sorted(k for k in (old or {}).keys() | (new or {}).keys()
                            if (old or {}).get(k) != (new or {}).get(k))
            if prior != replaces:
                fields.append("replacedBy")
            yield {"id": f"{number}/{kind}/{iri}", "scan": number, "kind": kind,
                   "change": change, "iri": iri, "fields": fields,
                   "before": left, "after": right, "priorReplacements": prior,
                   "replacedBy": replaces, "state": "pending", "history": []}


def _read(service):
    path = service.root / STORE / "history.json"
    if not path.exists():
        return {"scans": [], "events": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _queue(data):
    items = {}
    scans = []
    previous = None
    for number, scan in enumerate(data["scans"], 1):
        snapshot = scan["snapshot"]
        scans.append({"at": scan["at"], "ontology": snapshot["ontology"],
                      "documents": len(snapshot["document"]), "excerpts": len(snapshot["excerpt"])})
        for item in _changes(previous, snapshot, number):
            items[item["id"]] = item
        previous = snapshot
    for event in data["events"]:
        item = items[event["id"]]
        item["history"].append(event)
        item["state"] = event["state"]
    return {"scans": scans, "items": list(reversed(items.values()))}


def queue(service: GraphService):
    return _queue(_read(service))


def update(service: GraphService, payload: dict):
    # Share the Corpus writer lock across threads and Explorer processes.
    with corpus._write_lock(service):
        data = _read(service)
        if payload == {"action": "scan"}:
            snapshot = _capture(service)
            if data["scans"] and snapshot == data["scans"][-1]["snapshot"]:
                return _queue(data)
            data["scans"].append({"at": _now(), "snapshot": snapshot})
        elif payload.get("action") == "decide":
            item = next((row for row in _queue(data)["items"] if row["id"] == payload.get("id")), None)
            if not item or type(payload.get("revision")) is not int or payload["revision"] != len(item["history"]):
                raise ValueError("Unknown or stale decision. Refresh Review and try again.")
            state = payload.get("state")
            if state not in STATES or state == item["state"]:
                raise ValueError("Choose a different review state.")
            data["events"].append({"at": _now(), "id": item["id"], "state": state,
                                   "reviewer": corpus._text(payload.get("reviewer"), "Reviewer", True, 100),
                                   "note": corpus._text(payload.get("note"), "Reason", True, 2000)})
        else:
            raise ValueError("Choose scan or decide.")
        _atomic(service.root / STORE / "history.json", json.dumps(data, sort_keys=True).encode())
        return _queue(data)
