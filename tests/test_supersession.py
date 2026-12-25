"""A later text supersedes an earlier one in part: named by title in the later
text's `## Supersedes`, kept by the index, shown wherever the earlier is."""

import pytest

import noesis.config
from noesis.cli import main
from noesis.library import build_index, lookup_term, read_file
from noesis.supersession import parse_lines
from noesis.transcript import append_assistant_reply, parse_transcript

NAGEL = "\n# On Nagel\n2025-03-01\n\nConsciousness consists in direct causal access.\n"
NAGEL_CHAT = "\n# On Nagel\n2025-03-01\n\n## Prompt\n\nAccess.\n\n## Claude\n\nYes.\n"
VEHICLE = "\n# The Vehicle\n2025-06-01\n\nThe vehicle is in cognition.\n"
SUPERSEDES = "\n## Supersedes\n\n| *On Nagel*\n"
LETTER = "\n# What the Model Points At\n2026-12-20\n\nA letter.\n"
LETTER_CHAT = "\n# What the Model Points At\n2026-12-20\n\n## Prompt\n\nDraft it.\n\n## Claude\n\nDrafted.\n"
LATER = "2026-12-20-what-the-model-points-at"


def _index(lib):
    build_index(lib, summarize=lambda content, wc, role: ("s", ["access"]))


