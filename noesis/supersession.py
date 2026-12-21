"""Supersession: a later text of the library supersedes an earlier one in part.

It is the author who has changed, not the texts. A later text that takes up
what an earlier one said states the position now, wherever it bears on the
earlier one, even where the two do not contradict word for word: it may draw
a distinction the earlier one ran together, and the earlier one is then read
in its light. What the later text does not touch still stands. Which points
moved is left to the reader, a model: the mark names texts, not points.

A later chat or document names the texts it supersedes in a `## Supersedes`
section, the first of its final sections (before Notes, Related and
References), one `| *Title*` a line, as `## Related` is written. A document
and the chat it was written in are one record: either one's section is
both's, and a mark on either falls on both (it is on the stem).

`noesis index` keeps each entry's titles in `.noesis/manifest.json`
(`DocEntry.supersedes`), and from them shows each mark both ways in
MANIFEST.md and beside each superseded document in INDEX.md; read_file,
lookup_term, the summaries `reply` preloads and list_documents read it there.
"""

import re
from pathlib import Path

HEADING = "Supersedes"
LINE_FORM = "'| *Title of the earlier text*'"

_LINE_RE = re.compile(r"^\| \*([^*]+)\*$")
_SECTION_RE = re.compile(rf"^## {HEADING}[ \t]*$(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-")


def parse_lines(text: str) -> tuple[list[str], list[tuple[int, str]]]:
    """([title], [(line number, error)]) of a `## Supersedes` section's body."""
    titles, errors = [], []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        match = _LINE_RE.match(stripped)
        if match:
            titles.append(match.group(1).strip())
        else:
            errors.append((number, f"expected {LINE_FORM}: {stripped!r}"))
    return titles, errors


def section(text: str) -> str | None:
    """The body of a text's `## Supersedes` section, or None."""
    match = _SECTION_RE.search(text)
    return match.group(1) if match else None


def titles_in(text: str) -> tuple[str, ...]:
    """The titles a text's `## Supersedes` names."""
    body = section(text)
    return tuple(parse_lines(body)[0]) if body is not None else ()


def stem_of(rel_path: str) -> str:
    """A file's stem, with its directory: what a mark is on."""
    path = Path(rel_path)
    return (path.parent / path.name.split(".", 1)[0]).as_posix()


def date_of(rel_path: str) -> str:
    match = _DATE_RE.match(Path(rel_path).name)
    return match.group(1) if match else ""


def marks(entries) -> tuple[dict[str, list], dict[str, list]]:
    """({stem: the later entries superseding it, newest first},
    {rel_path: the entries it supersedes, newest first}), from the index's
    entries; a title not among them, or naming its own stem or a later text,
    is passed over (validate says so)."""
    from noesis.library import resolve_title_among
    titles = {e.rel_path: e.title for e in entries}
    by_path = {e.rel_path: e for e in entries}
    later_of: dict[str, list] = {}
    earlier_of: dict[str, list] = {}
    for entry in entries:
        for title in entry.supersedes or ():
            older = resolve_title_among(titles, title)
            if (older is None or stem_of(older) == stem_of(entry.rel_path)
                    or date_of(older) > date_of(entry.rel_path)):
                continue
            later = later_of.setdefault(stem_of(older), [])
            if entry not in later:
                later.append(entry)
            earlier = earlier_of.setdefault(entry.rel_path, [])
            if by_path[older] not in earlier:
                earlier.append(by_path[older])
    for found in (*later_of.values(), *earlier_of.values()):
        found.sort(key=lambda e: e.rel_path.rsplit("/", 1)[-1], reverse=True)
    return later_of, earlier_of


def named(entry) -> str:
    """*Title* (date), as a mark names a text."""
    date = date_of(entry.rel_path)
    return f"*{entry.title}*" + (f" ({date})" if date else "")


def notice(later: list) -> str:
    """What a reader is told before a superseded text."""
    texts = " and ".join(f"{named(e)}, {Path(e.rel_path).name}," for e in later)
    return (f"SUPERSEDED IN PART. The position stated here has since moved: {texts} "
            "supersedes this text in part. Wherever the later text bears on a claim made here, the "
            "later text states the position, even where the two do not contradict word for word: it "
            "may draw a distinction this text ran together, and this text is then read in its light. "
            "Read the later text before attributing a view from this one. Insights here that the "
            "later text does not touch still stand.")


def listed(entry) -> str:
    """A text as the listings name it, `path — Title`, the date in its path.
    Every supersession is partial, so they say "superseded by", never "in
    part": the notice and the instructions say what it means."""
    return f"{entry.rel_path} — {entry.title}"


def listing(label: str, entries: list, indent: str) -> list[str]:
    """`label:`, then a text to a line, as MANIFEST.md, lookup_term and the
    preloaded summaries show a mark."""
    return [f"{indent}{label}:"] + [f"{indent}  {listed(e)}" for e in entries]


def check_text(library_path: Path | None, rel_path: str, text: str) -> list[str]:
    """What is wrong with a chat's or document's `## Supersedes`: a line out of
    form, a title not in the library, the text's own stem, or a later text."""
    body = section(text)
    if body is None:
        return []
    titles, errors = parse_lines(body)
    messages = [f"## {HEADING}: {error}" for _, error in errors]
    if library_path is None:
        return messages
    from noesis.library import library_titles, resolve_title_among
    known = library_titles(library_path)
    for title in titles:
        older = resolve_title_among(known, title)
        if older is None:
            messages.append(f"## {HEADING}: title not found in library: {title!r}")
        elif stem_of(older) == stem_of(rel_path):
            messages.append(f"## {HEADING}: a text does not supersede itself: {title!r}")
        elif date_of(older) > date_of(rel_path):
            messages.append(f"## {HEADING}: {title!r} is later than this text; only an earlier one is superseded")
    return messages
