from __future__ import annotations

import datetime
import difflib
import json
import re
import textwrap
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

_WRAP_WIDTH = 100


def _wrap_line(text: str, *, initial_indent: str, subsequent_indent: str) -> str:
    """Wrap a long single-line entry (summary, term list) to _WRAP_WIDTH columns."""
    return textwrap.fill(
        text,
        width=_WRAP_WIDTH,
        initial_indent=initial_indent,
        subsequent_indent=subsequent_indent,
        break_long_words=False,
        break_on_hyphens=False,
    )


# The library's own files. noesis/web/app.js copies the settings and
# GENERATED_FILENAMES to tell the user's files from noesis's: change one, change
# both.
MANIFEST_FILENAME = "MANIFEST.md"
INDEX_FILENAME = "INDEX.md"
KEYS_FILENAME = "KEYS.md"
SYSTEM_PROMPT_FILENAME = "SYSTEM_PROMPT.md"
REFERENCES_FILENAME = "REFERENCES.md"
RELATED_FILENAME = "RELATED.md"
REVIEW_FILENAME = "REVIEW.md"
FINAL_ASSESSMENT_FILENAME = "FINAL_ASSESSMENT.md"
AFTERWORD_FILENAME = "AFTERWORD.md"
INTRODUCTION_FILENAME = "INTRODUCTION.md"
APPENDIX_FILENAME = "APPENDIX.md"
COMPILED_FILENAME = "COMPILED.md"
REVIEWS_FILENAME = "REVIEWS.md"
# The settings a new library starts with, empty: KEYS.md's sections with no
# terms, and nothing to add to the system prompt.
SETTINGS = {
    KEYS_FILENAME: "## Plural\n\n## Alias\n\n## Exclude\n\n## Group\n",
    SYSTEM_PROMPT_FILENAME: "",
}
# Written by index and review, never by hand.
GENERATED_FILENAMES = frozenset({
    MANIFEST_FILENAME, INDEX_FILENAME, REFERENCES_FILENAME, RELATED_FILENAME,
    INTRODUCTION_FILENAME, AFTERWORD_FILENAME, FINAL_ASSESSMENT_FILENAME,
    APPENDIX_FILENAME, COMPILED_FILENAME,
})
from noesis.config import library_state_dir


def _manifest_state_path(library_path: Path) -> Path:
    return library_state_dir(library_path) / "manifest.json"


def _terms_state_path(library_path: Path) -> Path:
    return library_state_dir(library_path) / "index.json"


def _relations_state_path(library_path: Path) -> Path:
    return library_state_dir(library_path) / "relations.json"


