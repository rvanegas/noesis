# A later text supersedes an earlier one in part, by title

2026-12-20, from a letter (*What the Model Points At*) that had to explain by
hand which earlier claims no longer held: until then a reader had only the
standing advice to prefer more recent documents, and nothing said which
earlier text a later one had moved past.

**It is the author who has changed, not the texts.** A later chat or document
names the earlier texts it supersedes in a `## Supersedes` section, first of
the final sections, one `| *Title*` a line (`supersession.py`). Supersession
is rarely replacement: some point is reversed or refined, often without a
contradiction to point at, as when the later text draws a distinction the
earlier ran together (consciousness as non-conceptual representation, and
knowledge of it). So the notice says the later text states the position
wherever it bears on the earlier, the earlier is read in its light, and what
it does not touch stands. Why the heading stays *Supersedes*: *Revises* would
say the earlier text needs edits, and it does not.

**The mark names texts, not points.** A first build required each line to
name the respect in which the earlier text no longer held; dropped, since
what moved is rarely so simple to state and a model reading both can find it.

**Kept by the index, readable in its files.** `index` keeps each entry's
titles in `manifest.json` (`DocEntry.supersedes`, back-filled without the
model), the readers take the reverse from the loaded entries rather than
reading the library, and everything kept there is shown: both ways in
`MANIFEST.md`, beside the earlier document in `INDEX.md`, so a model meeting a
document there knows to read the later one first, or also. A mark takes
effect once the later text is indexed. A hand-kept `SUPERSESSIONS.md`, and
then a generated one, were dropped: the first a second place to say what
the later text says, the second a copy of what `MANIFEST.md` shows.

A document and the chat it was written in are one record: either's section
is both's, and a mark falls on the earlier text's stem, chat and document
alike. The same holds in a channel's library, of many authors: the notice
names no one, and whose the position is comes from what a reader is told of
the library's voices.

**The listings say "superseded by", never "in part"** (2026-12-21): every
supersession is partial, so the words distinguished nothing and only
lengthened the line. What partial means is said where a reader meets the
text, in `read_file`'s notice and the instructions. A mark is a text to a
line, `path — Title` as the generated files name a document: under
*Superseded by* and *Supersedes* in `MANIFEST.md`, before the terms and
summary it qualifies, and in `INDEX.md` on a line under the document's own,
which stays like every other.

**A superseded text counts as related** (2026-12-24): every text a later one
supersedes is related to it, so the two sections overlapped. The index adds
each `## Supersedes` title to the entry's related titles (`_with_superseded`,
in `_finalize`, so cached entries get it too), once by slug if `## Related`
already has it. The sections stay separate: Related is mostly the model's,
told to list what it read in a strict form with no annotation, and
Supersedes is the author's alone and says which way to read a conflict. A
marker on Related lines was the rejected alternative.
