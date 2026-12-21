# Architecture

A local Django backend manages vault files, database records, and background jobs. The macOS app, CLI, and MCP adapter call its Django Ninja API over localhost HTTP. The app receives state updates through server-sent events (SSE).

The backend runs ingestion and compilation in separate worker processes. Documents and chat history follow different paths through these stages:

- **Documents:** capture → ingest → stage → compile → access.
- **Chats:** capture → ingest → triage → stage kept chats → optionally group → compile → access.

**Ingest** converts files to Markdown. **Triage** sorts chats into keep, review, or skip. **Staged** sources are ready to build; **compile** means turning them into wiki pages. Ingestion happens automatically, and compilation starts when you choose **Build wiki**. Only chats go through triage and optional grouping in the default configuration.

```mermaid
---
title: Ingest and compilation pipeline
---
flowchart TD
    capture["Capture: copy added or watched files into the queue"]
    capture --> ingest["Ingest: convert files to Markdown"]
    ingest -->|Failure| failed["Failed: show the reason and offer Retry"]
    ingest -->|Documents| documents["Documents staged for Build"]
    ingest -->|Chat history| triage["Triage: sort chats with a local model"]
    triage -->|Keep| chats["Kept chats staged for Build"]
    triage -->|Review| review["Needs review: you choose keep or skip"]
    triage -->|Skip| skipped["Skipped: left out of Build"]
    review -->|Keep| chats
    review -->|Skip| skipped
    chats -->|Optional| grouping["Group related chats"]
    chats -->|Without grouping| build["Build started"]
    grouping --> build
    documents --> build
    build --> compile["Compile: write or update wiki pages"]
    compile --> access["Access: read the wiki in the app, Obsidian, or connected assistants"]
```