def _write(path: Path, text: str) -> None:
    """Write an index file whole or not at all: the MCP tools read the index
    while it is written, at any hour (the server indexes after every change),
    and read a half-written one as empty."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)

_REFS_SECTION_RE = re.compile(r"^## References\s*$", re.MULTILINE)
_RELATED_SECTION_RE = re.compile(r"^## Related\s*$", re.MULTILINE)
_NEXT_H2_RE = re.compile(r"^## ", re.MULTILINE)
_STRUCTURAL_HEADINGS = frozenset({"Supersedes", "References", "Notes", "Related"})

# A dated file names its role: <date>-<slug>.<role>.<ext>. chat, document and
# source are written or added by people (a transcript, their own prose,
# third-party material); argument, analysis and review are written by noesis.
# The index is of the library author's thought: chats and documents. A source
# is someone else's, there only for the documents that cite it.
ROLES = ("chat", "document", "source", "argument", "analysis", "review")
INDEXED_ROLES = frozenset({"chat", "document"})
_DATED_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")


def role_of(name: str) -> str | None:
    parts = name.split(".")
    return parts[-2] if len(parts) >= 3 and parts[-2] in ROLES else None


def lacks_role(name: str) -> bool:
    """A dated file whose name does not say what it is."""
    return bool(_DATED_NAME_RE.match(name)) and role_of(name) is None and not name.startswith(".")


@dataclass(frozen=True)
class DocEntry:
    rel_path: str
    title: str
    word_count: int
    summary: str
    terms: tuple[str, ...] = field(default_factory=tuple)
    indexed_at: float = 0.0  # Unix timestamp; used for cache invalidation
    refs: tuple[str, ...] | None = None      # None = not yet extracted
    related: tuple[str, ...] | None = None   # None = not yet extracted
    inbound_count: int = 0                   # number of other docs listing this in ## Related
    chat: str | None = None                  # the chat a document was written in, indexed with it
    supersedes: tuple[str, ...] | None = None  # titles its ## Supersedes names (supersession.py); None = not yet extracted


def _extract_title(content: str, fallback: str) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return fallback


def _fallback_summary(content: str) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped
    return ""


def _word_count(content: str) -> int:
    return len(content.split())


def _extract_section(content: str, section_re: re.Pattern) -> tuple[str, ...]:
    m = section_re.search(content)
    if not m:
        return ()
    start = m.end()
    next_h = _NEXT_H2_RE.search(content, start)
    section = content[start: next_h.start() if next_h else len(content)]
    return tuple(line.strip() for line in section.splitlines() if line.strip())


def _extract_refs(content: str) -> tuple[str, ...]:
    lines = _extract_section(content, _REFS_SECTION_RE)
    return tuple(line[2:] if line.startswith("| ") else line for line in lines)


def _extract_related(content: str) -> tuple[str, ...]:
    return _extract_section(content, _RELATED_SECTION_RE)


def extract_voice_sections(
    content: str,
    user_names: tuple[str, ...],
    llm_names: tuple[str, ...],
) -> dict[str, list[str]]:
    """Split a library transcript into sections labelled by voice.

    Returns {"user": [...], "llm": [...], "other": [...]}.
    Structural headings (References, Notes, Related) are excluded.
    """
    from noesis.transcript import HEADING_RE
    user_set = frozenset(user_names)
    llm_set = frozenset(llm_names)
    sections: dict[str, list[str]] = {"user": [], "llm": [], "other": []}
    matches = list(HEADING_RE.finditer(content))
    for idx, m in enumerate(matches):
        speaker = m.group(2).strip()
        if speaker in _STRUCTURAL_HEADINGS:
            continue
        body_start = m.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
        body = content[body_start:body_end].strip()
        if not body:
            continue
        if speaker in user_set:
            sections["user"].append(body)
        elif speaker in llm_set:
            sections["llm"].append(body)
        else:
            sections["other"].append(body)
    return sections


def summary_target(word_count: int) -> str:
    if word_count < 1_000:   return "2-3 sentences"
    if word_count < 3_000:   return "4-6 sentences"
    if word_count < 6_000:   return "7-10 sentences"
    if word_count < 15_000:  return "11-16 sentences"
    return "17-25 sentences"


def terms_target(word_count: int) -> str:
    if word_count < 1_000:   return "5-8"
    if word_count < 3_000:   return "8-12"
    if word_count < 6_000:   return "12-18"
    if word_count < 15_000:  return "18-25"
    return "25-35"


def _md_escape(text: str) -> str:
    """Escape markdown special characters that would alter rendering in plain text."""
    return re.sub(r'([_*`\[\]\\])', r'\\\1', text)


def _normalize_initials(term: str) -> str:
    """Insert a space after a period that falls between two capital letters: J.L. → J. L."""
    return re.sub(r'(?<=[A-Z])\.(?=[A-Z])', '. ', term)


def write_manifest(library_path: Path, entries: list[DocEntry], timestamp: datetime.datetime) -> None:
    from noesis.supersession import listing, marks, stem_of
    later_of, earlier_of = marks(entries)
    lines = [
        "",
        "# Manifest",
        timestamp.replace(microsecond=0).isoformat(),
        "",
        f"{len(entries)} document(s).",
        "",
    ]
    for e in entries:
        lines.append(_md_escape(e.rel_path))
        ref_str = f" · {e.inbound_count} ref{'s' if e.inbound_count != 1 else ''}" if e.inbound_count else ""
        lines.append(f"{_md_escape(e.title)} - {e.word_count}w{ref_str}")
        lines.append("")
        # Supersession first: it says how to read the terms and summary below.
        if stem_of(e.rel_path) in later_of:
            lines += [_md_escape(line) for line in listing("Superseded by", later_of[stem_of(e.rel_path)], "  ")]
            lines.append("")
        if e.rel_path in earlier_of:
            lines += [_md_escape(line) for line in listing("Supersedes", earlier_of[e.rel_path], "  ")]
            lines.append("")
        if e.terms:
            joined = "; ".join(_md_escape(t) for t in e.terms)
            lines.append(_wrap_line(joined, initial_indent="  ", subsequent_indent="  "))
            lines.append("")
        if e.summary:
            lines.append(_wrap_line(_md_escape(e.summary), initial_indent="  ", subsequent_indent="  "))
        lines.append("")
        lines.append("---")
    _write(library_path / MANIFEST_FILENAME, "\n".join(lines))


def parse_keys_md(library_path: Path) -> tuple[dict[str, str], set[str], set[str]]:
    """Return ({alias: canonical}, canonicals, exclusions) from KEYS.md."""
    keys_path = library_path / KEYS_FILENAME
    if not keys_path.exists():
        return {}, set(), set()
    alias_map: dict[str, str] = {}
    canonicals: set[str] = set()
    exclusions: set[str] = set()
    section = ""
    current = ""
    for line in keys_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("## "):
            section = stripped[3:].strip().lower()
            current = ""
            continue
        if section == "plural":
            if stripped.endswith("s"):
                canonicals.add(stripped)
                alias_map[stripped[:-1]] = stripped
            else:
                canonicals.add(stripped)
                alias_map[stripped + "s"] = stripped
        elif section == "alias":
            if stripped.startswith("- "):
                alias = stripped[2:].strip()
                if current and alias:
                    alias_map[alias] = current
            else:
                current = stripped
                canonicals.add(current)
        elif section == "exclude":
            exclusions.add(stripped)
    return alias_map, canonicals, exclusions


_KEYS_SECTIONS = ("plural", "alias", "exclude", "group")


def check_keys(text: str) -> list[str]:
    """What in KEYS.md parse_keys_md and the Group reader would misread."""
    errors: list[str] = []
    section = None
    parent = ""
    for i, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("# "):
            continue
        if stripped.startswith("## "):
            section = stripped[3:].strip().lower()
            parent = ""
            if section not in _KEYS_SECTIONS:
                errors.append(f"line {i}: unknown section {stripped!r} (expected Plural, Alias, Exclude or Group)")
            continue
        if section is None:
            errors.append(f"line {i}: {stripped!r} is outside any section")
        elif section in ("alias", "group"):
            if stripped.startswith("- "):
                if not parent:
                    errors.append(f"line {i}: {stripped!r} has no term above it to belong to")
            else:
                parent = stripped
        elif section in ("plural", "exclude") and stripped.startswith("- "):
            errors.append(f"line {i}: {stripped!r}: {section.title()} takes bare terms, not bullets")
    return errors


def write_index(library_path: Path, entries: list[DocEntry]) -> list[str]:
    """Write an inverted term→files index as JSON and a markdown mirror.

    Returns a list of warning strings for irrelevant KEYS.md entries.
    """
    alias_map, canonicals, exclusions = parse_keys_md(library_path)

    # Map every lowercase form that should route to a canonical.
    canonical_for: dict[str, str] = {c.lower(): c for c in canonicals}
    for alias, canonical in alias_map.items():
        canonical_for[alias.lower()] = canonical

    # Auto-infer surname aliases: "Kant" → "Kant, Immanuel" when unambiguous.
    surname_to_canonical: dict[str, list[str]] = {}
    for c in canonicals:
        if "," in c:
            surname = c.split(",", 1)[0].strip()
            surname_to_canonical.setdefault(surname.lower(), []).append(c)
    for surname_lower, matches in surname_to_canonical.items():
        if len(matches) == 1 and surname_lower not in canonical_for:
            canonical_for[surname_lower] = matches[0]

    exclusions_lower = {e.lower() for e in exclusions}

    # Collect raw normalized terms to detect irrelevant KEYS.md entries.
    raw_terms: set[str] = set()
    for e in entries:
        for term in e.terms:
            raw_terms.add(_normalize_initials(term).lower())

    inverted: dict[str, list[dict[str, str]]] = {}
    for e in entries:
        for term in e.terms:
            term = _normalize_initials(term)
            if term.lower() in exclusions_lower:
                continue
            key = canonical_for.get(term.lower(), term)
            file_entry = {"rel_path": e.rel_path, "title": e.title}
            bucket = inverted.setdefault(key, [])
            if not any(f["rel_path"] == e.rel_path for f in bucket):
                bucket.append(file_entry)

    # JSON
    _terms_state_path(library_path).parent.mkdir(parents=True, exist_ok=True)
    data = {
        "terms": {t: files for t, files in sorted(inverted.items(), key=lambda x: x[0].casefold())},
    }
    _write(_terms_state_path(library_path), json.dumps(data, indent=2))

    # Markdown mirror
    from noesis.supersession import listed, marks, stem_of
    later_of, _ = marks(entries)
    relations = load_relations(library_path)
    total = len(inverted)
    lines = ["", "# Index", "", f"{total} term(s).", ""]
    referenced = sorted(
        [(e.inbound_count, e.rel_path, e.title) for e in entries if e.inbound_count > 0],
        key=lambda x: (-x[0], x[1]),
    )
    if referenced:
        lines.append("## Most Referenced")
        lines.append("")
        for count, rel_path, title in referenced[:20]:
            lines.append(f"  {count:3d}  {_md_escape(rel_path)} — {_md_escape(title)}")
        lines.append("")
        lines.append("---")
        lines.append("")
    for term in sorted(inverted, key=str.casefold):
        lines.append(_md_escape(term))
        for f in sorted(inverted[term], key=lambda x: x["rel_path"]):
            lines.append(f"  {_md_escape(f['rel_path'])} — {_md_escape(f['title'])}")
            # Under the document's line, which stays like every other.
            lines += [f"    superseded by {_md_escape(listed(e))}" for e in later_of.get(stem_of(f["rel_path"]), [])]
        related = relations.get(term, [])
        if related:
            joined = "; ".join(_md_escape(r) for r in sorted(related, key=str.casefold))
            lines.append(_wrap_line("Related: " + joined, initial_indent="  ", subsequent_indent="    "))
        lines.append("")
        lines.append("---")
    _write(library_path / INDEX_FILENAME, "\n".join(lines))

    # Report irrelevant KEYS.md entries.
    indexed_terms = {t.casefold() for t in inverted}
    warnings: list[str] = []
    for alias, canonical in alias_map.items():
        if (_normalize_initials(alias).lower() not in raw_terms
                and canonical.casefold() not in indexed_terms):
            warnings.append(f"KEYS.md ## Alias: alias '{alias}' not found in any document")
    for excl in exclusions:
        if excl.lower() not in raw_terms:
            warnings.append(f"KEYS.md ## Exclude: '{excl}' not found in any document")
    return warnings


def write_refs(library_path: Path, entries: list[DocEntry]) -> None:
    inverted: dict[str, list[tuple[str, str]]] = {}
    for e in entries:
        for ref in (e.refs or ()):
            bucket = inverted.setdefault(ref, [])
            if not any(p == e.rel_path for p, _ in bucket):
                bucket.append((e.rel_path, e.title))
    lines = ["", "# References", "", f"{len(inverted)} reference(s).", ""]
    for ref in sorted(inverted, key=str.casefold):
        lines.append(ref)
        for rel_path, title in sorted(inverted[ref]):
            lines.append(f"  {_md_escape(rel_path)} — {_md_escape(title)}")
        lines.append("")
        lines.append("---")
    _write(library_path / REFERENCES_FILENAME, "\n".join(lines))


def _parse_indexed_at(value: object) -> float:
    if not value:
        return 0.0
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _entry_to_dict(e: DocEntry) -> dict:
    return {
        "rel_path": e.rel_path,
        "title": e.title,
        "word_count": e.word_count,
        "indexed_at": datetime.datetime.fromtimestamp(e.indexed_at, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if e.indexed_at else None,
        "terms": list(e.terms),
        "summary": e.summary,
        "refs": list(e.refs) if e.refs is not None else None,
        "related": list(e.related) if e.related is not None else None,
        "inbound_count": e.inbound_count,
        "chat": e.chat,
        "supersedes": list(e.supersedes) if e.supersedes is not None else None,
    }


def _entry_from_dict(d: dict) -> DocEntry:
    refs = d.get("refs")
    related = d.get("related")
    supersedes = d.get("supersedes")
    return DocEntry(
        rel_path=d["rel_path"],
        title=d["title"],
        word_count=d.get("word_count", 0),
        summary=d["summary"],
        terms=tuple(d.get("terms", [])),
        indexed_at=_parse_indexed_at(d.get("indexed_at")),
        refs=tuple(refs) if refs is not None else None,
        related=tuple(related) if related is not None else None,
        inbound_count=d.get("inbound_count", 0),
        chat=d.get("chat"),
        supersedes=tuple(supersedes) if supersedes is not None else None,
    )


def _load_state(library_path: Path) -> dict[str, DocEntry]:
    """Return entries_by_path from the JSON state file for library_path."""
    if not _manifest_state_path(library_path).exists():
        return {}
    try:
        data = json.loads(_manifest_state_path(library_path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    entries_by_path: dict[str, DocEntry] = {}
    for item in data.get("entries", []):
        try:
            e = _entry_from_dict(item)
            entries_by_path[e.rel_path] = e
        except (KeyError, TypeError):
            pass
    return entries_by_path


def _save_state(library_path: Path, entries_by_path: dict[str, DocEntry]) -> None:
    _manifest_state_path(library_path).parent.mkdir(parents=True, exist_ok=True)
    data = {
        "entries": [_entry_to_dict(e) for e in entries_by_path.values()],
    }
    _write(_manifest_state_path(library_path), json.dumps(data, indent=2))


def load_entries(library_path: Path) -> list[DocEntry]:
    """Load indexed entries from the JSON state file for the given library."""
    return list(_load_state(library_path).values())


def cooccurrence_relations(library_path: Path, min_count: int = 2) -> dict[str, list[str]]:
    """Return term pairs that co-occur in at least min_count documents."""
    entries = load_entries(library_path)
    from collections import defaultdict
    cooc: dict[tuple[str, str], int] = defaultdict(int)
    for entry in entries:
        terms = list(entry.terms)
        for i in range(len(terms)):
            for j in range(i + 1, len(terms)):
                pair = (min(terms[i], terms[j]), max(terms[i], terms[j]))
                cooc[pair] += 1
    result: dict[str, list[str]] = defaultdict(list)
    for (a, b), count in cooc.items():
        if count >= min_count:
            result[a].append(b)
            result[b].append(a)
    return dict(result)


def load_terms(library_path: Path) -> set[str]:
    """Load the set of term keys from the terms JSON state file."""
    if not _terms_state_path(library_path).exists():
        return set()
    try:
        data = json.loads(_terms_state_path(library_path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return set()
    return set(data.get("terms", {}).keys())


def load_relations(library_path: Path) -> dict[str, list[str]]:
    """Load the relations map from the relations state file."""
    if not _relations_state_path(library_path).exists():
        return {}
    try:
        data = json.loads(_relations_state_path(library_path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data.get("relations", {})


def save_relations(library_path: Path, relations: dict[str, list[str]]) -> None:
    """Write the relations map to the relations state file."""
    _relations_state_path(library_path).parent.mkdir(parents=True, exist_ok=True)
    data = {"relations": relations}
    _write(_relations_state_path(library_path), json.dumps(data, indent=2))


def prune_relations(library_path: Path, removed_terms: set[str]) -> None:
    """Remove deleted terms from the relations map."""
    if not removed_terms or not _relations_state_path(library_path).exists():
        return
    try:
        data = json.loads(_relations_state_path(library_path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return
    relations: dict[str, list[str]] = data.get("relations", {})
    if not relations:
        return
    for term in removed_terms:
        relations.pop(term, None)
    for term in list(relations):
        relations[term] = [r for r in relations[term] if r not in removed_terms]
    data["relations"] = relations
    _write(_relations_state_path(library_path), json.dumps(data, indent=2))


def _sanitize_term(term: str) -> tuple[str, str | None]:
    """Replace ';' and ':' with ','. Returns (cleaned, warning_or_none)."""
    stripped = term.strip()
    cleaned = stripped.replace(";", ",").replace(":", ",").strip()
    if cleaned != stripped:
        return cleaned, f"term sanitized: \"{stripped}\" → \"{cleaned}\""
    return cleaned, None


def _build_slug_index(entries: list[DocEntry]) -> tuple[dict[str, str], list[str]]:
    from noesis.form import slugify
    slug_index: dict[str, str] = {}
    title_index: dict[str, str] = {}
    warnings: list[str] = []
    for e in entries:
        title_key = e.title.casefold()
        if title_key in title_index:
            warnings.append(f"Duplicate title: '{e.title}' in '{title_index[title_key]}' and '{e.rel_path}'")
        else:
            title_index[title_key] = e.rel_path
        slug = slugify(e.title)
        if slug in slug_index:
            warnings.append(f"Title slug collision: '{slug}' matches both '{slug_index[slug]}' and '{e.rel_path}'")
        else:
            slug_index[slug] = e.rel_path
    return slug_index, warnings


def write_related(library_path: Path, entries: list[DocEntry]) -> list[str]:
    from noesis.form import slugify
    slug_index, warnings = _build_slug_index(entries)
    title_by_path = {e.rel_path: e.title for e in entries}

    forward: dict[str, list[str]] = {}
    for e in entries:
        if not e.related:
            continue
        resolved = []
        for title in e.related:
            target = slug_index.get(slugify(title))
            if target is None:
                warnings.append(f"## Related in '{e.rel_path}': '{title}' not found in library")
            else:
                resolved.append(target)
        if resolved:
            forward[e.rel_path] = resolved

    backlinks: dict[str, list[str]] = {}
    for src, targets in forward.items():
        for tgt in targets:
            backlinks.setdefault(tgt, []).append(src)

    all_docs = sorted(set(forward) | set(backlinks))
    total = sum(len(v) for v in forward.values())
    lines = ["", "# Related", "", f"{total} cross-reference(s).", ""]
    for rel_path in all_docs:
        title = title_by_path.get(rel_path, rel_path)
        lines.append(f"{_md_escape(rel_path)} — {_md_escape(title)}")
        for tgt in sorted(forward.get(rel_path, [])):
            lines.append(f"  -> {_md_escape(tgt)} — {_md_escape(title_by_path.get(tgt, tgt))}")
        for src in sorted(backlinks.get(rel_path, [])):
            lines.append(f"  <- {_md_escape(src)} — {_md_escape(title_by_path.get(src, src))}")
        lines.append("")
        lines.append("---")
    _write(library_path / RELATED_FILENAME, "\n".join(lines))
    return warnings


def _compute_backlinks(entries: list[DocEntry]) -> dict[str, int]:
    from noesis.form import slugify
    slug_index = {slugify(e.title): e.rel_path for e in entries}
    counts: dict[str, int] = {}
    for e in entries:
        for title in (e.related or ()):
            target = slug_index.get(slugify(title))
            if target:
                counts[target] = counts.get(target, 0) + 1
    return counts


def _with_superseded(e: DocEntry) -> DocEntry:
    """An entry whose texts it supersedes are among its related: a superseded
    text is always related, so `## Supersedes` need not repeat it under
    `## Related`, and one under both is counted once (by slug)."""
    from noesis.form import slugify
    if not e.supersedes:
        return e
    related = e.related or ()
    have = {slugify(line) for line in related}
    added = tuple(f"| *{t}*" for t in e.supersedes if slugify(t) not in have)
    return replace(e, related=related + added) if added else e


def _finalize(library_path: Path, entries_by_path: dict[str, DocEntry], result: list[DocEntry]) -> list[str]:
    result = [_with_superseded(e) for e in result]
    backlink_counts = _compute_backlinks(result)
    result = [replace(e, inbound_count=backlink_counts.get(e.rel_path, 0)) for e in result]
    entries_by_path = {e.rel_path: e for e in result}
    _save_state(library_path, entries_by_path)
    write_manifest(library_path, result, datetime.datetime.now())
    warnings = write_index(library_path, result)
    write_refs(library_path, result)
    warnings += write_related(library_path, result)
    return warnings


# A document with a chat of its stem was written in it, and the two are one
# record: indexed as one entry, the document's, summarized from both (role
# WRITTEN, the chat after WRITTEN_IN), and read together (read_file). The
# chat is the record of what the user thinks, Claude's replies in it endorsed
# but where a later prompt objects; the document, Claude's distillation of
# it, may misstate them (2026-12-04). WRITTEN_TOGETHER says so to a model.
WRITTEN = "written"
WRITTEN_TOGETHER = (
    "A document with a chat of its stem was written in that chat, and the two are one record, "
    "each read in full. The user keeps in the library what they endorse. The chat is the record of "
    "what they think: Claude's replies in it are endorsed unless a later prompt objects, since each "
    "prompt was written against the replies before it, and the last reply stands for having been "
    "left the last word. The document is Claude's distillation of the chat, endorsed on the whole "
    "but liable to misstate the user; where the two differ, the chat governs.")
WRITTEN_IN = "\n\n[THE CHAT THIS DOCUMENT WAS WRITTEN IN]\n\n"
_MAX_INDEXED = 500_000


def written_in(document: Path) -> Path | None:
    """The chat a document was written in: the chat of its stem, beside it."""
    if role_of(document.name) != "document":
        return None
    chat = document.with_name(document.name.split(".")[0] + ".chat.md")
    return chat if chat.exists() else None


def _written_from(document: Path) -> Path | None:
    """The document a chat wrote, if it wrote one: the document of its stem, beside it."""
    if role_of(document.name) != "chat":
        return None
    doc = document.with_name(document.name.split(".")[0] + ".document.md")
    return doc if doc.exists() else None


def _union(*parts: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(x for part in parts for x in part))


def _citations(content: str, chat_text: str | None) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """A document's refs, related and supersedes, its chat's with them."""
    from noesis.supersession import titles_in
    if chat_text is None:
        return _extract_refs(content), _extract_related(content), titles_in(content)
    return (_union(_extract_refs(content), _extract_refs(chat_text)),
            _union(_extract_related(content), _extract_related(chat_text)),
            _union(titles_in(content), titles_in(chat_text)))


def build_index(
    library_path: Path,
    summarize: Callable[[str, int, str], tuple[str, list[str]]] | None = None,
    on_progress: Callable[[str, str], None] | None = None,
    on_warning: Callable[[str], None] | None = None,
    refs_only: bool = False,
) -> tuple[list[DocEntry], list[str]]:
    """Build or update MANIFEST.md and INDEX.md for library_path.

    summarize(content, word_count, role) -> (summary, terms); a document
    written in a chat is summarized with it, role WRITTEN, the chat after
    WRITTEN_IN in its content, and re-indexed when either changes.
    on_progress(rel_path, status) where status is 'cached' or 'indexed'
    """
    entries_by_path = _load_state(library_path)

    if refs_only:
        result = []
        for rel_path, existing in sorted(entries_by_path.items()):
            md_path = library_path / rel_path
            if not md_path.exists() or role_of(md_path.name) not in INDEXED_ROLES:
                continue
            refs: tuple[str, ...] = ()
            related: tuple[str, ...] = ()
            supersedes: tuple[str, ...] = ()
            if md_path.stat().st_size <= _MAX_INDEXED:
                content = md_path.read_text(encoding="utf-8", errors="replace")
                chat = written_in(md_path) if existing.chat else None
                refs, related, supersedes = _citations(content, chat.read_text(encoding="utf-8", errors="replace") if chat else None)
            updated = replace(existing, refs=refs, related=related, supersedes=supersedes, inbound_count=0)
            result.append(updated)
            entries_by_path[rel_path] = updated
            if on_progress:
                on_progress(rel_path, "cached")
        return result, _finalize(library_path, entries_by_path, result)

    now_ts = datetime.datetime.now().timestamp()
    result = []

    for md_path in sorted(library_path.rglob("*.md")):
        stem = md_path.name.split(".")[0]
        if stem == stem.upper():
            continue
        if re.match(r'^(THEME|REVIEW|ASSESSMENT|REVIEWS)-.+\.md$', md_path.name):
            continue
        if (library_path / "REVISIONS") in md_path.parents:
            continue
        if re.search(r"--\d+\.md$", md_path.name):
            continue
        if role_of(md_path.name) not in INDEXED_ROLES:
            continue
        # A chat that wrote a document is indexed with it (WRITTEN).
        if _written_from(md_path):
            continue
        rel_path = md_path.relative_to(library_path).as_posix()
        chat = written_in(md_path)
        chat_rel = chat.relative_to(library_path).as_posix() if chat else None
        changed = max(md_path.stat().st_mtime, chat.stat().st_mtime if chat else 0)

        existing = entries_by_path.get(rel_path)
        if existing is not None and changed <= existing.indexed_at and existing.chat == chat_rel:
            if existing.refs is not None and existing.related is not None and existing.supersedes is not None:
                result.append(existing)
                if on_progress:
                    on_progress(rel_path, "cached")
                continue
            # Back-fill what entries cached before these fields existed lack.
            content = md_path.read_text(encoding="utf-8", errors="replace")
            refs, related, supersedes = _citations(content, chat.read_text(encoding="utf-8", errors="replace") if chat else None)
            updated = replace(
                existing, inbound_count=0,
                refs=existing.refs if existing.refs is not None else refs,
                related=existing.related if existing.related is not None else related,
                supersedes=existing.supersedes if existing.supersedes is not None else supersedes,
            )
            result.append(updated)
            entries_by_path[rel_path] = updated
            _save_state(library_path, entries_by_path)
            if on_progress:
                on_progress(rel_path, "cached")
            continue

        if md_path.stat().st_size > _MAX_INDEXED:
            if on_progress:
                on_progress(rel_path, "skipped")
            continue

        content = md_path.read_text(encoding="utf-8", errors="replace")
        title = _extract_title(content, md_path.stem)
        wc = _word_count(content)
        chat_text = chat.read_text(encoding="utf-8", errors="replace") if chat else None

        if summarize and chat_text is not None:
            room = max(_MAX_INDEXED - len(content), 0)
            told = chat_text if len(chat_text) <= room else chat_text[:room] + "\n\n[the chat goes on, cut here for length]"
            summary, raw_terms = summarize(content + WRITTEN_IN + told, wc, WRITTEN)
        elif summarize:
            summary, raw_terms = summarize(content, wc, role_of(md_path.name))
        else:
            summary = _fallback_summary(content)
            raw_terms = []

        terms = []
        for t in raw_terms:
            clean, warn = _sanitize_term(t)
            if warn and on_warning:
                on_warning(warn)
            if clean:
                terms.append(clean)

        refs, related, supersedes = _citations(content, chat_text)
        entry = DocEntry(
            rel_path=rel_path, title=title, word_count=wc,
            summary=summary, terms=tuple(terms), indexed_at=now_ts,
            refs=refs, related=related, chat=chat_rel, supersedes=supersedes,
        )
        result.append(entry)
        if entry.summary and entry.terms:
            entries_by_path[rel_path] = entry
            _save_state(library_path, entries_by_path)
        write_manifest(library_path, result, datetime.datetime.now())
        if on_progress:
            on_progress(rel_path, "indexed")

    # Remove entries for files that no longer exist.
    final_by_path = {e.rel_path: e for e in result}
    return result, _finalize(library_path, final_by_path, result)


def render_manifest(entries: list[DocEntry]) -> str:
    lines = ["Available library documents:"]
    for e in entries:
        lines.append(f"{e.rel_path} — {e.title} — {e.word_count}w")
        if e.terms:
            lines.append("  " + "; ".join(e.terms))
        if e.summary:
            lines.append("  " + e.summary)
        lines.append("")
    return "\n".join(lines)


_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")


def _normalize_to_slug(s: str) -> str:
    from noesis.form import slugify
    if s.lower().endswith(".md"):
        s = s[:-3]
    s = _DATE_PREFIX_RE.sub("", s)
    return slugify(s)


def resolve_title(library_path: Path, title: str) -> str | None:
    """Resolve a title, slug (with or without date/extension), or raw Related line to its rel_path."""
    return resolve_title_among({e.rel_path: e.title for e in load_entries(library_path)}, title)


def resolve_title_among(titles: dict[str, str], title: str) -> str | None:
    """As resolve_title, among {rel_path: title}."""
    from noesis.form import slugify
    query = _normalize_to_slug(title)
    for rel_path, doc_title in titles.items():
        if slugify(doc_title) == query or _normalize_to_slug(rel_path) == query:
            return rel_path
    return None


def _chats_and_documents(library_path: Path) -> list[Path]:
    """The library's chats and documents, outside its records and dot directories."""
    return [path for path in sorted(library_path.rglob("*.md"))
            if _indexed_file(path.relative_to(library_path).parts)]


