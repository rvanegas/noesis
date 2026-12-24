"""claude.ai's way into a library: an MCP server at /mcp (SERVER.md, Phase 5).

The reading tools `noesis reply` gives the model, on the caller's libraries, for
Claude anywhere a custom connector reaches (claude.ai on the web and the
phone, Claude Desktop, Claude Code). They run in-process on the server's copy
of the library, which is canonical.

Callers authenticate with a bearer token carrying `noesis:read` (bearer.py):
an access token from auth (`auth.twohands.co`), where claude.ai's connector
signs the person in, or a minted noesis token sent as it is (Claude Code).

**Which libraries** (2026-11-01): a grant reaches all of a person's. An
address may narrow a request to some, `/mcp?libraries=<id>,<id>` — The
Floor's per-channel selection, enforced here — and then a search spans every
one open and labels each result. Without it, a person with several names them
in the conversation, and guide and the errors tell Claude to ask. They list
each by its id and by the name the id slugs (2026-11-11, `_named`): a person
calls a library "Philosophy", and a channel's by the channel's name. A
channel's library (The Floor's) is less curated and more ephemeral than a
person's own (2026-12-05, `_own_first`): guide lists their own alone, saying
how many channels' there are, and lists those only with `channels`, which
Claude is to ask for when the user names a channel or The Floor. Without a
library the tools read a person's one library of their own, and refuse one
with several; a channel's id is read when passed.

Nothing here writes. edit_file is `noesis reply`'s alone, and append_turn is
gone: claude.ai edits with its own documents, and a conversation reaches the
library by its export and `noesis import`, which is whole where a turn-by-turn
write depended on Claude remembering to make it, and gathers each turn's
`## Related`/`## References` at the end (transcript.collect_citations).

Files come back as they are, but for a book or paper, read in parts:
read_file gives a PDF's part as its pages, an embedded PDF, since a model
reads figures, tables and scans from the page; read_text gives every part as
text, for The Floor, which reads a document aloud (2026-11-23). A chat
whose headings go beyond Prompt and the model's comes after one line saying
whose voice each heading is: the
library owner's by their display name (members.voices), the
model's, anyone else's. In a channel's library the user is whoever reads,
and each other member is named as one, speaking for themselves (_heard).
Without it a chat of several people says nothing of which of them is the
user.
"""

from __future__ import annotations

import base64
import os
import re
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Annotated

from pydantic import Field

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import BlobResourceContents, ContentBlock, EmbeddedResource, TextContent

from noesis import library as lib
from noesis import members
from noesis import bearer
from noesis.service import LibraryError, library_ids, library_names, library_root
from noesis.supersession import marks, stem_of


INSTRUCTIONS = "\n\n".join([
    "These tools reach the user's noesis library: their own writing (chats, documents, "
    "argument files) and the sources they keep. Files are named "
    "<date>-<slug>.<role>.<ext>, the role one of chat, document, source, argument, "
    "analysis, review; a name is unique across the library, and so is a slug. Nothing in "
    "the library is written from here. The tools:\n"
    "- list_documents: the chats and documents, and the books and papers (an EPUB or PDF "
    "source, marked 'read in parts'), name and title, newest first; with a query, those "
    "matching it. One marked 'not yet indexed' is too new for lookup_term, but read_file reads it.\n"
    "- lookup_term: the documents an index term is on, with their summaries, and related terms to follow.\n"
    "- read_file: a file in full, by its name, stem, slug or title, naming its companions, "
    "the files of its stem. A book or paper comes a part at a time: without a part, its "
    "outline of numbered parts; an EPUB's part as text, a PDF's as its pages, a PDF to "
    "read as printed, figures and tables with them.\n"
    "- read_text: the same as read_file, but all as text, a PDF's part as its text layer "
    "rather than its pages. It is for reading a file aloud, not for you: read with read_file.",
    "A user may keep several libraries. Call guide first: it names them. Then pass library "
    "to every other tool, the id of one the user named in this conversation; if they named "
    "none, ask them which before calling any, and do not call one without it in the meantime: "
    "each refuses.",
    "Read a document in full if you read it at all: all of what read_file returns, never "
    "a part of it, and never a summary or search result in its place. A book or paper, an "
    "EPUB or PDF, is the exception: read its outline, then the parts that bear on the "
    "question, each by its number.",
    lib.LIBRARY_TOOLS_PROMPT,
    "A chat's ## headings name its speakers. A chat with more speakers than Prompt and "
    "a model is read after a 'Voices:' line saying which headings are the user; any "
    "other heading is someone else, however much it sounds like the user.",
])


