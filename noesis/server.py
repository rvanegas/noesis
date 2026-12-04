"""noesis's HTTP API, run by `noesis serve` (SERVER.md, Phase 2).

Every route but /healthz and the web client's pages needs a bearer token
(bearer.py): a minted one, which /data/users.toml maps by its SHA-256 to a
user, or to "*" for a service (the nightly index); or an access token from
auth (`auth.twohands.co`, where people sign in) carrying `noesis:api` (the
web client's). One carrying `noesis:import` (The Floor) reaches /import
alone; an application's own token carrying `noesis:keep` makes
it the owner of the libraries it keeps (members.py).
A user reaches only their own libraries,
/data/libraries/<user>/<library>. A library is files to sync and commands to
run:

- GET    /libraries                          the caller's libraries: id, name, users, documents
- POST   /libraries {name}                   a new library of the caller's, its settings empty,
                                             its id the name's slug
- PATCH  /libraries/{user}/{library} {name}  one's own library renamed, its id kept
- GET    /libraries/{user}/{library}/files   {rel_path: sha256}
- GET    …/files/{rel_path}                  the bytes, ETag their sha256, Last-Modified their mtime
- HEAD   …/files/{rel_path}                  the same headers, without the bytes
- PUT    …/files/{rel_path}                  If-None-Match: * creates; If-Match: "<sha>" replaces
- DELETE …/files/{rel_path}                  If-Match: "<sha>"; kept thirty days (deletion.py)
- POST   …/run {argv}                        server-sent events: output, then done
- POST   …/import?filename=…[&only=…&replace=true&document_of=…]   the body is the file; as /run
- POST   …/copy {file, to[, names]}          a chat or document into the caller's own library `to`,
                                             their lines theirs; as /import
- GET    …/voices?file=…                     a chat's speakers, the caller's display name, and
                                             the names spoken under in the library's latest chats
- POST   …/voices {file, names}              If-Match: "<sha>"; the chat's speakers renamed
- GET    /me                                 the caller's account here: plan, spend, storage,
                                             libraries, and the client the token was
                                             issued to (any of auth's tokens for a person;
                                             who they are is auth's own /me)
- DELETE /users/{user}                       auth's alone (scope noesis:erase): the person deleted
                                             their account, and their libraries go (deletion.py)

/run runs `noesis --lib <library> <argv>` in a subprocess from the library root:
file arguments are names, which noesis resolves across the library. Its output
streams as it is written (reply prints tokens without newlines), and the
last event says which files the run changed or deleted. A run knows the
library owner's voice by their display name at auth (members.voices), in
NOESIS_USER_NAMES, whoever starts it: the owner, or the nightly index; a
channel's library has no owner's voice but its members', each their own, in
NOESIS_MEMBERS (members.speakers). One run at a time
per library; while it runs, writes to the library get 409. The run belongs
to the server, not the request: a client that goes away does not cut it short.
A run or write that changes the library's index is followed by an index in
the background, which runs and writes wait for rather than get 409 (_index).

/import is how a conversation from elsewhere enters a library without a
client's own copy of it (a claude.ai export, saveai.net Markdown, any text),
and a PDF or EPUB as a source (nothing else, cmd_import.IMPORTABLE): the upload is kept outside the
library, `noesis import` writes from it into the year directories, and it is
deleted when the run ends.

Dotfiles, and so the index state in .noesis/, are never listed, read or written.

A free account (accounts.py) is held to its limits here: what it may store,
how many libraries, and a run that can spend (SPENDING) is refused once
its allowance is spent (402); any run while free runs fill their slots (503). Every run spends for the
library's owner, named to noesis in NOESIS_ACCOUNT, whose model clients charge it.

/web/ serves noesis's web client (noesis/web/): static files, which sign in at
auth and then call this API like any other client.
"""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from contextlib import asynccontextmanager
from email.utils import formatdate
from pathlib import Path, PurePosixPath

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from mcp.server.auth.provider import AccessToken
from pydantic import BaseModel

from noesis import service
from noesis.service import LibraryError, create_library, library_ids, library_root, lock_for, rename_library

# Written by ts deploy into the package before the image is built, so it is
# baked in with the code it describes. Absent in a checkout, where the answer
# is "dev".
_DEPLOYED = Path(__file__).resolve().parent / "deployed.json"

# Subcommands a client may run. edit, config, sync and serve belong to the
# client's own machine or to the operator. files lists the files uploaded
# with the server's key, which only the server holds.
RUNNABLE = frozenset({
    "check", "validate", "fix", "new", "reply", "index",
    "argue", "analyze", "audit", "export", "pdf", "diff", "review", "files",
})
# Those that call a model (Anthropic or dianoia), and so are refused up front
# once a free account's allowance is spent; import too, which titles The
# Floor's transcripts with the index model. The rest cost nothing and always
# run. A command missing here is still stopped at its first model call, by
# the meter in the run itself (accounts.py), only less plainly.
SPENDING = frozenset({"reply", "index", "argue", "analyze", "audit", "review", "import"})

