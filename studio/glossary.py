"""Names, terms and recognition fixes.

Two kinds of entry, both "source → target":
- `term`: how a Japanese name or term is written in the translation (used by the translator and by the checks);
- `asr_fix`: what the recogniser tends to mishear → the correct Japanese (applied to recognised text).

Entries are shared by all projects (kept in the app data folder) or belong to one project; a project entry wins.
The dictionaries of the previous program are imported once so nothing the user built up is lost.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from . import paths
from .store import Project, new_id

_lock = threading.RLock()


def _path() -> Path:
    return paths.app_data() / "glossary.json"


def shared() -> list[dict]:
    with _lock:
        if not _path().is_file():
            seeded = import_legacy(paths.REPO_DIR / "legacy" / "app" / "config")
            _save(seeded)
            return seeded
        try:
            return json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []


def _save(terms: list[dict]) -> None:
    temporary = _path().with_suffix(".tmp")
    temporary.write_text(json.dumps(terms, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(_path())


def put_shared(term: dict) -> dict:
    term = {"id": term.get("id") or new_id(), "source": term["source"].strip(), "target": term["target"].strip(),
            "note": (term.get("note") or "").strip(), "kind": term.get("kind") or "term"}
    with _lock:
        terms = [item for item in shared() if item["id"] != term["id"] and not (item["source"] == term["source"] and item["kind"] == term["kind"])]
        terms.append(term)
        _save(sorted(terms, key=lambda item: (item["kind"], item["source"])))
    return term


def delete_shared(term_id: str) -> None:
    with _lock:
        _save([item for item in shared() if item["id"] != term_id])


def parse_file(path: Path) -> list[dict]:
    """Read a dictionary file: the old glossary JSON, or text with `source<TAB>target[<TAB>note]` per line (// comments)."""
    name, terms = path.name.lower(), []
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".json":
        for source, value in json.loads(text).items():
            if isinstance(value, dict):
                note = "；".join(f"{key}: {item}" for key, item in value.items() if key not in ("default", "possessive") and isinstance(item, str))
                target = str(value.get("default") or "")
            else:
                target, note = str(value), ""
            if source.strip() and target.strip():
                terms.append({"id": new_id(), "source": source.strip(), "target": target.strip(), "note": note, "kind": "term"})
        return terms
    kind = "asr_fix" if "pre" in name else "term"
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("//"):
            continue
        parts = [part.strip() for part in line.split("\t")]
        if len(parts) >= 2 and parts[0] and parts[1]:
            terms.append({"id": new_id(), "source": parts[0], "target": parts[1], "note": parts[2] if len(parts) > 2 else "", "kind": kind})
    return terms


def import_legacy(config_dir: Path) -> list[dict]:
    """The previous program's seeds: translation_glossary.json and dict_gpt.txt are terms, dict_pre.txt fixes recognition."""
    terms: dict[tuple[str, str], dict] = {}
    for name in ("translation_glossary.json", "dict_gpt.txt", "dict_pre.txt"):
        path = config_dir / name
        if path.is_file():
            try:
                for term in parse_file(path):
                    terms.setdefault((term["kind"], term["source"]), term)
            except (OSError, ValueError):
                continue
    return sorted(terms.values(), key=lambda item: (item["kind"], item["source"]))


def effective(project: Project | None) -> list[dict]:
    """Shared entries overlaid with the project's own. Longest source first, so longer names match before their parts."""
    merged = {(term["kind"], term["source"]): {**term, "scope": "shared"} for term in shared()}
    if project is not None:
        for term in project.terms():
            merged[(term["kind"], term["source"])] = {**term, "scope": "project"}
    return sorted(merged.values(), key=lambda item: (-len(item["source"]), item["source"]))


def apply_asr_fixes(text: str, terms: list[dict]) -> str:
    for term in terms:
        if term["kind"] == "asr_fix" and term["source"] in text:
            text = text.replace(term["source"], term["target"])
    return text


def terms_in(text: str, terms: list[dict]) -> list[dict]:
    """Glossary terms that occur in this text, without counting a short term inside a longer matched one."""
    found, covered = [], [False] * len(text)
    for term in terms:
        if term["kind"] != "term":
            continue
        start = text.find(term["source"])
        while start != -1:
            span = range(start, start + len(term["source"]))
            if not any(covered[i] for i in span):
                for i in span:
                    covered[i] = True
                if term not in found:
                    found.append(term)
            start = text.find(term["source"], start + 1)
    return found