_TOOLS: list = []


def _tool(fn):
    _TOOLS.append(fn)
    return fn


def build(public: str | None = None) -> MCPServer:
    """A fresh MCP server for one of noesis's names: a streamable-HTTP session manager runs only once."""
    public = public or public_url()
    server = MCPServer(
        name="noesis",
        title="noesis library",
        instructions=INSTRUCTIONS,
        # auth is the authorization server; noesis checks its tokens, and its
        # own minted and confined ones (bearer.py), and names auth in its
        # protected-resource metadata.
        token_verifier=bearer.Verifier(),
        auth=AuthSettings(
            issuer_url=auth_for(public),
            resource_server_url=f"{public}/mcp",
            required_scopes=[bearer.READ],
            validate_token_resource=False,  # bearer.py checks the audience
        ),
    )
    for fn in _TOOLS:
        server.add_tool(fn)
    return server


def public_url() -> str:
    """noesis's own address: NOESIS_PUBLIC_URL."""
    return os.environ.get("NOESIS_PUBLIC_URL", "https://noesis.twohands.co").rstrip("/")


# noesis answers at its old name too during the move to twohands.co, as the
# MCP server a claude.ai connection made there signed up with: its resource
# is that name's /mcp, and its authorization server the auth of the same
# name. NOESIS_ALSO_URLS lists the old names, and NOESIS_AUTH_ALSO_URLS their
# auths, in the same order. COMPATIBILITY: see bearer.py.

def public_urls() -> list[str]:
    """Every name noesis answers at: NOESIS_PUBLIC_URL, then NOESIS_ALSO_URLS."""
    return [public_url(), *(u for u in bearer.urls("NOESIS_ALSO_URLS") if u != public_url())]


def auth_for(public: str) -> str:
    """The auth a name of noesis sends people to: the one of the same place in the lists, else NOESIS_AUTH_URL."""
    also, auths = bearer.urls("NOESIS_ALSO_URLS"), bearer.urls("NOESIS_AUTH_ALSO_URLS")
    if public in also and also.index(public) < len(auths):
        return auths[also.index(public)]
    return bearer.auth_url()


def _netloc(url: str) -> str:
    return url.split("://", 1)[1]


def asked(host: str | None) -> str:
    """The name of noesis a request's Host header asked for, else NOESIS_PUBLIC_URL."""
    for url in public_urls():
        if host and _netloc(url).lower() == host.lower():
            return url
    return public_url()


class _Mount:
    """The ASGI app mounted in noesis serve; forwards to this lifespan's MCP app for the name asked."""

    def __init__(self) -> None:
        self.apps: dict[str, object] = {}

    async def __call__(self, scope, receive, send) -> None:
        if not self.apps:  # not started (or stopped): nothing is here
            from starlette.responses import PlainTextResponse
            await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)
            return
        host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1")
        await self.apps[asked(host)](scope, receive, send)


mcp_app = _Mount()


@asynccontextmanager
async def mcp_lifespan():
    hosts = [_netloc(u) for u in public_urls()]
    async with AsyncExitStack() as stack:
        apps = {}
        for public in public_urls():
            server = build(public)
            apps[public] = server.streamable_http_app(
                streamable_http_path="/mcp",
                stateless_http=True,
                transport_security=TransportSecuritySettings(
                    enable_dns_rebinding_protection=True,
                    allowed_hosts=[*hosts, "127.0.0.1:*", "localhost:*", "testserver"],
                    allowed_origins=["https://claude.ai", "https://claude.com"],
                ),
            )
            await stack.enter_async_context(server.session_manager.run())
        mcp_app.apps = apps
        try:
            yield
        finally:
            mcp_app.apps = {}