_runs: set[asyncio.Task] = set()
# Runs for free accounts at once, server-wide: the box is shared (rvanegas-site).
FREE_RUNS = 2
_free_runs: set[asyncio.Task] = set()

# The MCP server (SERVER.md, Phase 5) answers at /mcp, mounted below the
# API's routes; its session manager lives as long as the app.
from noesis.mcp_server import mcp_app, mcp_lifespan


# What was deleted thirty days ago is removed for good (deletion.py), this often.
SWEEP_SECONDS = 6 * 60 * 60


async def _sweep_forever() -> None:
    from noesis import deletion
    while True:
        try:
            if service.data_dir().is_dir():
                for line in await asyncio.to_thread(deletion.sweep):
                    print(f"deletion: {line}", file=sys.stderr)
        except Exception as exc:
            print(f"deletion: the sweep failed: {exc}", file=sys.stderr)
        await asyncio.sleep(SWEEP_SECONDS)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    sweeping = asyncio.create_task(_sweep_forever())
    try:
        async with mcp_lifespan():
            yield
    finally:
        sweeping.cancel()


app = FastAPI(title="noesis", lifespan=_lifespan)


def _deployed() -> dict:
    try:
        return json.loads(_DEPLOYED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"commit": "dev"}


@app.get("/healthz")
def healthz() -> dict:
    """Unauthenticated: it says nothing but which commit is running."""
    return {"ok": True, **_deployed()}


# ---------------------------------------------------------------------------
# Callers and libraries
# ---------------------------------------------------------------------------

def _token(authorization: str | None) -> AccessToken:
    """The bearer token's meaning (bearer.py), or 401."""
    from noesis import bearer
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "a bearer token is required")
    token = bearer.access_token(authorization.removeprefix("Bearer "))
    if token is None or not token.subject:
        raise HTTPException(401, "unknown token")
    return token


def _keeping(token: AccessToken) -> str | None:
    """An application that keeps libraries, signed in by its own token: their owner (members.py)."""
    from noesis import bearer, members
    if bearer.KEEP not in (token.scopes or []):
        return None
    owner = members.keeper_for(token)
    if owner is None:
        raise HTTPException(401, "not an application that keeps libraries here")
    return owner


async def caller(authorization: str | None = Header(default=None)) -> str:
    """The user a bearer token belongs to, "*" for a service, or the owner an
    application that keeps libraries signs in as."""
    from noesis import bearer
    token = _token(authorization)
    if owner := _keeping(token):
        return owner
    if bearer.API not in (token.scopes or []):
        raise HTTPException(401, "this token does not reach noesis's API")
    return token.subject


async def anyone(authorization: str | None = Header(default=None)) -> AccessToken:
    """As caller, but any token of a person's: for what they may read about themselves here."""
    from noesis import bearer
    token = _token(authorization)
    if bearer.KEEP in (token.scopes or []):
        raise HTTPException(401, "an application's own token is nobody's")
    return token


def library(user: str, library: str, who: str = Depends(caller)) -> Path:
    try:
        return library_root(user, library, who)
    except LibraryError as exc:
        raise HTTPException(exc.status, str(exc)) from None


async def filer(authorization: str | None = Header(default=None)) -> str:
    """As caller, and also a token granted the import scope (bearer.IMPORT)."""
    from noesis import bearer
    token = _token(authorization)
    if owner := _keeping(token):
        return owner
    if not {bearer.API, bearer.IMPORT} & set(token.scopes or []):
        raise HTTPException(401, "this token does not reach noesis's API")
    return token.subject


def filed_library(user: str, library: str, who: str = Depends(filer)) -> Path:
    """As library, for what an importing application may reach: import, and nothing else."""
    try:
        return library_root(user, library, who)
    except LibraryError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@app.get("/libraries")
def libraries(who: str = Depends(caller)) -> dict:
    # Each with what the web client's chooser shows (service.library_details).
    return {"libraries": service.library_details(who)}


class ConsultedLibrary(BaseModel):
    library: str


@app.post("/applications/token")
def consult_token(body: ConsultedLibrary, who: str = Depends(caller)) -> dict:
    """A token for /mcp that reaches one of an application's libraries and
    nothing else, for Claude to consult it with (members.py): The Floor hands
    it to Anthropic's servers at a press of *Ask Claude*."""
    from noesis import bearer, members
    if members.keeper(who) is None:
        raise HTTPException(403, "only an application that keeps libraries")
    try:
        library_root(who, body.library, who)
    except LibraryError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    token, ttl = bearer.confined_token(who, f"{who}/{body.library}")
    return {"access_token": token, "expires_in": ttl}


@app.get("/applications/spending")
def spending(month: str | None = None, who: str = Depends(caller)) -> dict:
    """What each of an application's libraries spent in a month, for it to
    divide among whoever pays in each group (members.py)."""
    from noesis import accounts, members
    if members.keeper(who) is None:
        raise HTTPException(403, "only an application that keeps libraries")
    month = month or accounts.month()
    return {"month": month, "libraries": accounts.spending_under(who, month)}