def _indexed_file(parts: tuple[str, ...]) -> bool:
    return (role_of(parts[-1]) in INDEXED_ROLES and parts[-1].endswith(".md")
            and not any(p.startswith(".") for p in parts)
            and not _UNSORTED_DIRS.intersection(parts[:-1]))


def changes_index(rel_path: str) -> bool:
    """Whether a change to the file at rel_path (relative to the library)
    changes its index: a chat's or a document's that the index reads, or
    KEYS.md's, which canonicalizes its terms."""
    parts = tuple(rel_path.split("/"))
    return parts == (KEYS_FILENAME,) or _indexed_file(parts)


def library_titles(library_path: Path) -> dict[str, str]:
    """{rel_path: title} of the library's chats and documents, read from the
    files themselves rather than index state, which a mirror's copy lacks."""
    return {
        path.relative_to(library_path).as_posix():
            _extract_title(path.read_text(encoding="utf-8", errors="replace"), path.stem)
        for path in _chats_and_documents(library_path)
    }


def unindexed_titles(library_path: Path) -> dict[str, str]:
    """{rel_path: title} of the chats and documents the index does not yet
    hold: those changed since it last ran, which the server indexes next."""
    state = _load_state(library_path)
    indexed = set(state) | {e.chat for e in state.values() if e.chat}
    return {
        rel: _extract_title(path.read_text(encoding="utf-8", errors="replace"), path.stem)
        for path in _chats_and_documents(library_path)
        if (rel := path.relative_to(library_path).as_posix()) not in indexed
    }