# ---------------------------------------------------------------------------
# The caller's library
# ---------------------------------------------------------------------------

def _caller() -> str:
    token = get_access_token()
    if token is None or not token.subject:
        raise ToolError("not authenticated")
    return token.subject


def _open_to(ctx: Context | None) -> list[str]:
    """The caller's libraries this request may read: all of them, or those its
    address names in `?libraries=` (ids, comma-separated) — how The Floor
    passes a channel's selection, so noesis rather than a prompt enforces it.
    A claude.ai connector names none, and its person names them in the
    conversation instead (guide)."""
    ids = library_ids(_caller())
    # A token confined to one library (bearer.confined_token, an application's
    # for Claude) reaches that one whatever the address says.
    from noesis.bearer import LIBRARY_SCOPE
    token = get_access_token()
    confined = {s.removeprefix(LIBRARY_SCOPE) for s in (token.scopes or []) if s.startswith(LIBRARY_SCOPE)}
    if confined:
        ids = [i for i in ids if i in confined]
    request = getattr(ctx.request_context, "request", None) if ctx is not None else None
    raw = request.query_params.get("libraries") if request is not None else None
    if raw is None:
        return ids
    named = {part.strip() for part in raw.split(",") if part.strip()}
    return [i for i in ids if i in named]


def _named(ids: list[str], who: str) -> str:
    """Libraries as the model is told of them: each id, the thing a tool takes,
    and the name its people call it, of which the id is the slug
    (library_names: one's own by the name it was made with, a channel's by
    the channel's)."""
    names = library_names(who) if who != "*" else {}
    return ", ".join(f'{i} ("{names[i]}")' if names.get(i) else i for i in ids) or "none"


def _own_first(ids: list[str]) -> tuple[list[str], list[str]]:
    """A person's libraries apart from the channels' they are in (members.keeper:
    The Floor's, `thefloor/<handle>`), which are less curated and more
    ephemeral: a connector names only their own unless asked (2026-12-05).
    A person in channels alone has those as their own."""
    kept = [i for i in ids if members.keeper(i.split("/", 1)[0]) is not None]
    own = [i for i in ids if i not in kept]
    return (own, kept) if own else (kept, [])


def _unlisted(kept: list[str]) -> str:
    if not kept:
        return ""
    n = f"{len(kept)} channel" + ("s'" if len(kept) > 1 else "'s")
    return (f" They are also in {n} libraries, from The Floor, less curated and more ephemeral "
            "than their own and not listed here: call guide with channels set to true only when the user "
            "names a channel or The Floor, and where a name could be one of their own or a "
            "channel's, take their own.")


def _restricted(ctx: Context | None) -> bool:
    request = getattr(ctx.request_context, "request", None) if ctx is not None else None
    return request is not None and "libraries" in request.query_params


def _roots(library: str | None, ctx: Context | None, many: bool) -> list[tuple[str, Path]]:
    """The libraries a tool reads: the one named, else every one open to this
    request where a search may span several (`many`), else the only one."""
    who = _caller()
    ids = _open_to(ctx)
    if library is not None:
        if library not in ids:
            raise ToolError(f"not a library open to this conversation: {library!r}; "
                            f"open: {_named(ids, who)}")
        ids = [library]
    elif not ids:
        raise ToolError("no library is open to this conversation" if _restricted(ctx)
                        else "this user has no library yet")
    elif not _restricted(ctx):
        # claude.ai: the person chooses, in the conversation, among their own;
        # a channel's is reached by naming it (_own_first).
        own, kept = _own_first(ids)
        if len(own) > 1:
            raise ToolError(f"this user keeps several libraries: {_named(own, who)}. Every noesis "
                            "tool refuses without library. Pass the ones they named in this "
                            "conversation, each as library; if they named none, stop and ask them "
                            "which before calling any noesis tool again." + _unlisted(kept))
        ids = own
    elif len(ids) > 1 and not many:
        raise ToolError(f"name the library: one of {_named(ids, who)} — the one a search gave; "
                        "pass it as library")
    roots = []
    for lib_id in ids:
        user, _, name = lib_id.partition("/")
        try:
            roots.append((lib_id, library_root(user, name, who)))
        except LibraryError as exc:
            raise ToolError(str(exc)) from None
    return roots