# Any token of a person's: an application a person connected (The Floor, a
# connector) may say whose library it reaches, which writes nothing. Who they
# are, their address among it, is auth's /me.
@app.get("/me")
def me(token: AccessToken = Depends(anyone)) -> dict:
    from noesis import accounts
    who = token.subject
    free = accounts.is_free(who)
    limits = accounts.limits()
    return {
        "user": who,
        "plan": accounts.plan_of(who),
        "month": accounts.month(),
        "spent_usd": round(accounts.spent(who), 4),
        "allowance_usd": accounts.allowance(who) if free else None,
        "stored_bytes": accounts.stored_bytes(who) if free else None,
        # Which libraries are theirs, so an application can offer a choice of
        # them (The Floor's per-channel toggles); ids as /libraries gives them.
        "libraries": library_ids(who),
        "library_names": service.library_names(who),
        "storage_bytes": limits.storage_bytes if free else None,
        "client": token.client_id,
    }


class NewLibrary(BaseModel):
    name: str


@app.post("/libraries", status_code=201)
def new_library(body: NewLibrary, who: str = Depends(caller)) -> dict:
    try:
        return {"library": create_library(who, body.name)}
    except LibraryError as exc:
        raise HTTPException(exc.status, str(exc)) from None


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree_hashes(root: Path) -> dict[str, str]:
    """{rel_path: sha256} of a library's visible files: no dotfiles, no symlinks."""
    hashes = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts) or path.is_symlink() or not path.is_file():
            continue
        hashes[rel.as_posix()] = _sha256(path)
    return hashes


def _titles(root: Path, rels) -> dict[str, str]:
    """{rel_path: title} of the chats and documents among rels, as their heads
    say: what an import named what it wrote, which a caller cannot tell from
    the file name, a chat's title being a model's."""
    from noesis.library import _extract_title, role_of
    return {rel: _extract_title((root / rel).read_text(encoding="utf-8", errors="replace"), PurePosixPath(rel).stem)
            for rel in rels if role_of(PurePosixPath(rel).name) in ("chat", "document")}


def _file(root: Path, rel_path: str) -> Path:
    """A path within the library, refusing escapes, dotfiles and symlinks."""
    rel = PurePosixPath(rel_path)
    if rel.is_absolute() or not rel.parts or any(p in ("", ".", "..") or p.startswith(".") for p in rel.parts):
        raise HTTPException(400, f"not a library path: {rel_path!r}")
    path = root
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise HTTPException(400, f"a symlink is in the way: {rel_path!r}")
    return path


def _etag(sha256: str) -> str:
    return f'"{sha256}"'


def _unquote(tag: str) -> str:
    return tag.strip().removeprefix("W/").strip('"')


def _owner(root: Path) -> str:
    """The user whose library this is: libraries/<user>/<library>."""
    return root.parent.name


def _metered(root: Path) -> str:
    """Whose meter and limits a library's runs and files count against: its
    owner's, or for an application's group, the library's own (members.py)."""
    from noesis import members
    return members.metered(_owner(root), root.name)


def _storable(root: Path, name: str, size: int, replacing: int = 0, types=None) -> None:
    from noesis import accounts
    why = accounts.storage_refusal(_metered(root), name, size, replacing,
                                   types=types or accounts.FREE_TYPES)
    if why:
        raise HTTPException(413, why)


def _may_run(root: Path, command: str) -> None:
    """A free account's run needs a free slot, and allowance left if it can spend;
    a group's, somebody in it who pays."""
    from noesis import accounts, members
    if command in SPENDING and members.keeper(_owner(root)) is not None:
        found = members.group(_owner(root), root.name)
        if found is None or not found.funded:
            raise HTTPException(402, "nobody in this library's group pays for model use")
    owner = _metered(root)
    if not accounts.is_free(owner):
        return
    if command in SPENDING and (why := accounts.refusal(owner)):
        raise HTTPException(402, why)
    if len(_free_runs) >= FREE_RUNS:
        raise HTTPException(503, "the server is busy with other free accounts' runs; try again in a minute")


def _paying(root: Path, who: str) -> None:
    """In a group's library, a member who does not pay reads and nothing more
    (since 2026-11-10: The Floor's noesis is read-only without Pro): no
    writes, runs, imports or copies out. The owner and services are not members.
    A member auth marks unlimited (accounts.unlimited_users) pays as much as
    one the application says pays."""
    from noesis import accounts, members
    owner = _owner(root)
    if who in (owner, "*") or members.keeper(owner) is None:
        return
    if who.lower() in accounts.unlimited_users():
        return
    found = members.group(owner, root.name)
    if not any(m.user == who and m.pays for m in (found.members if found else ())):
        raise HTTPException(403, "only a member who pays does more than read this library")