@pytest.fixture
def library(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    for year in ("2025", "2026"):
        (lib / year).mkdir(parents=True)
    (lib / "2025" / "2025-03-01-on-nagel.document.md").write_text(NAGEL)
    (lib / "2025" / "2025-03-01-on-nagel.chat.md").write_text(NAGEL_CHAT)
    (lib / "2025" / "2025-06-01-the-vehicle.document.md").write_text(VEHICLE)
    (lib / "2026" / f"{LATER}.document.md").write_text(LETTER + SUPERSEDES + "\n## Related\n\n| *On Nagel*\n")
    monkeypatch.setattr(noesis.config, "DEFAULT_CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.setenv("NOESIS_LIBRARY", str(lib))
    monkeypatch.chdir(lib / "2026")
    return lib


def test_a_supersession_names_a_text_by_its_title_alone():
    titles, errors = parse_lines("| *On Nagel*\n\n| *On Nagel* — the vehicle\nOn Nagel\n")
    assert titles == ["On Nagel"]
    assert [n for n, _ in errors] == [3, 4]


def test_reading_a_superseded_text_names_the_later_and_lets_the_rest_stand(library):
    _index(library)
    text = read_file(library, "On Nagel").text
    head, _, _ = text.partition("Consciousness consists")
    assert "SUPERSEDED IN PART" in head and "still stand" in head and "in its light" in head
    assert f"*What the Model Points At* (2026-12-20), {LATER}.document.md," in head
    # The mark is on the stem: the chat the earlier document was written in carries it.
    assert "SUPERSEDED IN PART" in read_file(library, "2025-03-01-on-nagel.chat.md").text
    assert "SUPERSEDED" not in read_file(library, "The Vehicle").text
    assert "SUPERSEDED" not in read_file(library, "What the Model Points At").text


def test_a_mark_takes_effect_when_the_later_text_is_indexed(library):
    assert "SUPERSEDED" not in read_file(library, "On Nagel").text
    _index(library)
    assert "SUPERSEDED" in read_file(library, "On Nagel").text


def test_a_chats_declaration_is_its_documents_too(library):
    letter = library / "2026" / f"{LATER}.document.md"
    letter.write_text(LETTER)
    (library / "2026" / f"{LATER}.chat.md").write_text(LETTER_CHAT + SUPERSEDES)
    _index(library)
    assert f"{LATER}.document.md" in read_file(library, "On Nagel").text


def test_manifest_shows_each_mark_both_ways_and_index_beside_the_earlier(library):
    _index(library)
    manifest = (library / "MANIFEST.md").read_text()
    # Each entry by its header: its path, then its title. The path alone is now
    # also in the other's mark.
    nagel = manifest[manifest.index("2025-03-01-on-nagel.document.md\nOn Nagel -"):].split("---")[0]
    letter = manifest[manifest.index(f"{LATER}.document.md\nWhat the Model Points At -"):].split("---")[0]
    assert f"  Superseded by:\n    2026/{LATER}.document.md — What the Model Points At\n" in nagel
    assert "  Supersedes:\n    2025/2025-03-01-on-nagel.document.md — On Nagel\n" in letter
    assert "Superseded" not in manifest[manifest.index("the-vehicle"):].split("---")[0]
    # Before the terms and summary, which it says how to read.
    assert nagel.index("Superseded by") < nagel.index("access") < nagel.index("  s\n")
    assert letter.index("Supersedes") < letter.index("access")
    assert "in part" not in manifest
    index = (library / "INDEX.md").read_text()
    # The document's line as every other's, the mark on its own line under it.
    assert ("  2025/2025-03-01-on-nagel.document.md — On Nagel\n"
            f"    superseded by 2026/{LATER}.document.md — What the Model Points At\n") in index
    assert "The Vehicle\n" in index


def test_lookup_term_carries_the_mark(library):
    _index(library)
    found = lookup_term(library, "access")
    nagel = found[found.index("On Nagel"):].split("\n    2")[0]
    assert f"      Superseded by:\n        2026/{LATER}.document.md — What the Model Points At\n" in nagel
    assert nagel.index("Superseded by") < nagel.index("      s\n")


def test_validate_holds_a_supersession_to_the_library(library, capsys, monkeypatch):
    assert main(["validate", f"{LATER}.document.md"]) == 0
    letter = library / "2026" / f"{LATER}.document.md"
    letter.write_text(LETTER + SUPERSEDES.replace("On Nagel", "On Kant"))
    assert main(["validate", letter.name]) == 1
    assert "title not found in library: 'On Kant'" in capsys.readouterr().out
    # Only an earlier text is superseded.
    vehicle = library / "2025" / "2025-06-01-the-vehicle.document.md"
    vehicle.write_text(VEHICLE + SUPERSEDES.replace("On Nagel", "What the Model Points At"))
    monkeypatch.chdir(library / "2025")
    assert main(["validate", vehicle.name]) == 1
    assert "only an earlier one is superseded" in capsys.readouterr().out


def test_a_chats_supersedes_is_a_final_section_not_a_speaker(library, capsys, monkeypatch):
    text = NAGEL_CHAT.replace("2025-03-01", "2025-09-01").replace("On Nagel", "Later") + "\n## Prompt\n\nAgain.\n" \
        + SUPERSEDES + "\n## Related\n\n| *On Nagel*\n"
    transcript = parse_transcript(text)
    assert [t.speaker for t in transcript.turns] == ["Prompt", "Claude", "Prompt"] and transcript.pending
    replied = append_assistant_reply(text, "Done.")
    assert replied.index("## Claude\n\nDone.") < replied.index("## Supersedes")
    path = library / "2025" / "2025-09-01-later.chat.md"
    path.write_text(text)
    monkeypatch.chdir(library / "2025")
    assert main(["validate", path.name]) == 0
    path.write_text(text.replace(SUPERSEDES, "") + SUPERSEDES)            # after Related
    assert main(["validate", path.name]) == 1
    assert "'## Supersedes' must appear just before '## Related'" in capsys.readouterr().out


def test_entries_indexed_before_supersession_are_back_filled_without_the_model(library):
    import json
    import os
    import time
    for path in library.rglob("*.md"):     # older than the index, which keeps its time to the second
        os.utime(path, (time.time() - 60, time.time() - 60))
    _index(library)
    state = library / ".noesis" / "manifest.json"
    data = json.loads(state.read_text())
    for entry in data["entries"]:
        del entry["supersedes"]
    state.write_text(json.dumps(data))
    build_index(library, summarize=lambda *_: pytest.fail("summarized again"))
    assert "SUPERSEDED IN PART" in read_file(library, "On Nagel").text


def test_a_superseded_text_is_related_without_being_listed_twice(library):
    from noesis.library import load_entries
    vehicle = library / "2025" / "2025-06-01-the-vehicle.document.md"
    vehicle.write_text(VEHICLE + SUPERSEDES)                               # Supersedes alone
    _index(library)
    entries = {e.rel_path: e for e in load_entries(library)}
    assert entries["2025/2025-06-01-the-vehicle.document.md"].related == ("| *On Nagel*",)
    # The letter has it under both, and it counts once.
    assert entries[f"2026/{LATER}.document.md"].related == ("| *On Nagel*",)
    assert entries["2025/2025-03-01-on-nagel.document.md"].inbound_count == 2
    related = (library / "RELATED.md").read_text()
    assert "-> 2025/2025-03-01-on-nagel.document.md — On Nagel" in related.split("\n2025/2025-06-01-the-vehicle")[1]