def _root(library: str | None, ctx: Context | None = None) -> Path:
    return _roots(library, ctx, many=False)[0][1]


def _heard(owner: str, library: str, reader: str) -> tuple[set[str], set[str]]:
    """The headings that are the reader's own, and those of a channel's other
    members: in a person's library the owner's display name is the user's, and in a
    channel's only the reader's are, each other member being their own voice."""
    from noesis.config import PROMPT_HEADING
    group = members.speakers(owner, library)
    if not group:
        return {PROMPT_HEADING, *members.voices(owner, library)}, set()
    me = next((m for m in group if m.user == reader), None)
    mine = {PROMPT_HEADING, *(me.headings if me else ())}
    return mine, {h for m in group if m is not me for h in m.headings} - mine


def _voiced(root: Path, name: str, text: str, reader: str) -> str:
    """A chat of more than Prompt and a model, after a line saying whose each heading is."""
    from noesis.config import PROMPT_HEADING, load_config
    from noesis.library import _STRUCTURAL_HEADINGS
    from noesis.transcript import HEADING_RE
    if lib.role_of(name) != "chat":
        return text
    speakers = list(dict.fromkeys(
        m.group(2).strip() for m in HEADING_RE.finditer(text) if m.group(2).strip() not in _STRUCTURAL_HEADINGS))
    llm = set(load_config().llm_names)
    if set(speakers) <= {PROMPT_HEADING} | llm:
        return text
    mine, fellows = _heard(root.parent.name, root.name, reader)

    def headings(group: list[str], one: str, many: str) -> str:
        return f"{', '.join(f'## {s}' for s in group)} {one if len(group) == 1 else many}"

    users = [s for s in speakers if s in mine]
    models = [s for s in speakers if s in llm]
    members_ = [s for s in speakers if s in fellows and s not in llm]
    others = [s for s in speakers if s not in mine and s not in llm and s not in fellows]
    parts = [headings(users, "is the user", "are the user") if users else "no heading is the user"]
    if members_:
        parts.append(headings(members_, "is another member of the channel, speaking for themselves",
                              "are other members of the channel, each speaking for themselves"))
    if models:
        parts.append(headings(models, "is a model", "are models"))
    if others:
        parts.append(headings(others, "is someone else", "are other people"))
    return f"Voices: {'; '.join(parts)}.\n" + text


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

# Said on every tool that takes it, since claude.ai reads the tools'
# descriptions and not the server's instructions: a model that searches
# without it is refused, and has been seen to retry without it (2026-12-01).
Library = Annotated[str | None, Field(description=(
    "The library's id, as guide names it (e.g. ann/philosophy). Required when guide says "
    "the user keeps several libraries: pass one the user named in this conversation, and "
    "if they named none, ask them which before calling. Without it the call is "
    "refused, and so is every retry without it."))]