async def _claim(root: Path) -> asyncio.Lock:
    """The library's lock, once nothing but the background index holds it: a
    run refuses (409), but the index, which may follow any change, is waited
    for, or it would refuse the next import (The Floor's arrive in bursts)."""
    lock = lock_for(root)
    while lock.locked():
        if (done := _indexing.get(root)) is None:
            raise HTTPException(409, "a run is in progress in this library")
        await done.wait()
    return lock


@asynccontextmanager
async def _writing(root: Path):
    """The library held for a write, which a run cannot start in the middle of."""
    lock = await _claim(root)
    await lock.acquire()
    try:
        yield
    finally:
        lock.release()


def _changed(root: Path, path: Path) -> None:
    """A file written or deleted by a route: its library is indexed again if
    that changes the index."""
    from noesis.library import changes_index
    if changes_index(path.relative_to(root).as_posix()):
        _index_soon(root)


@app.get("/libraries/{user}/{library}/files")
def list_files(root: Path = Depends(library)) -> dict:
    return {"files": tree_hashes(root)}


def _readable(root: Path, rel_path: str) -> Path:
    path = _file(root, rel_path)
    if not path.is_file():
        raise HTTPException(404, "no such file")
    return path


# no-cache: a browser would otherwise reuse a file it read before, which a run
# may since have rewritten, for as long as its Last-Modified suggests.
def _file_headers(path: Path, sha256: str) -> dict:
    return {"ETag": _etag(sha256), "Last-Modified": formatdate(path.stat().st_mtime, usegmt=True),
            "Cache-Control": "no-cache"}


@app.get("/libraries/{user}/{library}/files/{rel_path:path}")
def read_file(rel_path: str, root: Path = Depends(library)) -> Response:
    path = _readable(root, rel_path)
    data = path.read_bytes()
    return Response(data, media_type="application/octet-stream",
                    headers=_file_headers(path, hashlib.sha256(data).hexdigest()))


@app.head("/libraries/{user}/{library}/files/{rel_path:path}")
def file_head(rel_path: str, root: Path = Depends(library)) -> Response:
    path = _readable(root, rel_path)
    return Response(media_type="application/octet-stream",
                    headers={**_file_headers(path, _sha256(path)), "Content-Length": str(path.stat().st_size)})


@app.put("/libraries/{user}/{library}/files/{rel_path:path}")
async def write_file(
    rel_path: str,
    request: Request,
    root: Path = Depends(library),
    who: str = Depends(caller),
    if_match: str | None = Header(default=None),
    if_none_match: str | None = Header(default=None),
) -> Response:
    path = _file(root, rel_path)
    _paying(root, who)
    if if_none_match is not None and if_none_match.strip() != "*":
        raise HTTPException(400, "If-None-Match takes only *")
    if if_none_match is None and if_match is None:
        raise HTTPException(428, 'If-Match: "<sha256>" to replace, If-None-Match: * to create')
    data = await request.body()
    async with _writing(root):
        if if_none_match is not None and path.exists():
            raise HTTPException(412, "the file already exists")
        if if_none_match is None and (not path.is_file() or _sha256(path) != _unquote(if_match)):
            raise HTTPException(412, "the file has changed")
        _storable(root, path.name, len(data), path.stat().st_size if path.is_file() else 0)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.put")
        tmp.write_bytes(data)
        tmp.replace(path)
    _changed(root, path)
    return Response(status_code=200, headers={"ETag": _etag(hashlib.sha256(data).hexdigest())})


@app.delete("/libraries/{user}/{library}/files/{rel_path:path}")
async def delete_file(
    rel_path: str,
    root: Path = Depends(library),
    who: str = Depends(caller),
    if_match: str | None = Header(default=None),
) -> Response:
    path = _file(root, rel_path)
    _paying(root, who)
    if if_match is None:
        raise HTTPException(428, 'If-Match: "<sha256>" is required')
    from noesis import deletion
    async with _writing(root):
        if not path.is_file() or _sha256(path) != _unquote(if_match):
            raise HTTPException(412, "the file has changed")
        deletion.trash(root, path)
    _changed(root, path)
    return Response(status_code=204)


@app.patch("/libraries/{user}/{library}")
def rename(body: NewLibrary, root: Path = Depends(library), who: str = Depends(caller)) -> dict:
    try:
        name = rename_library(root, who, body.name)
    except LibraryError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"library": f"{_owner(root)}/{root.name}", "name": name}


@app.delete("/libraries/{user}/{library}")
async def delete_library(root: Path = Depends(library), who: str = Depends(caller)) -> Response:
    """An application's library, deleted whole by the application (members.py):
    The Floor's, thirty days after its channel was deleted. Nobody else deletes a
    library here — a person's goes by the operator's hand."""
    from noesis import members
    if members.keeper(who) is None or _owner(root) != who:
        raise HTTPException(403, "only the application whose library it is")
    async with _writing(root):
        shutil.rmtree(root)
    return Response(status_code=204)