Grouping can be previewed before a build or performed when the build starts. Documents compile individually in either case. The [compilation agent loop](#compilation-agent-loop) below shows what happens inside Compile.

## Stages

### Capture

Material enters either by being dropped onto the menu bar window or copied into `~/second-brain/drops/`. The backend validates the selection and copies inputs into a drop folder, preserving originals. A ChatGPT export is detected by its usual JSON shape and routed to `drops/chatgpt/`, while other supported files go to `drops/documents/`. Any enabled watched folders are periodically scanned, and new or modified files are copied into `drops/<source name>/` for ingestion. The manifest database remembers the original path and captured hash to avoid reingesting the same unmodified file.

### Ingest

Ingestion converts each source to Markdown under `~/second-brain/raw/`, mirroring the source layout (`raw/documents/`, `raw/chatgpt/`, and so on). The parser is chosen per file:

- PDFs are classified one page at a time. Born-digital pages go to Docling; handwritten or scanned pages go to LightOnOCR-3 4B. A document that mixes the two is parsed by both and stitched back together in reading order.
- Plain text (`.md`, `.txt`, `.tex`) passes through with light front-matter added.
- A ChatGPT export is split into one Markdown file per conversation.

A SQLite manifest records what has been ingested so unchanged files are skipped on the next run. Files that fail parsing stay in `drops/` with a recorded error. Automatic scans skip unchanged failed files until they are explicitly retried; changed files are eligible on the next scan.

### Triage

Bulk chat history is noisy. Conversations can be small talk, one-off lookups, or abandoned tangents, so compilation might be wasted on pages worth nothing. During ingestion (before anything reaches the paid compilation step), a small local model (Gemma) reads each new chat and labels it kept, review, or skip.

By default, only imported ChatGPT conversations are triaged. Other documents are staged immediately after parsing. Chats marked review are copied into `~/second-brain/inbox/` and wait for a Keep or Skip decision.

When triage is enabled, chats awaiting a decision are left out of builds. If local inference stops responding, the worker leaves those chats undecided and retries with backoff. Parsing and building can continue meanwhile. A chat the model can't score goes to review for you to decide.

### Compile

Building the wiki is the only stage that calls a hosted model and thus costs money. Two things happen here: planning, then synthesis.

Planning is optional and exists to fight redundancy. Years of chats might circle the same topics (e.g. multiple conversations talking about gradient descent); compiling each of these on their own is likely to be wasteful and result in overlapping pages that would hinder the quality of the wiki. Thus, a clustering step groups related chats first so a topic can become one page instead of many. It embeds each staged chat locally and groups similar conversations. Documents compile individually by default. You can preview a grouping before spending anything, adjust it in the app, and the build honors the plan you reviewed (see [using the app](using-the-app.md#building-the-wiki)). If automatic grouping is enabled, a build can also group chats when no reviewed plan exists.

Synthesis is done by a compilation agent: the configured model requests tools, and the compiler runs those tools and returns their results. Each agent conversation handles one document, one chat, or a group of related chats. It writes or updates wiki pages with YAML front matter (page metadata), `[[wikilinks]]`, LaTeX math, and source citations.

#### Compilation agent loop

The compiler supplies the full source text, writing instructions, existing domains (subject tags), and up to 30 of the most-referenced unwritten topics (names linked in the wiki that do not yet have a page). It looks up this context before each conversation, so later conversations see domains introduced by earlier ones. The model can request tools to read or search the wiki, create pages, and edit page bodies or metadata.

```mermaid
flowchart TD
    context["Prepare source text, instructions, and wiki context"]
    context --> model["Call the configured model"]
    model --> response{"Model response"}
    response -->|Tool calls| tools["Run the requested wiki tools"]
    tools --> results["Return tool results or validation errors"]
    results --> model
    response -->|"Finished reply"| checkpoint["Commit wiki changes and record completion"]
    checkpoint --> finished(["Finished"])
    model -->|Stop, failure, or limit| rollback["Discard uncommitted edits for this source or group"]
    tools -->|Cannot continue| rollback
```

After the agent conversation for one document, chat, or chat group ends with a reply the provider reports as finished, the compiler records source hashes, saves a Git checkpoint (see [how the wiki is versioned](lifecycle.md#how-the-wiki-is-versioned)), and adds the changed pages to the "recently updated" list. The build repeats this loop for the next group.

At the end of the build attempt, the backend rebuilds the index, gap list, domain views, and recently-updated list from the saved wiki pages. This happens once per build attempt, including a partial or stopped build.

### Access

The compiled wiki is stored as plain Markdown under `~/second-brain/wiki/`, so it opens directly as an Obsidian vault. An MCP server exposes it to Claude Desktop, ChatGPT Desktop, and Cursor, always offering keyword search and adding embedding-based semantic search when the local embedding model is ready.

## What runs locally versus in the cloud

| Work | Where it runs |
| --- | --- |
| PDF layout and typed-page parsing (Docling) | Local, across MLX and Apple MPS |
| Handwriting and scanned-page OCR ([LightOnOCR-3 4B](https://huggingface.co/lightonai/LightOnOCR-3-4B), Apache-2.0) | Local, [preconverted MLX snapshot](https://huggingface.co/prithivMLmods/LightOnOCR-3-4B-MLX) on Apple Silicon |
| Triage classification (Gemma) | Local, via llama.cpp |
| Semantic-search and clustering embeddings | Local, via llama.cpp |
| Grouping chats into clusters | Local (threshold or HDBSCAN over embeddings) |
| Wiki synthesis (the build step) | Cloud, via a [Pi](https://github.com/earendil-works/pi) provider service: the provider connected in Settings and the model chosen on the Build tab |

Only the build step is required to leave the machine. Everything needed to capture, parse, and filter your material is local and free.

`src/second_brain/apps/inference/catalog.py` pins the local triage and embedding models. The workers load those artifacts, the client checks responses against them, and search uses the catalog’s vector width. Vault settings control the triage profile and confidence threshold; the cloud compilation provider and model are also user choices.

## Where data lives

Everything sits under the vault root, `~/second-brain/`:

```
~/second-brain/
├── drops/          capture queue. Files land here and are removed once ingested
├── raw/            parsed Markdown, organized by source and read during compilation
├── wiki/           the compiled knowledge base (plain Markdown, git-tracked)
├── inbox/          copies of sources marked for review, awaiting a manual decision
├── logs/           application log directory
├── manifest.db     source records, triage decisions, build records, and jobs
├── search.db       keyword + embedding index, rebuilt from the wiki
├── config.yaml     validated user preferences, including watched folders
└── .backend/       backend keys, locks, backups, and captured build inputs
```

`manifest.db` and `search.db` are detailed in [wiki structure](wiki-structure.md#the-two-databases).

An input file's manifest row is its queue entry. Text files can be ingested while a PDF or chat export is processing. Pending chat exports take priority over PDFs. Triage can classify published chats while ingestion continues. A failed file stays visible with its own reason and Retry.

Each build or grouping preview creates a `BuildRun` in the compilation app. The compilation worker runs these requests one at a time. The CLI and desktop app use `/jobs` to inspect a run or stop it. Quitting interrupts the build rather than starting more provider work without asking.

Before queueing a build or grouping preview, the backend copies the selected Markdown into `.backend/jobs/<job-id>/raw/` and saves the current preferences with the run. Later edits cannot alter that attempt's inputs. The backend keeps the run record but [removes the copies](lifecycle.md#the-life-of-a-source) once the attempt ends.

`.clusters.json` stores the grouping preview. `.cluster-overrides.json` stores excluded sources and groups chosen for splitting.

Saving settings creates (when absent) or updates `<vault>/config.yaml`, which the backend reads preferences from. These preferences default to the values in `pipeline_config.py`. The vault location can optionally be changed via the environment variable `SECOND_BRAIN_VAULT` (see [Run locally](../CONTRIBUTING.md#run-locally)).

Model providers are reached through [Pi](https://github.com/earendil-works/pi), an open-source library that handles sign-in and requests for many providers. A provider login, whether a sign-in or an API key, is saved in macOS Keychain. A build uses that login and nothing else: no environment variable or other credential stands in when it is missing. The token used to authenticate local API requests and Django's signing key are private files under `.backend/`.

## Hashing and caching

Two layers of caching keep repeated work cheap, and both are explained in detail in [the lifecycle document](lifecycle.md):

- Each source is fingerprinted by a content hash so a byte-identical file dropped again, even under a different name, is not reprocessed.
- Each OCR cache key covers the rendered page, checkpoint revision, precision and transcription recipe. Editing one page only invalidates that page. Switching models never reuses the previous model’s output.