def books_and_papers(library_path: Path) -> dict[str, str]:
    """{rel_path: title} of the sources read a part at a time, an EPUB or PDF
    each, titled by their slug since nothing indexes them: listed so a reader
    can find one by name, as it cannot a source read whole."""
    found = {}
    for path in sorted(library_path.rglob("*")):
        rel = path.relative_to(library_path).as_posix()
        folders = rel.split("/")[:-1]
        if (path.suffix.lower() not in READ_IN_PARTS or role_of(path.name) != "source"
                or any(part.startswith(".") for part in rel.split("/")) or _UNSORTED_DIRS.intersection(folders)):
            continue
        slug = slug_of(path.name)
        found[rel] = slug[:1].upper() + slug[1:].replace("-", " ") if slug else path.stem
    return found


def document_count(library_path: Path) -> int:
    """How many chats and documents the library holds."""
    return len(_chats_and_documents(library_path))


def lookup_term(library_path: Path, term: str, exclude: str | None = None) -> str:
    """Look up a canonical index term; return matching docs and related terms."""
    if not _terms_state_path(library_path).exists():
        return f"Term not found: '{term}'"
    try:
        data = json.loads(_terms_state_path(library_path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return f"Term not found: '{term}'"
    term_map = data.get("terms", {})
    alias_map, _, _ = parse_keys_md(library_path)
    resolved = alias_map.get(term) or alias_map.get(term.casefold())
    if resolved is not None:
        term = resolved
    key = next((k for k in term_map if k.casefold() == term.casefold()), None)
    if key is None:
        all_terms = list(term_map.keys())
        folded_to_orig = {t.casefold(): t for t in all_terms}
        suggestions = difflib.get_close_matches(term.casefold(), folded_to_orig.keys(), n=5, cutoff=0.5)
        msg = f"Term not found: '{term}'."
        if suggestions:
            msg += " Similar index terms: " + "; ".join(folded_to_orig[s] for s in suggestions)
        return msg
    entries = _load_state(library_path)
    from noesis.supersession import listing, marks, stem_of
    marked, _ = marks(list(entries.values()))
    lines = [key]
    # Most-referenced documents first; rel_path breaks ties deterministically.
    docs = sorted(term_map[key], key=lambda x: (-entries[x["rel_path"]].inbound_count if x["rel_path"] in entries else 0, x["rel_path"]))
    if exclude:
        docs = [d for d in docs if d["rel_path"] != exclude]
    if docs:
        lines.append("  Documents:")
        for d in docs:
            entry = entries.get(d["rel_path"])
            if entry:
                lines.append(f"    {entry.rel_path} — {entry.title} — {entry.word_count}w")
                if stem_of(entry.rel_path) in marked:
                    lines += listing("Superseded by", marked[stem_of(entry.rel_path)], "      ")
                if entry.summary:
                    lines.append(f"      {entry.summary}")
                if entry.chat:
                    lines.append(f"      Written in {Path(entry.chat).name}, whose prompts are the user's own words.")
            else:
                lines.append(f"    {d['rel_path']} — {d['title']}")
    relations = load_relations(library_path)
    related = relations.get(key, [])
    if related:
        lines.append("  Related: " + "; ".join(sorted(related, key=str.casefold)))
    return "\n".join(lines)


def _get_summary(library_path: Path, rel_path: str, exclude: str | None = None) -> str:
    """Return the summary block for a document by relative path (used for pre-loading related docs)."""
    if exclude and rel_path == exclude:
        return f"'{rel_path}' is the document currently being replied to and is not available."
    entries = _load_state(library_path)
    entry = entries.get(rel_path)
    if entry is None:
        return f"No summary found for '{rel_path}'"
    ref_str = f" · {entry.inbound_count} ref{'s' if entry.inbound_count != 1 else ''}" if entry.inbound_count else ""
    lines = [f"{entry.rel_path} — {entry.title} — {entry.word_count}w{ref_str}"]
    from noesis.supersession import listing, marks, stem_of
    later = marks(list(entries.values()))[0].get(stem_of(rel_path))
    if later:
        lines += listing("Superseded by", later, "  ")
    if entry.terms:
        lines.append("  " + "; ".join(entry.terms))
    if entry.summary:
        lines.append("  " + entry.summary)
    if entry.related:
        related_lines = []
        for title in entry.related:
            rp = resolve_title(library_path, title)
            if rp and rp != exclude:
                related_lines.append(f"    {rp} — {title}")
            elif rp is None:
                related_lines.append(f"    {title}")
        if related_lines:
            lines.append("  Related documents (call read_file on any of these to follow the reference chain):")
            lines.extend(related_lines)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Reading a file by what names it (read_file)
# ---------------------------------------------------------------------------

# Which of a stem's files its stem, slug or title reads: the user's writing
# first, then what it rests on, then what noesis wrote of it. A document
# written in a chat is read with it, whichever of the two is named (_read).
READ_ORDER = ("document", "chat", "source", "argument", "analysis", "review")


def slug_of(name: str) -> str | None:
    """A dated name's slug: the-eleatic-critique of 2026-06-29-the-eleatic-critique.chat.md."""
    return name.split(".")[0][11:] if _DATED_NAME_RE.match(name) else None


def _readable_files(library_path: Path) -> list[Path]:
    """Every file of the library but its backups, state and dotfiles."""
    found = []
    for p in library_path.rglob("*"):
        rel = p.relative_to(library_path)
        if p.is_file() and not any(part.startswith(".") for part in rel.parts) and "REVISIONS" not in rel.parts[:-1]:
            found.append(p)
    return sorted(found)


def _dated_files(library_path: Path) -> list[Path]:
    return [p for p in _readable_files(library_path)
            if slug_of(p.name) and not _UNSORTED_DIRS.intersection(p.relative_to(library_path).parts[:-1])]


def slug_stems(library_path: Path) -> dict[str, set[str]]:
    """Each slug of the library's dated files, with the stems that have it.

    A slug names one stem, its companions sharing it: `check` and `index`
    refuse a library where two dates have one, and `new` and `import` a file
    that would make it so. read_file finds a file by its slug alone.
    """
    stems: dict[str, set[str]] = {}
    for p in _dated_files(library_path):
        stems.setdefault(slug_of(p.name), set()).add(p.name.split(".")[0])
    return stems


def slug_conflicts(library_path: Path) -> dict[str, list[str]]:
    """The slugs more than one stem has, with those stems."""
    return {slug: sorted(stems) for slug, stems in slug_stems(library_path).items() if len(stems) > 1}


class NotFound(LookupError):
    """No file of the library is what a query names."""


_RELATED_LINE_RE = re.compile(r"^\|?\s*\*(.+)\*\s*$")


def find_file(library_path: Path, query: str, exclude: str | None = None) -> tuple[Path, list[Path]]:
    """The file a query names, and its companions: the other files of its stem.

    A query is a file's name, its stem, its slug or its title (a `## Related`
    line too), any directory before it ignored. A name is the file; a stem,
    slug or title is its stem's first file in READ_ORDER. `exclude`, the
    library path of the chat `reply` is answering, is never found.
    """
    from noesis.form import slugify
    excluded = Path(exclude).name if exclude else None
    files = _readable_files(library_path)
    text = query.strip()
    related = _RELATED_LINE_RE.match(text)
    if related:
        text = related.group(1).strip()
    name = text.rsplit("/", 1)[-1]
    if name == excluded:
        raise NotFound(f"{name} is the chat being replied to")
    exact = [p for p in files if p.name == name]
    if exact:
        group = [exact[0]]
    else:
        group = [p for p in files if p.name.split(".")[0] == name]
    if not group:
        slugs = {slugify(text), _normalize_to_slug(name)} - {""}
        group = [p for p in _dated_files(library_path) if slug_of(p.name) in slugs]
    if not group:
        slug = slugify(text)
        stems = {p.name.split(".")[0] for p in _dated_files(library_path) if p.suffix == ".md"
                 and slugify(_extract_title(p.read_text(encoding="utf-8", errors="replace"), "")) == slug}
        group = [p for p in _dated_files(library_path) if p.name.split(".")[0] in stems]
    group = [p for p in group if p.name != excluded]
    if not group:
        raise NotFound(f"no file of the library is named or titled {query!r}")
    stems = sorted({p.name.split(".")[0] for p in group})
    if len(stems) > 1:
        raise NotFound(f"{query!r} names {' and '.join(stems)}; a slug is one stem's (noesis check)")

    def rank(p: Path) -> tuple[int, bool, str]:
        role = role_of(p.name)
        return (READ_ORDER.index(role) if role in READ_ORDER else len(READ_ORDER), p.suffix != ".md", p.name)

    found = min(group, key=rank)
    stem = found.name.split(".")[0]
    companions = sorted((p for p in _dated_files(library_path)
                         if p.name.split(".")[0] == stem and p != found and p.name != excluded),
                        key=rank) if slug_of(found.name) else []
    return found, companions


class NoSuchPart(NotFound):
    """A part a file does not have, or a part of a file not read in parts."""


# Files read a part at a time: a book or a paper is too long to read whole.
READ_IN_PARTS = (".epub", ".pdf")

# The most words an EPUB's part may run before it is split by paragraphs.
MAX_PART_WORDS = 20_000


def _split_by_words(title: str, text: str) -> list[tuple[str, str]]:
    """A part past MAX_PART_WORDS as nearly equal pieces, broken between paragraphs."""
    words = len(text.split())
    if words <= MAX_PART_WORDS:
        return [(title, text)]
    count = -(-words // MAX_PART_WORDS)
    pieces, current, so_far = [], [], 0
    for paragraph in text.split("\n\n"):
        current.append(paragraph)
        so_far += len(paragraph.split())
        if so_far >= words / count and len(pieces) < count - 1:
            pieces.append("\n\n".join(current))
            current, so_far = [], 0
    if current:
        pieces.append("\n\n".join(current))
    return [(f"{title} ({n} of {len(pieces)})", piece) for n, piece in enumerate(pieces, 1)]


@dataclass(frozen=True)
class Reading:
    """What read_file gives a model: text, and for a PDF's part its pages as a PDF."""
    name: str
    text: str
    pdf: bytes | None = None


def _read_in_parts(found: Path, head: list[str], part: int | None, tool: str) -> Reading:
    """An EPUB or PDF: its outline of numbered parts, or the one part asked for.
    read_file gives a PDF's part as its pages, read_text as their text."""
    from noesis.epub import NotAnEpub, epub_parts
    from noesis.pdf_parts import NotAPdf, pdf_pages, pdf_pages_text, pdf_parts
    kind = "an EPUB" if found.suffix.lower() == ".epub" else "a PDF"
    try:
        if kind == "an EPUB":
            texts = [piece for title, text in epub_parts(found) for piece in _split_by_words(title, text)]
            listed = [f"{title} — {len(text.split()):,} words" for title, text in texts]
            text_of = lambda i: texts[i][1]
        else:
            ranges = pdf_parts(found)
            listed = [(f"{title}, " if title else "")
                      + (f"pages {pages.start + 1}–{pages[-1] + 1}" if len(pages) > 1 else f"page {pages.start + 1}")
                      for title, pages in ranges]
            text_of = lambda i: pdf_pages_text(found, ranges[i][1])
        if part is None:
            if not listed:
                return Reading(found.name, "\n".join([*head, f"It is {kind} with no text in it."]))
            return Reading(found.name, "\n".join(head) + "\n\n" + (
                (f"It is {kind} short enough to be one part: call {tool} again with its name and "
                 "part 1. Its one part:\n\n" if len(listed) == 1 else
                 f"It is {kind}, read a part at a time: call {tool} again with its name and a part's "
                 f"number. Its {len(listed)} parts:\n\n") + "\n".join(f"{n}. {line}" for n, line in enumerate(listed, 1))))
        if not 1 <= part <= len(listed):
            raise NoSuchPart(f"{found.name} has parts 1 to {len(listed)}, not {part}" if listed
                             else f"{found.name} has no parts, having no text")
        where = f"Part {part} of {len(listed)}: {listed[part - 1]}."
        if kind == "a PDF" and tool == "read_file":
            return Reading(found.name, "\n".join([*head, where, "Its pages follow, as a PDF."]),
                           pdf=pdf_pages(found, ranges[part - 1][1]))
        text = text_of(part - 1)
    except (NotAnEpub, NotAPdf):
        return Reading(found.name, "\n".join([*head, f"It is {kind} that could not be read."]))
    if not text:
        return Reading(found.name, "\n".join([*head, where, "It has no text layer, a scan perhaps; read_file gives its pages."]))
    return Reading(found.name, "\n".join([*head, where]) + "\n\n" + text)


def _read(library_path: Path, query: str, exclude: str | None, voiced: Callable[[str, str], str],
          part: int | None, tool: str) -> Reading:
    found, companions = find_file(library_path, query, exclude)
    from noesis.supersession import marks, notice, stem_of
    later = marks(load_entries(library_path))[0].get(stem_of(found.relative_to(library_path).as_posix()))
    warning = "\n" + notice(later) if later else ""
    # A document and the chat it was written in are read together, the
    # document first, but the chat `reply` is answering, which is never read.
    document = _written_from(found) or (found if role_of(found.name) == "document" else None)
    chat = written_in(document) if document else None
    if chat is not None and exclude is not None and chat.name == Path(exclude).name:
        chat = None
    if chat is not None:
        companions = [p for p in companions if p not in (document, chat)]
        head = [f"{document.name}, the document, and after it {chat.name}, the chat it was written in. "
                + WRITTEN_TOGETHER]
        if companions:
            head.append("Their companions, each read by its name: "
                        + ", ".join(f"{p.name} ({role_of(p.name) or 'file'})" for p in companions) + ".")
        return Reading(document.name, "\n".join(head) + warning + "\n\n"
                       + voiced(document.name, document.read_text(encoding="utf-8", errors="replace"))
                       + f"\n\n[{chat.name}, THE CHAT THE DOCUMENT WAS WRITTEN IN]\n\n"
                       + voiced(chat.name, chat.read_text(encoding="utf-8", errors="replace")))
    role = role_of(found.name)
    head = [f"{found.name}" + (f", the {role}" if role else "")
            + (": third-party material, not the user's writing; cite it under '## References' as '| Surname, First (year) *Title*'"
               if role == "source" else "") + "."]
    if companions:
        head.append("Its companions, each read by its name: "
                    + ", ".join(f"{p.name} ({role_of(p.name) or 'file'})" for p in companions) + ".")
    if warning:
        head.append(warning.lstrip("\n"))
    if found.suffix.lower() in READ_IN_PARTS:
        return _read_in_parts(found, head, part, tool)
    if part is not None:
        raise NoSuchPart(f"{found.name} is read whole; only an EPUB or PDF is read in parts")
    try:
        text = found.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return Reading(found.name, "\n".join([*head, f"It is not text (a {found.suffix} file); it can be linked from a chat, not read here."]))
    return Reading(found.name, "\n".join(head) + "\n\n" + voiced(found.name, text))


def read_file(library_path: Path, query: str, exclude: str | None = None,
              voiced: Callable[[str, str], str] = lambda name, text: text, part: int | None = None) -> Reading:
    """A file as find_file finds it, for a model: after a line naming it and one
    naming its companions; `voiced` (the MCP server's) may add to a chat's
    text. An EPUB or PDF is read in parts: without `part` its outline, with
    one that part, a PDF's as its pages (Reading.pdf), which a model sees as
    printed, figures, tables and scans with them."""
    return _read(library_path, query, exclude, voiced, part, "read_file")


def read_text(library_path: Path, query: str, exclude: str | None = None,
              voiced: Callable[[str, str], str] = lambda name, text: text, part: int | None = None) -> str:
    """A file as read_file reads it, but all text: a PDF's part as its text
    layer, for what reads it aloud (The Floor) and cannot take a PDF."""
    return _read(library_path, query, exclude, voiced, part, "read_text").text


def search_library(index: list[DocEntry], query: str) -> list[DocEntry]:
    tokens = set(re.findall(r"\w+", query.lower()))
    if not tokens:
        return []
    scored: list[tuple[int, DocEntry]] = []
    for entry in index:
        haystack = " ".join([entry.rel_path, entry.title, entry.summary, " ".join(entry.terms)]).lower()
        score = sum(1 for t in tokens if t in haystack)
        if score:
            scored.append((score, entry))
    scored.sort(key=lambda x: -x[0])
    return [e for _, e in scored[:5]]


# How the model is to use the library tools: in reply's system prompt, and
# in the MCP server's instructions (SERVER.md, Phase 5).
LIBRARY_TOOLS_PROMPT = (
    "You have access to the Personal Library — a collection of the user's own writings. "
    "To find relevant material:\n"
    "1. Call lookup_term with a relevant index term. It returns matching Personal Library documents with summaries and related terms.\n"
    "2. Call read_file when you need a Personal Library document in full, or of any other file of the library: a document's source, argument or analysis. It takes a file's name, stem, slug or title, and says what else shares its stem.\n"
    "Follow the Related terms from each lookup to discover adjacent material, and look up all "
    "plausibly relevant terms before composing your reply. "
    + WRITTEN_TOGETHER + " read_file gives the two together.\n"
    "Documents have dates and views may evolve or be superseded; prefer more recent documents "
    "when there is tension between them, and flag apparent contradictions to the user. "
    "A text marked superseded by a later one (read_file says so before it, lookup_term beside it) is one "
    "whose position has since moved, and always only in part: wherever the later text named bears on its claims, even "
    "without contradicting it word for word, the later text states the position, and the earlier "
    "is read in its light; what the later text does not touch still stands. Read the later text "
    "before attributing a view from the earlier.\n"
    "Only include a Personal Library document in your reply if you have called read_file on it. "
    "Do not insert a horizontal rule before these sections.\n\n"
    "List Personal Library documents under '## Related', one per line, formatted exactly as follows "
    "(the section implies the source; no date, author, or other annotation):\n\n"
    "| *Exact Title*\n"
    "| *Exact Title of Another Document*\n\n"
    "The title MUST be wrapped in a single pair of asterisks — do not omit them.\n\n"
    "List every other work the reply cites (a book, paper, article, encyclopedia entry, or a "
    "source of the library) under '## References', after '## Related', one per line, formatted "
    "exactly as follows: the author surname first, then the year in parentheses, then the work's "
    "title in a single pair of asterisks, and nothing else (no chapter, passage, journal, "
    "translator or URL: a locator belongs in the reply's text):\n\n"
    "| Aristotle (c. 350 BCE) *Metaphysics*\n"
    "| Russell, Bertrand (1911) *Knowledge by Acquaintance and Knowledge by Description*\n"
    "| Schegloff, Emanuel A., Gail Jefferson, Harvey Sacks (1977) *The Preference for Self-Correction in the Organization of Repair in Conversation*\n\n"
    "Additions only: do not repeat works already in the accumulated references. Never leave "
    "citations as bare lines at the end of the reply's text: only a line under the '## References' "
    "heading reaches the library.\n\n"
    "These two sections are required whatever the user's preferences of style or format: a "
    "preference for prose, or against headings and lists, governs the reply's own text, not "
    "them. They are how the conversation's citations reach the library when it is imported."
)

LIBRARY_TOOLS = [
    {
        "name": "lookup_term",
        "description": "Look up an index term and get the matching documents with their summaries, plus related terms to follow up on. Use this to discover relevant prior writing; use read_file when you need the full text of a specific piece.",
        "input_schema": {
            "type": "object",
            "properties": {
                "term": {
                    "type": "string",
                    "description": "A canonical index term (case-insensitive).",
                }
            },
            "required": ["term"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a file of the library in full, with the names of its companions (the files sharing its stem). A stem, slug or title reads its document, else its chat, source, argument, analysis or review, in that order; a document and the chat it was written in are read together, whichever is named, the chat the record of what the user thinks. An EPUB or PDF is read a part at a time: without a part, its outline of numbered parts; a PDF's part comes as its pages.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "The file's name, its stem (2026-06-29-the-eleatic-critique), its slug (the-eleatic-critique) or its title; a directory before it is ignored.",
                },
                "part": {
                    "type": "integer",
                    "description": "For an EPUB or PDF only: the number of the part to read, as its outline gives it.",
                },
            },
            "required": ["name"],
        },
    },
]


# ---------------------------------------------------------------------------
# Layout: a dated file lives in the year directory its name gives
# ---------------------------------------------------------------------------

_YEAR_PREFIX_RE = re.compile(r"^(\d{4})-\d{2}-\d{2}-")
# noesis's records, kept apart by what they are, not by date: backups and
# assessments. noesis/web/app.js copies them (RECORDS): change one, change both.
RECORD_DIRS = frozenset({"REVISIONS", "ASSESSMENTS"})
_UNSORTED_DIRS = RECORD_DIRS | {".noesis"}


def misplaced(library_path: Path, path: Path) -> Path | None:
    """Where a dated file in the library belongs, if not where it is.

    Names are unique across the library, so the directory carries nothing a
    name does not: `2026-06-29-the-eleatic-critique.md` lives in `2026/`.
    """
    library = library_path.resolve()
    path = path.resolve()
    try:
        rel = path.relative_to(library)
    except ValueError:
        return None
    if _UNSORTED_DIRS.intersection(rel.parts[:-1]):
        return None
    match = _YEAR_PREFIX_RE.match(path.name)
    if not match:
        return None
    expected = library / match.group(1) / path.name
    return None if path == expected else expected


def same_stem_files(path: Path) -> list[Path]:
    """The file and its companions: everything beside it sharing its stem."""
    stem = path.name.split(".")[0]
    return sorted(p for p in path.parent.iterdir() if p.is_file() and p.name.split(".")[0] == stem)


def move_documents(library_path: Path, moves: dict[Path, Path]) -> None:
    """Move files within the library, carrying their index state along.

    The index keys documents by relative path; without this a moved document
    would look new and be summarized again at full model cost.
    """
    library = library_path.resolve()
    rel = {
        old.resolve().relative_to(library).as_posix(): new.resolve().relative_to(library).as_posix()
        for old, new in moves.items()
    }
    for old, new in moves.items():
        if new.exists():
            raise FileExistsError(f"{new} already exists")
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)

    entries = _load_state(library)
    if entries:
        moved = {rel.get(path, path): replace(e, rel_path=rel.get(path, path)) for path, e in entries.items()}
        _save_state(library, moved)

    terms_path = _terms_state_path(library)
    if terms_path.exists():
        data = json.loads(terms_path.read_text(encoding="utf-8"))
        for files in data.get("terms", {}).values():
            for f in files:
                f["rel_path"] = rel.get(f["rel_path"], f["rel_path"])
        _write(terms_path, json.dumps(data, indent=2))