@app.delete("/users/{user}")
def delete_user(user: str, authorization: str | None = Header(default=None)) -> Response:
    """Auth's word that a person deleted their account (dianoia-auth's departures.py):
    their libraries go, kept thirty days for the operator (deletion.py). 204
    whether or not noesis knew them, so auth may say it again."""
    from noesis import bearer, deletion
    token = _token(authorization)
    if token.client_id != bearer.AUTH_CLIENT or bearer.ERASE not in (token.scopes or []):
        raise HTTPException(403, "only auth says who deleted their account")
    if not service.NAME_RE.match(user):
        raise HTTPException(400, "not a user name")
    deletion.delete_user(user)
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------

class Run(BaseModel):
    argv: list[str]


def _check_run(run: Run) -> None:
    if not run.argv or run.argv[0] not in RUNNABLE:
        raise HTTPException(400, f"runnable subcommands: {', '.join(sorted(RUNNABLE))}")
    if any(a == "--lib" or a.startswith("--lib=") for a in run.argv):
        raise HTTPException(400, "the library is the route's, not an argument")
    if run.argv[0] == "reply" and any(a in ("-W", "--watch") for a in run.argv):
        raise HTTPException(400, "reply --watch belongs to the client")


@app.post("/libraries/{user}/{library}/run")
async def run_command(run: Run, root: Path = Depends(library),
                      who: str = Depends(caller)) -> StreamingResponse:
    _check_run(run)
    _paying(root, who)
    lock = await _claim(root)
    _may_run(root, run.argv[0])
    await lock.acquire()
    return _stream(root, run.argv, lock, who=who)


@app.post("/libraries/{user}/{library}/import")
async def import_file(
    request: Request,
    filename: str,
    only: str | None = None,
    replace: bool = False,
    document_of: str | None = None,
    root: Path = Depends(filed_library),
    who: str = Depends(filer),
) -> StreamingResponse:
    """`noesis import` on an uploaded file, kept outside the library while it runs;
    with document_of, as that chat's document."""
    _paying(root, who)
    if "/" in filename or "\\" in filename or filename.startswith(".") or not filename.strip():
        raise HTTPException(400, f"a file name, not a path: {filename!r}")
    if document_of is not None:
        chat = PurePosixPath(document_of)
        if chat.is_absolute() or ".." in chat.parts or not chat.name.endswith(".chat.md") \
                or not (root / chat).is_file():
            raise HTTPException(404, f"no chat {document_of!r} in this library")
    from noesis.cmd_import import IMPORTABLE
    if Path(filename).suffix.lower() not in IMPORTABLE:
        raise HTTPException(415, f"import takes Markdown or text, claude.ai's export, or a PDF or EPUB ({', '.join(sorted(IMPORTABLE))})")
    options = []
    if only:
        options += ["--only", only]
    if replace:
        options.append("--replace")
    if document_of is not None:
        options += ["--document-of", document_of]
    return await _import(root, filename, request.body, options)


async def _import(root: Path, filename: str, body, options: list[str]) -> StreamingResponse:
    """`noesis import` on `await body()`, staged outside the library while it runs."""
    from noesis.cmd_import import IMPORTABLE
    lock = await _claim(root)
    _may_run(root, "import")
    await lock.acquire()
    try:
        data = await body()
        _storable(root, filename, len(data), types=IMPORTABLE)
        staging = Path(tempfile.mkdtemp(prefix="noesis-import-"))
        upload = staging / filename
        upload.write_bytes(data)
    except BaseException:
        lock.release()
        raise
    return _stream(root, ["import", str(upload), *options], lock,
                   cleanup=lambda: shutil.rmtree(staging, ignore_errors=True))


class Copy(BaseModel):
    file: str
    to: str
    # The chat's headings the caller says are theirs, once asked (409); [] for none.
    names: list[str] | None = None


def _people(text: str) -> list[str]:
    """A chat's speakers but Prompt and the models: the headings whose voice is in question."""
    from noesis.config import PROMPT_HEADING, load_config
    from noesis.library import _STRUCTURAL_HEADINGS
    from noesis.transcript import HEADING_RE
    skip = {PROMPT_HEADING, *_STRUCTURAL_HEADINGS, *load_config().llm_names}
    return list(dict.fromkeys(m.group(2).strip() for m in HEADING_RE.finditer(text)
                              if m.group(2).strip() not in skip))


