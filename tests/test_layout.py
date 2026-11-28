import json
from pathlib import Path
from unittest.mock import patch

import pytest

import noesis.config
from noesis.cli import main
from noesis.library import load_entries, lookup_term, misplaced, move_documents

DOC = "\n# Old Roman\n2025-04-25\n\n## Prompt\n\nHello.\n\n## Claude\n\nHi.\n"


@pytest.fixture
def library(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    monkeypatch.setattr(noesis.config, "DEFAULT_CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.setenv("NOESIS_LIBRARY", str(lib))
    return lib


def test_misplaced(library):
    assert misplaced(library, library / "2025" / "_private" / "2025-04-25-x.md") == library.resolve() / "2025" / "2025-04-25-x.md"
    assert misplaced(library, library / "2025-04-25-x.md") == library.resolve() / "2025" / "2025-04-25-x.md"
    assert misplaced(library, library / "2025" / "2025-04-25-x.md") is None
    assert misplaced(library, library / "KEYS.md") is None
    assert misplaced(library, library / "REVISIONS" / "2025-04-25-x--1.md") is None
    assert misplaced(library, library / "ASSESSMENTS" / "ASSESSMENT-2026-06-17.md") is None


def test_move_carries_index_state(library):
    old = library / "2025" / "mmaa" / "2025-04-25-x.md"
    old.parent.mkdir(parents=True)
    old.write_text(DOC)
    state = library / ".noesis"
    state.mkdir()
    entry = {"rel_path": "2025/mmaa/2025-04-25-x.md", "title": "Old Roman", "word_count": 2, "summary": "S.", "terms": ["Rome"]}
    (state / "manifest.json").write_text(json.dumps({"entries": [entry]}))
    (state / "index.json").write_text(json.dumps({"terms": {"Rome": [{"rel_path": entry["rel_path"], "title": "Old Roman"}]}}))
    new = library / "2025" / "2025-04-25-x.md"
    move_documents(library, {old: new})
    assert new.exists() and not old.exists()
    assert [e.rel_path for e in load_entries(library.resolve())] == ["2025/2025-04-25-x.md"]
    assert "2025/2025-04-25-x.md" in lookup_term(library.resolve(), "Rome")


def test_check_reports_a_misplaced_file(library, monkeypatch, capsys):
    path = library / "2025" / "_private" / "2025-04-25-x.chat.md"
    path.parent.mkdir(parents=True)
    path.write_text(DOC)
    monkeypatch.chdir(path.parent)
    assert main(["check", path.name]) == 1
    assert "belongs in 2025/" in capsys.readouterr().out


def test_fix_moves_the_file_and_its_companions(library, monkeypatch):
    here = library / "2025" / "_private"
    here.mkdir(parents=True)
    (here / "2025-04-25-x.chat.md").write_text(DOC)
    (here / "2025-04-25-x.document.md").write_text("\n# Old Roman\n2025-04-25\n\nText.\n")
    (here / "2025-04-25-x.pdf").write_bytes(b"%PDF")
    (here / "2025-04-25-other.md").write_text(DOC)
    monkeypatch.chdir(here)
    with patch("builtins.input", return_value="y"):
        main(["fix", "2025-04-25-x.chat.md"])
    assert sorted(p.name for p in (library / "2025").iterdir() if p.is_file()) == [
        "2025-04-25-x.chat.md", "2025-04-25-x.document.md", "2025-04-25-x.pdf",
    ]
    assert [p.name for p in here.iterdir()] == ["2025-04-25-other.md"]


def test_fix_yes_applies_and_moves_without_asking(library, monkeypatch):
    here = library / "2025" / "_private"
    here.mkdir(parents=True)
    (here / "2025-04-25-x.chat.md").write_text(DOC.replace("\n\n## ", "\n## ", 1))
    monkeypatch.chdir(here)
    with patch("builtins.input", side_effect=AssertionError("asked")):
        main(["fix", "--yes", "2025-04-25-x.chat.md"])
    moved = library / "2025" / "2025-04-25-x.chat.md"
    assert moved.read_text() == DOC
    assert not (here / "2025-04-25-x.chat.md").exists()


def test_validate_runs_inside_a_library(library, monkeypatch, capsys):
    path = library / "2025" / "2025-04-25-old-roman.chat.md"
    path.parent.mkdir(parents=True)
    path.write_text(DOC)
    monkeypatch.chdir(path.parent)
    assert main(["validate", path.name]) == 0
    assert "Error" not in capsys.readouterr().out


def test_role_of():
    from noesis.library import lacks_role, role_of
    assert role_of("2026-10-19-parfit2011.source.pdf") == "source"
    assert role_of("2026-06-29-the-eleatic-critique.chat.md") == "chat"
    assert role_of("2026-06-29-the-eleatic-critique.chat.pdf") == "chat"
    assert role_of("2026-06-29-the-eleatic-critique.md") is None
    assert lacks_role("2026-06-29-the-eleatic-critique.md")
    assert not lacks_role("KEYS.md")
    assert not lacks_role("2026-06-29-x.review.md")


def test_check_wants_a_role(library, monkeypatch, capsys):
    path = library / "2025" / "2025-04-25-old-roman.md"
    path.parent.mkdir(parents=True)
    path.write_text(DOC)
    monkeypatch.chdir(path.parent)
    assert main(["check", path.name]) == 1
    assert "does not name its role" in capsys.readouterr().out


def test_index_refuses_a_library_with_unnamed_roles(library, capsys):
    (library / "2025").mkdir()
    (library / "2025" / "2025-04-25-old-roman.md").write_text(DOC)
    assert main(["index", "--refs-only-all"]) == 1
    assert "without a role" in capsys.readouterr().out


def test_voice_by_role():
    from noesis.cmd_index import _annotate_voice
    assert "user's own writing" in _annotate_voice("text", "document", ("Prompt",), ("Claude",))
    chat = _annotate_voice("\n# T\n\n## Prompt\n\nQ\n\n## Claude\n\nA\n", "chat", ("Prompt",), ("Claude",))
    assert "[VOICE: user]" in chat and "[VOICE: llm" in chat


def test_voice_in_a_channel_names_each_member_and_nobody_is_the_user():
    from noesis.cmd_index import _annotate_voice
    from noesis.config import Speaker
    channel = (Speaker("ann", "Ann Example", ("Ann Example", "Ann")), Speaker("bob", "Bob", ("Bob",)))
    assert "Claude's account of the channel members' thoughts" in _annotate_voice(
        "text", "document", ("Prompt",), ("Claude",), channel)
    chat = _annotate_voice("\n# T\n\n## Ann\n\nQ\n\n## Bob\n\nR\n\n## Claude\n\nA\n\n## Dee\n\nS\n",
                           "chat", ("Prompt",), ("Claude",), channel)
    assert "## Ann\n\n[VOICE: member — Ann Example]" in chat and "## Bob\n\n[VOICE: member — Bob]" in chat
    assert "[VOICE: user]" not in chat and "## Dee\n\n[VOICE: third-party]" in chat


def test_index_takes_a_sessions_document_not_its_chat(tmp_path):
    from noesis.library import build_index
    (tmp_path / "2026").mkdir()
    (tmp_path / "2026" / "2026-06-30-x.chat.md").write_text(DOC)
    (tmp_path / "2026" / "2026-06-30-x.document.md").write_text("\n# X\n2026-06-30\n\nProse.\n")
    (tmp_path / "2026" / "2026-07-01-y.chat.md").write_text(DOC)
    entries, _ = build_index(tmp_path, summarize=lambda content, wc, role: ("s", ["t"]))
    assert sorted(e.rel_path for e in entries) == ["2026/2026-06-30-x.document.md", "2026/2026-07-01-y.chat.md"]


def _pair(root):
    (root / "2026").mkdir(exist_ok=True)
    chat = root / "2026" / "2026-06-30-x.chat.md"
    doc = root / "2026" / "2026-06-30-x.document.md"
    chat.write_text("\n# X\n2026-06-30\n\n## Prompt\n\nMy words.\n\n## Claude\n\nDrafted.\n\n## Related\n\n| *Y*\n")
    doc.write_text("\n# X\n2026-06-30\n\nProse.\n")
    return chat, doc


def test_index_summarizes_a_document_with_the_chat_it_was_written_in(tmp_path):
    from noesis.library import WRITTEN, WRITTEN_IN, build_index, unindexed_titles
    _pair(tmp_path)
    seen = []
    entries, _ = build_index(tmp_path, summarize=lambda content, wc, role: (seen.append((content, role)), ("s", ["t"]))[1])
    [(content, role)] = seen
    assert role == WRITTEN
    document, _, chat = content.partition(WRITTEN_IN)
    assert "Prose." in document and "My words." in chat
    [entry] = entries
    assert entry.chat == "2026/2026-06-30-x.chat.md" and entry.related == ("| *Y*",)
    assert unindexed_titles(tmp_path) == {}
    assert "Written in 2026-06-30-x.chat.md" in lookup_term(tmp_path, "t")


def test_a_change_to_the_chat_alone_indexes_its_document_again(tmp_path):
    import os
    import time
    from noesis.library import build_index
    chat, doc = _pair(tmp_path)
    old = time.time() - 10
    for p in (chat, doc):
        os.utime(p, (old, old))
    calls = []
    summarize = lambda content, wc, role: (calls.append(role), ("s", ["t"]))[1]
    build_index(tmp_path, summarize=summarize)
    build_index(tmp_path, summarize=summarize)
    assert len(calls) == 1
    chat.write_text(chat.read_text() + "\n## Prompt\n\nMore.\n")
    build_index(tmp_path, summarize=summarize)
    assert len(calls) == 2


def test_a_document_indexed_without_its_chat_is_indexed_again_once(tmp_path):
    import os
    import time
    from noesis.library import build_index
    chat, doc = _pair(tmp_path)
    old = time.time() - 10
    for p in (chat, doc):
        os.utime(p, (old, old))
    chat.rename(chat.with_suffix(".hidden"))
    calls = []
    summarize = lambda content, wc, role: (calls.append(role), ("s", ["t"]))[1]
    build_index(tmp_path, summarize=summarize)
    chat.with_suffix(".hidden").rename(chat)
    os.utime(chat, (old, old))
    build_index(tmp_path, summarize=summarize)
    build_index(tmp_path, summarize=summarize)
    assert calls == ["document", "written"]


def test_voice_of_a_document_written_in_a_chat():
    from noesis.cmd_index import _annotate_voice
    from noesis.library import WRITTEN, WRITTEN_IN
    text = _annotate_voice("Prose." + WRITTEN_IN + "\n# T\n\n## Prompt\n\nQ\n\n## Claude\n\nA\n",
                           WRITTEN, ("Prompt",), ("Claude",))
    assert text.startswith("[VOICE: the text the user settled on, which Claude may have drafted")
    assert "own writing" not in text
    assert "## Prompt\n\n[VOICE: user]" in text.split(WRITTEN_IN)[1]


def test_index_leaves_sources_out(tmp_path):
    from noesis.library import build_index
    (tmp_path / "2026").mkdir()
    (tmp_path / "2026" / "2026-06-30-x.document.md").write_text("\n# X\n2026-06-30\n\nProse.\n")
    (tmp_path / "2026" / "2026-06-30-parfit2011.source.md").write_text("\n# Parfit\n2026-06-30\n\nTheirs.\n")
    entries, _ = build_index(tmp_path, summarize=lambda content, wc, role: ("s", ["t"]))
    assert [e.rel_path for e in entries] == ["2026/2026-06-30-x.document.md"]


def test_a_source_indexed_before_drops_out(tmp_path):
    from noesis.library import build_index, load_entries
    (tmp_path / "2026").mkdir()
    (tmp_path / "2026" / "2026-06-30-x.document.md").write_text("\n# X\n2026-06-30\n\nProse.\n")
    source = tmp_path / "2026" / "2026-06-30-parfit2011.source.md"
    source.write_text("\n# Parfit\n2026-06-30\n\nTheirs.\n")
    import noesis.library as library
    roles = library.INDEXED_ROLES
    library.INDEXED_ROLES = roles | {"source"}  # as indexed before sources left the index
    try:
        build_index(tmp_path, summarize=lambda content, wc, role: ("s", ["t"]))
    finally:
        library.INDEXED_ROLES = roles
    assert len(load_entries(tmp_path)) == 2
    for refs_only in (True, False):
        entries, _ = build_index(tmp_path, summarize=lambda content, wc, role: ("s", ["t"]), refs_only=refs_only)
        assert [e.rel_path for e in entries] == ["2026/2026-06-30-x.document.md"]
        assert [e.rel_path for e in load_entries(tmp_path)] == ["2026/2026-06-30-x.document.md"]
        assert "Parfit" not in (tmp_path / "MANIFEST.md").read_text()


def test_abbreviation_and_name_resolve_across_the_library(library, monkeypatch, capsys):
    (library / "2025").mkdir()
    (library / "2026").mkdir()
    (library / "2025" / "2025-04-25-old-roman.chat.md").write_text(DOC)
    (library / "2026" / "2026-01-02-new-roman.document.md").write_text("\n# New Roman\n2026-01-02\n\nText.\n")
    monkeypatch.chdir(library)
    assert main(["check", "old-roman"]) == 0
    assert main(["check", "2025-04-25-old-roman.chat.md"]) == 0
    assert main(["check", "roman"]) == 1
    assert "Ambiguous" in capsys.readouterr().out


def test_new_goes_into_the_year_directory(library, monkeypatch):
    import datetime
    monkeypatch.chdir(library)
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.delenv("NOESIS_EDITOR", raising=False)
    assert main(["new", "Fresh", "Start"]) == 0
    year = datetime.date.today().isoformat()[:4]
    made = list((library / year).glob("*-fresh-start.chat.md"))
    assert len(made) == 1
    assert main(["new", "Fresh", "Start"]) == 1  # taken


# A slug is one stem's, whatever its date (library.slug_stems).

def _two_dates_of_one_slug(library):
    (library / "2025").mkdir()
    (library / "2025" / "2025-04-25-old-roman.chat.md").write_text(DOC)
    (library / "2025" / "2025-05-01-old-roman.source.pdf").write_bytes(b"%PDF")


def test_check_refuses_a_slug_another_date_has(library, monkeypatch, capsys):
    _two_dates_of_one_slug(library)
    monkeypatch.chdir(library / "2025")
    assert main(["check", "2025-04-25-old-roman.chat.md"]) == 1
    assert "has the slug of 2025-05-01-old-roman" in capsys.readouterr().out


def test_index_refuses_a_slug_on_two_dates(library, capsys):
    _two_dates_of_one_slug(library)
    assert main(["index", "--refs-only-all"]) == 1
    assert "old-roman: 2025-04-25-old-roman, 2025-05-01-old-roman" in capsys.readouterr().out


def test_new_refuses_a_slug_another_date_has(library, monkeypatch, capsys):
    _two_dates_of_one_slug(library)
    monkeypatch.chdir(library)
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.delenv("NOESIS_EDITOR", raising=False)
    assert main(["new", "Old", "Roman"]) == 1
    assert "the slug 'old-roman' is 2025-04-25-old-roman's" in capsys.readouterr().out