@_tool
def guide(ctx: Context, channels: Annotated[bool, Field(description=(
        "List the channels' libraries too, from The Floor: only when the user names a "
        "channel or The Floor."))] = False) -> str:
    """The user's noesis library: read this once per conversation, before the other
    noesis tools. How the library is organized, which of the user's libraries to
    use, how to find and cite its documents, and which voices in a chat are
    the user's."""
    from noesis.config import PROMPT_HEADING
    who = _caller()
    if who == "*":
        return INSTRUCTIONS
    open_ids = _open_to(ctx)
    if _restricted(ctx):
        which = (f"This conversation may read these libraries: {_named(open_ids, who)}. "
                 "list_documents and lookup_term search all of them and say which each "
                 "result is in; read_file takes that library."
                 if open_ids else "No library is open to this conversation.")
    else:
        own, kept = _own_first(open_ids)
        if len(own) > 1:
            which = (f"This user keeps several libraries: {_named(own, who)}. Use only the ones "
                     "they name in the conversation, passing each as the tools' library; if they "
                     "have named none, ask which before searching.")
        else:
            which = (f"This user's library: {_named(own, who)}, which the tools read when not "
                     "given another." if own else "This user has no library yet.")
        if kept and channels:
            which += (f" They are also in these channels' libraries, from The Floor, less curated "
                      f"and more ephemeral than their own: {_named(kept, who)}. Read one only "
                      "when the user names it, passing it as library; where a name could be one "
                      "of their own or a channel's, take their own.")
        else:
            which += _unlisted(kept)
        open_ids = own + (kept if channels else [])
    if any(library_names(who).get(i) for i in open_ids):
        which += (" A quoted name after a library's id is what its people call it, which is "
                  "how the user may name it; the tools take the id.")
    # One library's voices where only one is open — in a channel's, the
    # caller's and the other members' (_heard) — else the caller's display name.
    if len(open_ids) == 1:
        mine, fellows = _heard(*open_ids[0].split("/", 1), who)
    else:
        mine, fellows = {PROMPT_HEADING, members.display_name(who)}, set()
    names = ", ".join(f"## {n}" for n in (PROMPT_HEADING, *sorted(mine - {PROMPT_HEADING})))
    said = (f"{INSTRUCTIONS}\n\n{which}\n\nIn this user's chats, the sections headed {names} are the "
            "user's own words. ")
    if fellows:
        said += (f"This library is a channel's: the sections headed "
                 f"{', '.join(f'## {n}' for n in sorted(fellows))} are its other members', each "
                 "speaking for themselves, and its documents are Claude's account of what each "
                 "member thinks, naming them. ")
    return said + ("A section under any other name is someone else's, the "
                   "model's or another person's, even where it sounds like the user.")


@_tool
def list_documents(ctx: Context, query: str = "", library: Library = None) -> str:
    """List the library's chats and documents, and its books and papers (an EPUB or PDF
    source): name and title, newest first. With a query, only those whose title,
    summary or index terms match it, best first; a book or paper by its name alone.
    One marked "not yet indexed" was added or changed moments ago: lookup_term does not find it yet, but read_file reads it.
    One marked "read in parts" is a book or paper: read_file gives its outline, then a part by its number.
    One marked "superseded by" a later text is one whose position that text has since moved, in part: read the later one with it.
    Files are named <date>-<slug>.<role>.<ext> (role: chat, document, source, argument, analysis or review; e.g. 2026-06-29-the-eleatic-critique.chat.md), kept in a folder per year, and a name is unique across the library.
    Call guide first if you have not, and pass library: a user with several
    libraries must name the one to search, and if they have not, ask them."""
    roots = _roots(library, ctx, many=True)
    lines = []
    empty = True
    for lib_id, root in roots:
        entries = lib.load_entries(root)
        marked, _ = marks(entries)
        waiting = lib.unindexed_titles(root)
        books = lib.books_and_papers(root)
        empty = empty and not entries and not waiting and not books
        if query:
            entries = lib.search_library(entries, query)
            tokens = set(re.findall(r"\w+", query.lower()))
            waiting = {rel: title for rel, title in waiting.items()
                       if any(t in f"{rel} {title}".lower() for t in tokens)}
            books = {rel: title for rel, title in books.items()
                     if any(t in f"{rel} {title}".lower() for t in tokens)}
        where = f" [{lib_id}]" if len(roots) > 1 else ""

        def mark(rel: str, note: str = "") -> str:
            later = marked.get(stem_of(rel))
            return note + (f" (superseded by {', '.join(Path(e.rel_path).name for e in later)})" if later else "")
        found = [(Path(e.rel_path).name, e.title, mark(e.rel_path)) for e in entries]
        found += [(Path(rel).name, title, mark(rel, " (not yet indexed)")) for rel, title in waiting.items()]
        found += [(Path(rel).name, title, " (read in parts)") for rel, title in books.items()]
        if not query:
            found.sort(key=lambda f: f[0], reverse=True)
        lines += [f"{name} — {title}{note}{where}" for name, title, note in found[:200]]
    if empty:
        return "This library has no chats or documents yet." if len(roots) == 1 \
            else "These libraries have no chats or documents yet."
    return "\n".join(lines) if lines else "No documents found."