@app.post("/libraries/{user}/{library}/copy")
async def copy_file(body: Copy, root: Path = Depends(library), who: str = Depends(caller)) -> StreamingResponse:
    """A chat or a document copied into a library of the caller's own, by
    import, as the caller's: since 2026-11-10, for The Floor's channel
    libraries above all (members.py), whose transcripts belong to nobody.

    **The copier's lines become theirs.** A chat is read by its owner's
    display name (members.voices), so the copy renames to it the heading the
    caller goes by in the source: in a group's library, the name the
    application gives them. Where none of the chat's people is the caller by
    either, it asks (409, `speakers`) rather than guessing, and is called
    again with `names`, the ones they chose, or none."""
    from noesis import members
    from noesis.transcript import rename_speakers
    from noesis.library import role_of
    source = _readable(root, body.file)
    if role_of(source.name) not in ("chat", "document"):
        raise HTTPException(400, "only a chat or a document is copied")
    if who == "*" or members.keeper(who) is not None:
        raise HTTPException(400, "only a person copies into a library of their own")
    _paying(root, who)
    try:
        target = library_root(who, body.to, who)
    except LibraryError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    if target == root:
        raise HTTPException(400, "it is already in that library")
    data = source.read_bytes()
    if role_of(source.name) == "chat":
        text = data.decode("utf-8", errors="replace")
        people = _people(text)
        me = await asyncio.to_thread(members.display_name, who)
        group = await asyncio.to_thread(members.speakers, _owner(root), root.name)
        theirs = {h for m in group if m.user == who for h in m.headings}
        known = [h for h in people if h == me or h in theirs]
        if body.names is not None:
            if unknown := [n for n in body.names if n not in people]:
                raise HTTPException(400, f"not a speaker in this chat: {unknown}")
            known = list(dict.fromkeys([*known, *body.names]))
        elif people and not known:
            raise HTTPException(409, {"message": "which of these speakers are you?", "speakers": people})
        if renamed := {h: me for h in known if h != me}:
            data = rename_speakers(text, renamed).encode()

    async def read() -> bytes:
        return data
    return await _import(target, source.name, read, [])


# A heading is a line, and NOESIS_USER_NAMES is comma-separated: any words but those.
SPEAKER_NAME_RE = re.compile(r"^[^\s,](?:[^,\n\r]*[^\s,])?$")
# How many of the library's latest chats a renaming offers the speakers of.
RECENT_CHATS = 20


def _chat(root: Path, rel_path: str) -> Path:
    from noesis.library import role_of
    path = _readable(root, rel_path)
    if role_of(path.name) != "chat":
        raise HTTPException(400, "only a chat has speakers")
    return path


def _recent_speakers(root: Path) -> list[str]:
    """The speakers of the library's latest chats, latest first: those of The
    Floor's segments above all, which arrive as chats under their speakers' names."""
    from noesis.library import role_of
    chats = sorted((p for p in root.rglob("*.chat.md") if role_of(p.name) == "chat"
                    and not any(part.startswith(".") for part in p.relative_to(root).parts)),
                   key=lambda p: p.name, reverse=True)[:RECENT_CHATS]
    return list(dict.fromkeys(h for p in chats for h in _people(p.read_text(errors="replace"))))


@app.get("/libraries/{user}/{library}/voices")
async def voices(file: str, root: Path = Depends(library), who: str = Depends(caller)) -> dict:
    """What renaming a chat's speakers offers (since 2026-11-13): each of its
    speakers, the caller's own name (their display name, under which a chat
    is theirs, members.voices), and the names spoken under lately here."""
    from noesis import members
    if who == "*":
        raise HTTPException(400, "a service speaks in no chats")
    path = _chat(root, file)
    me = await asyncio.to_thread(members.display_name, who)
    recent = await asyncio.to_thread(_recent_speakers, root)
    return {"voices": _people(path.read_text(errors="replace")), "self": me,
            "recent": [h for h in recent if h != me]}


class Voices(BaseModel):
    file: str
    # Each speaker renamed, by its heading now; those left out stay as they are.
    names: dict[str, str]


@app.post("/libraries/{user}/{library}/voices")
async def rename_voices(body: Voices, root: Path = Depends(library), who: str = Depends(caller),
                  if_match: str | None = Header(default=None)) -> Response:
    """A chat's speakers renamed, its lines under each as they were: how a
    person makes a chat's lines theirs, or a guest's someone's."""
    path = _chat(root, body.file)
    _paying(root, who)
    if if_match is None:
        raise HTTPException(428, 'If-Match: "<sha256>" is required')
    async with _writing(root):
        sha = _rename_voices(root, path, body, if_match)
    _changed(root, path)
    return Response(status_code=200, headers={"ETag": _etag(sha)})


def _rename_voices(root: Path, path: Path, body: Voices, if_match: str) -> str:
    from noesis.library import _STRUCTURAL_HEADINGS
    from noesis.transcript import rename_speakers
    if _sha256(path) != _unquote(if_match):
        raise HTTPException(412, "the file has changed")
    text = path.read_text(errors="replace")
    people = _people(text)
    if unknown := [n for n in body.names if n not in people]:
        raise HTTPException(400, f"not a speaker in this chat: {unknown}")
    names = {old: new.strip() for old, new in body.names.items() if new.strip() != old}
    bad = [n for n in names.values() if len(n) > 80 or not SPEAKER_NAME_RE.match(n) or n in _STRUCTURAL_HEADINGS]
    if bad:
        raise HTTPException(400, f"a speaker's name is at most 80 characters, with no comma or line break, "
                                 f"and is not a section's: {bad}")
    data = rename_speakers(text, names).encode()
    _storable(root, path.name, len(data), path.stat().st_size)
    tmp = path.with_name(f".{path.name}.put")
    tmp.write_bytes(data)
    tmp.replace(path)
    return hashlib.sha256(data).hexdigest()


