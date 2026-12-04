# noesis

**A library a model can draw on**
Python · FastAPI · MCP · Anthropic API

[noesis.twohands.co](https://noesis.twohands.co) · connector at `https://noesis.twohands.co/mcp`

---

## What it is

noesis keeps a person's libraries (their own writing, the sources they read,
their conversations with models) and indexes them by term, so that a model
can find what bears on a question and read it in full.

It is reached four ways:

- **In Claude**, as a connector: claude.ai reads the library through noesis's
  MCP server, so a conversation with Claude can draw on years of prior work.
- **The web client**, for keeping a library: making and naming libraries,
  importing documents, extracting an argument and sending it to Roxana.
- **The CLI** (`noesis`), the original interface: research conducted in
  hand-edited Markdown transcripts, replied to from the terminal and an
  editor, synced with the server.
- **For applications**: The Floor keeps a library for each of its channels,
  which the channel's members open and Claude consults.

It began as the CLI through which a body of philosophical research of more
than three million words was developed, indexed and analyzed.

The usage reference for the CLI is [`noesis/README.md`](noesis/README.md).

---

## Why it exists

Standard chat interfaces treat each conversation as if it were the first.
Research, philosophical or otherwise, is cumulative: ideas develop across
sessions, earlier conclusions inform later questions, and being able to find,
inject and reason about prior work is essential.

noesis was built because no existing tool provided persistent, indexed
history; flexible control over what enters a model's context; and argument
extraction and analysis over one's own writing. Now that models can be given
tools, the library goes to the model, wherever the person is working.

On the [Two Hands Project](https://twohands.co), noesis is memory and
intuition, and through its connector the ground of a private dialectic: one
person reasoning with a model over their own work. The name is Plato's: on
the divided line, *noesis* is direct understanding, the step above *dianoia*,
discursive reasoning.

---

## Architecture

**Libraries**: a library is a directory of Markdown and source files. Each
file is named `<date>-<slug>.<role>.<ext>`, where the role is one of chat,
document, source, argument, analysis or review, and the files sharing a stem
are companions: a document, the chat it was written in, the argument
extracted from it. Each library carries its own index state in `.noesis/`,
and settings in `SYSTEM_PROMPT.md` and `KEYS.md`.

**Indexing**: a model summarizes each document and assigns it index terms,
written as `MANIFEST.md` and an inverted `INDEX.md`. A relations pass links
terms (same concept, broader or narrower, co-occurring in the literature) and
adds pairs that co-occur in the library's own documents. `KEYS.md`
canonicalizes plurals, aliases and groups. Only changed documents are
re-indexed. The server indexes in the background after any change that
alters the index, and every library again nightly. A document is indexed
together with the chat it was written in, and read with it: the chat
is the record, the document Claude's distillation of it. Sources are kept out of the
index, which is of the author's own thought.

**The server** (`noesis serve`): a FastAPI app on the `commons` box, in
Docker, behind Caddy. Library files sync with HTTP preconditions (an ETag per
file, never a blind overwrite). Model-backed commands run on the server as
subprocesses, one run per library at a time, with their output streamed as
server-sent events. The Mac's CLI is a client of this API: it syncs a mirrored
library three ways (conflicts saved aside, never merged), runs the command on
the server, and syncs back. The Mac holds no model keys.

**The MCP connector**: tools for reading only, `guide`, `list_documents`,
`lookup_term`, `read_file` and `read_text`. Books and papers (EPUB and PDF)
are read a part at a time, a PDF's part as its pages so that figures and
tables come with it. Because claude.ai ignores server instructions, the
essential rules also live in the tool descriptions: read a document in full
if at all, cite only what was read, and say which voices in a chat are the
user's. A chat of several people says by display name whose each heading is.

**The web client**: static HTML, JS and CSS with no build step, served under
a strict CSP. It keeps a library but does not write in it: writing happens in
the person's own editor or in Claude, and arrives by import. Import takes
plain text, claude.ai data exports, other chat exports, The Floor's
transcripts, and PDFs and EPUBs as sources. Each import is checked and
repaired before it is written.

**Accounts**: sign-in is [dianoia-auth](https://github.com/rvanegas/dianoia-auth)'s,
shared with The Floor and Roxana. noesis is a resource server, checking
auth's EdDSA tokens by scope (`noesis:read` for the connector, `noesis:api`,
`noesis:import`, and `noesis:keep` for an application's own). Sign-up is open:
a free account gets a monthly allowance of model use and a little storage,
and every model call is metered against its account. A person who deletes
their account at auth is refused at once and removed thirty days later.

**Group libraries**: an application can keep libraries for its groups. noesis
asks the application, with its own token, who belongs, and each member speaks
as themselves in the library's chats and arguments.

**Argument analysis**: `noesis argue` extracts an argument from a document
through [Dianoia](https://github.com/rvanegas/dianoia) over HTTPS, with the
stances of each participant on each step and inference. `analyze` and `audit`
evaluate it, and `export` sends it to [Roxana](https://github.com/rvanegas/roxana)
as a discussion that belongs to no one. The argument file records where it
was sent.

**Context composition** (`noesis reply`): system prompt, injected documents,
conversation history and cached assets are managed as distinct layers.
Anthropic's four prompt-cache slots are allocated across the system prompt
and assets, and uploaded files are cached by content hash so unchanged PDFs
are never sent twice.

**Safety**: a file is backed up before every automated edit, a file deleted
through the API is kept thirty days, and sync asks before deleting anything
from the server.

---

## Scale

noesis has been used to:
- Process and analyze 3M+ words of philosophical research
- Maintain and search a library of 500+ indexed conversation transcripts
- Generate a comprehensive multi-domain philosophical assessment from a 200k-token context window composed of documents drawn from the library

---

## What it demonstrates

- A personal knowledge base exposed to a model as tools (MCP), with the
  model's reading rules carried in the tools themselves
- Term-indexed retrieval that hands the model whole documents instead of fragments
- One codebase serving a CLI, an API, a web client and an MCP server, with
  the CLI as a client of the API
- Multi-tenant hosting with metered model use, OAuth resource-server
  authorization and group libraries governed by another application
- Prompt-caching strategy across a multi-session research practice
- Calls between services under published contracts (Dianoia's OpenAPI,
  Roxana's GraphQL schema)

---

## Related projects

- [The Floor](https://github.com/rvanegas/thefloor): group voice, whose channels keep libraries here
- [Dianoia](https://github.com/rvanegas/dianoia): argument extraction, formalization and evaluation
- [Roxana](https://github.com/rvanegas/roxana): public dialectic, where extracted arguments are sent
- [dianoia-auth](https://github.com/rvanegas/dianoia-auth): the one sign-in