@_tool
def lookup_term(ctx: Context, term: str, library: Library = None) -> str:
    """Look up an index term: the documents that carry it, with summaries, and
    related terms to follow. Look up every plausibly relevant term before
    answering; the documents are the user's own writing, or what they settled
    on in a chat with Claude (one 'Written in' a chat), dated, and later ones
    may supersede earlier; one marked "superseded by" names the later
    text, which states the position wherever it bears on the earlier one.
    Call guide first if you have not, and pass library: a user with several
    libraries must name the one to search, and if they have not, ask them."""
    roots = _roots(library, ctx, many=True)
    if len(roots) == 1:
        return lib.lookup_term(roots[0][1], term)
    return "\n\n".join(f"# Library {lib_id}\n\n{lib.lookup_term(root, term)}" for lib_id, root in roots)


@_tool
def read_file(ctx: Context, name: str, library: Library = None,
              part: int | None = None) -> str | list[ContentBlock]:
    """Read any file of the library in full, passing library, the one a search
    gave or the user named: by its name (e.g.
    2026-06-29-the-eleatic-critique.chat.md), its stem
    (2026-06-29-the-eleatic-critique), its slug (the-eleatic-critique) or its
    title, any directory before it ignored. A stem, slug or title reads its
    document, else its chat, source, argument, analysis or review, in that
    order; the result names the companions, the other files of its stem, each
    read by its name. A document and the chat it was written in come
    together, whichever is named, and are one record: the chat is what the
    user thinks, Claude's replies in it endorsed unless a later prompt
    objects and the last reply for being left the last word; the document,
    Claude's distillation of it, may misstate them, and where the two
    differ the chat governs. A source is
    third-party material, not the user's writing. An EPUB or PDF, a book or a paper, is read a part at a time:
    without `part` the result is its outline, its parts numbered with their
    titles and sizes; read the ones the question needs by their numbers. A
    PDF's part comes as its pages, a PDF: read them as printed, figures and
    tables with them. An analysis or review is written by noesis. A chat of
    several people comes after a 'Voices:' line saying which headings are the user.
    Cite a chat or document only after reading it, under a '## Related'
    section, one per line as '| *Exact Title*', and any other work the reply
    cites, a source among them, after it under '## References', one per line
    as '| Surname, First (year) *Title*' and nothing more, never as bare lines
    after the text. Both hold even when the user prefers prose: their
    preferences govern the reply's own text, not these sections."""
    lib_id, root = _roots(library, ctx, many=False)[0]
    try:
        read = lib.read_file(root, name, voiced=lambda found, text: _voiced(root, found, text, _caller()), part=part)
    except lib.NotFound as exc:
        raise ToolError(str(exc)) from None
    if read.pdf is None:
        return read.text
    return [TextContent(type="text", text=read.text),
            EmbeddedResource(type="resource", resource=BlobResourceContents(
                uri=f"noesis://{lib_id}/{read.name}?part={part}",
                mime_type="application/pdf", blob=base64.b64encode(read.pdf).decode("ascii")))]


@_tool
def read_text(ctx: Context, name: str, library: Library = None, part: int | None = None) -> str:
    """For reading a file aloud, not for a model: read_file is how to read.
    The file as read_file finds and outlines it, but all text: a PDF's part
    as its text layer rather than its pages."""
    root = _root(library, ctx)
    try:
        return lib.read_text(root, name, voiced=lambda found, text: _voiced(root, found, text, _caller()), part=part)
    except lib.NotFound as exc:
        raise ToolError(str(exc)) from None