def _stream(root: Path, argv: list[str], lock: asyncio.Lock, cleanup=None,
            who: str | None = None) -> StreamingResponse:
    """Runs noesis in the library, whose lock the caller holds, as server-sent events."""
    events: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(_execute(root, argv, events, lock, cleanup, who))
    _runs.add(task)
    task.add_done_callback(_runs.discard)
    from noesis import accounts
    if accounts.is_free(_metered(root)):
        _free_runs.add(task)
        task.add_done_callback(_free_runs.discard)

    async def stream():
        while (event := await events.get()) is not None:
            kind, payload = event
            yield f"event: {kind}\ndata: {json.dumps(payload)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _execute(root: Path, argv: list[str], events: asyncio.Queue,
                   lock: asyncio.Lock | None, cleanup=None, who: str | None = None) -> None:
    """noesis run in the library, which the caller holds; lock, if given, let go after."""
    from noesis import accounts
    from noesis.library import changes_index
    if argv[0] == "index":
        # What changed before this index is in it.
        _stale.discard(root)
    try:
        before = await asyncio.to_thread(tree_hashes, root)
        # No editor either: a run has nobody at a terminal, and `new` opens what
        # it makes in $EDITOR, which on a machine that has one (a test on the
        # Mac) would open it there.
        env = {k: v for k, v in os.environ.items() if k not in ("NOESIS_LIBRARY", "EDITOR", "NOESIS_EDITOR")}
        # NOESIS_RUN_LOCAL: this noesis is the server's, never a client of it.
        # NOESIS_ACCOUNT: whose allowance the run's model calls spend (accounts.py).
        # NOESIS_USER_NAMES: the owner's headings in a person's chats.
        # NOESIS_MEMBERS: a channel's members, each their own voice (members.speakers).
        # NOESIS_OWNER: a person's library's owner (below).
        # NOESIS_CALLER: who asked for the run, a person, not a service (cmd_export.py).
        from noesis import members
        voices = await asyncio.to_thread(members.voices, _owner(root), root.name)
        speakers = await asyncio.to_thread(members.speakers, _owner(root), root.name)
        # NOESIS_OWNER: a person's library's owner, by their display name at auth,
        # whose stances an argument records (config.people).
        owner = None if speakers else {"user": _owner(root),
                                        "name": await asyncio.to_thread(members.display_name, _owner(root))}
        env.update(NOESIS_USER_NAMES=",".join(voices), PYTHONUNBUFFERED="1", NOESIS_RUN_LOCAL="1",
                   NOESIS_ACCOUNT=_metered(root),
                   NOESIS_MEMBERS=json.dumps([{"user": m.user, "name": m.name, "headings": list(m.headings)}
                                              for m in speakers]),
                   NOESIS_OWNER=json.dumps(owner) if owner else "")
        env.pop("NOESIS_CALLER", None)
        if who and who != "*":
            env["NOESIS_CALLER"] = who
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "noesis", "--lib", str(root), *argv,
            cwd=root, env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while chunk := await process.stdout.read(4096):
            if text := decoder.decode(chunk):
                await events.put(("output", {"text": text}))
        if text := decoder.decode(b"", final=True):
            await events.put(("output", {"text": text}))
        exit_code = await process.wait()
        after = await asyncio.to_thread(tree_hashes, root)
        changed = {rel: sha for rel, sha in after.items() if before.get(rel) != sha}
        done = {"exit_code": exit_code, "changed": changed, "deleted": sorted(before.keys() - after.keys())}
        if argv[0] == "import":
            done["titles"] = await asyncio.to_thread(_titles, root, changed)
        if argv[0] != "index" and any(map(changes_index, [*changed, *done["deleted"]])):
            _index_soon(root)
        await events.put(("done", done))
    except Exception as exc:  # the stream must end, whatever happened
        await events.put(("error", {"message": str(exc)}))
    finally:
        if cleanup is not None:
            cleanup()
        if lock is not None:
            lock.release()
        await events.put(None)


# ---------------------------------------------------------------------------
# The background index (since 2026-11-18)
# ---------------------------------------------------------------------------
# Every change that would change a library's index (library.changes_index)
# marks it stale, and an index follows once the change lets go of the
# library, the changes made meanwhile folded into one more. A run or write
# that finds it waits (_claim). What it is refused (402, a free slot) or
# fails at, ts nightly-index catches.

_stale: set[Path] = set()
_indexers: dict[Path, asyncio.Task] = {}
# The libraries whose lock the background index holds, each with what is set
# when it lets go.
_indexing: dict[Path, asyncio.Event] = {}


def _index_soon(root: Path) -> None:
    _stale.add(root)
    if root not in _indexers:
        _indexers[root] = asyncio.create_task(_index(root))


async def _index(root: Path) -> None:
    try:
        await _index_while_stale(root)
    finally:
        # With no await since the last look at _stale: a change after it
        # finds no indexer here, and starts one.
        _indexers.pop(root, None)


async def _index_while_stale(root: Path) -> None:
    from noesis import accounts
    lock = lock_for(root)
    while root in _stale:
        await lock.acquire()
        _indexing[root] = asyncio.Event()
        try:
            # An index run, or the library deleted, while this one waited.
            if root not in _stale or not root.is_dir():
                _stale.discard(root)
                continue
            _stale.discard(root)
            _may_run(root, "index")
            free = accounts.is_free(_metered(root)) and asyncio.current_task()
            if free:
                _free_runs.add(free)
            events: asyncio.Queue = asyncio.Queue()
            try:
                await _execute(root, ["index"], events, None)
            finally:
                _free_runs.discard(free)
            said = [event for _ in range(events.qsize()) if (event := events.get_nowait())]
            last = said[-1] if said else ("error", {})
            if last[0] != "done" or last[1].get("exit_code"):
                output = "".join(p.get("text", "") for k, p in said if k == "output").strip()
                print(f"index: {root}: {last[1].get('message') or output[-500:]}", file=sys.stderr)
        except HTTPException as exc:
            print(f"index: {root}: {exc.detail}", file=sys.stderr)
        finally:
            lock.release()
            _indexing.pop(root).set()


def run_serve(host: str, port: int) -> int:
    import uvicorn
    uvicorn.run(app, host=host, port=port)
    return 0


# ---------------------------------------------------------------------------
# The web client (noesis/web/): static, signed in at auth
# ---------------------------------------------------------------------------

_WEB = Path(__file__).resolve().parent / "web"
AUTH_PLACEHOLDER = "{{auth}}"
# And Roxana's web app, where an argument already sent opens its discussion.
ROXANA_PLACEHOLDER = "{{roxana}}"
_WEB_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
              ".css": "text/css; charset=utf-8"}
# The page holds a refresh token, so nothing but this origin's own files may
# run in it, and nobody may frame it.
# It signs in at auth, so auth's /token and /revoke are the one other origin
# it may call; index.html names auth for app.js (AUTH_PLACEHOLDER).
_WEB_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; frame-ancestors 'none'; "
                               "base-uri 'none'; form-action 'self'; object-src 'none'; "
                               "connect-src 'self' {auth}",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}


# The bare name is where people arrive (twohands.co links here); the client
# itself stays at /web/, its OAuth redirect, clear of the MCP and OAuth paths
# mounted at the root. Temporary, so / stays free for something else.
@app.get("/", include_in_schema=False)
def root() -> Response:
    return RedirectResponse("/web/", status_code=302)


@app.get("/web")
def web_root() -> Response:
    return RedirectResponse("/web/", status_code=308)


@app.get("/web/{name}")
@app.get("/web/", include_in_schema=False)
def web_file(request: Request, name: str = "index.html") -> Response:
    path = _WEB / name
    if "/" in name or name.startswith(".") or path.suffix not in _WEB_TYPES or not path.is_file():
        raise HTTPException(404, "Not Found")
    # The page signs in at the auth of the name it was loaded from, so a
    # sign-in made at the old name stays there (mcp_server.auth_for).
    from noesis.mcp_server import asked, auth_for
    auth = auth_for(asked(request.headers.get("host")))
    body = path.read_bytes()
    if path.suffix == ".html":
        from noesis.config import load_config
        body = body.replace(AUTH_PLACEHOLDER.encode(), auth.encode())
        body = body.replace(ROXANA_PLACEHOLDER.encode(), (load_config().roxana_web_url or "").encode())
    headers = {**_WEB_HEADERS, "Content-Security-Policy": _WEB_HEADERS["Content-Security-Policy"].format(auth=auth)}
    return Response(body, media_type=_WEB_TYPES[path.suffix], headers=headers)


# The icon every project shares, kept at twohands.co and fetched into the
# image when it is built (the Dockerfile); served at the root, where a
# browser looks for /favicon.ico on any page, the API's JSON included.
_ICONS = Path(os.environ.get("NOESIS_ICONS", "/app/icons"))
_ICON_TYPES = {"favicon.ico": "image/x-icon", "icon-192.png": "image/png",
               "apple-touch-icon.png": "image/png"}


@app.get("/favicon.ico", include_in_schema=False)
@app.get("/icon-192.png", include_in_schema=False)
@app.get("/apple-touch-icon.png", include_in_schema=False)
def icon(request: Request) -> Response:
    name = request.url.path.lstrip("/")
    path = _ICONS / name
    if not path.is_file():
        raise HTTPException(404, "Not Found")
    return Response(path.read_bytes(), media_type=_ICON_TYPES[name],
                    headers={"Cache-Control": "public, max-age=86400"})


# Last, so the API's own routes answer first.
app.mount("/", mcp_app)
