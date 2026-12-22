# Architecture

## Runtime architecture

The macOS app, CLI, and [MCP server](mcp.md) share a Django backend on localhost. The app receives live updates via server-sent events (SSE).

```mermaid
flowchart TD
    app["Menu bar app"] <-->|HTTP and SSE| backend["Django backend"]
    cli["CLI"] <-->|HTTP| backend
    mcp["MCP server"] <-->|HTTP| backend

    backend -->|Supervises| workers
    subgraph workers["Local workers"]
        ingest["Ingestion"] <-->|Classify chats| generation["Text generation server"]
        compile["Compilation"] <-->|Group related chats| embedding["Embedding server"]
    end
    compile <-->|Pi| provider["Cloud provider"]
```

- Ingestion and compilation run in separate processes. You can import files while a build is running.
- A local language model classifies imported chats. A separate model generates embeddings for chat grouping and semantic search.
- PDF parsing and OCR run inside the ingestion worker.

## Document processing

Files are ingested automatically and become **staged sources**. Staged sources are compiled into the wiki only once a **build** is started.

```mermaid
flowchart TD
    files["Imports and watched files"] --> parse["Extract Markdown"]
    parse -->|Failure| failed["Await retry"]
    parse -->|Document| staged["Staged sources"]
    parse -->|Chat| triage{"Local triage"}
    triage -->|Keep| staged
    triage -->|Review| review{"Your decision"}
    triage -->|Skip| skipped["Skipped chats"]
    review -->|Keep| staged
    review -->|Skip| skipped
    staged -->|Build wiki| compile["Compile sources"]
    compile --> wiki[("Markdown wiki")]
```

- Second Brain chooses a parser for each PDF page depending on whether it needs OCR or can be directly parsed.
- By default, only imported ChatGPT conversations go through triage. Chats awaiting review stay out of builds.
- Chats (and only chats) can be clustered to compile highly related groups as one source. Normal documents compile individually by default.

## Compilation

A build uses a fixed snapshot of its sources and settings. The compiler processes each document, chat, or group of related chats in a separate conversation with the selected model. Each conversation can reference pages written earlier in the same build.

```mermaid
flowchart TD
    source["Source text and instructions"] --> model{"Model response"}
    wiki[("Markdown wiki")] -->|Wiki context| model
    model -->|Tool calls| tools["Run wiki tools locally"]
    tools -->|Results or errors| model
    model -->|Finished| checkpoint["Commit changes"]
    checkpoint --> wiki
    model -->|Stop, failure or limit| rollback["Discard unfinished edits"]
    tools -->|Cannot continue| rollback
```

- The compiler sends the cloud provider the full extracted text and the names of the wiki's existing [domains](wiki-structure.md#domains-are-emergent). The model can use those names to group new pages with others on the same subject.
- The compiler also lists frequently referenced topics that have no page of their own ([gaps](wiki-structure.md#gaps-and-orphans)). When a source covers one of these topics, the model can create a page under the referenced name so existing links resolve.
- The model can ask Second Brain to search, read, or edit the wiki. Second Brain runs those tools locally and returns the results to the model.
- When a conversation finishes successfully, Second Brain saves its edits in a Git checkpoint (see [lifecycle.md](lifecycle.md#how-the-wiki-is-versioned)). Stopping a build discards only the unfinished conversation's edits.

## Model responsibilities

| Task | Model or framework | Runs on |
| --- | --- | --- |
| Typed PDF layout and tables | Docling | Your Mac |
| Formulas in typed PDFs | CodeFormulaV2 | Your Mac |
| Handwritten and scanned pages | [LightOnOCR-3 4B](https://huggingface.co/lightonai/LightOnOCR-3-4B) ([MLX weights](https://huggingface.co/prithivMLmods/LightOnOCR-3-4B-MLX)) | Your Mac |
| Chat triage | Gemma 4 12B | Your Mac |
| Embeddings for search and chat grouping | Nomic Embed Text v1.5 | Your Mac |
| Wiki compilation | Your selected model via [Pi](https://github.com/earendil-works/pi) | Cloud provider |

## Where data lives

```text
~/second-brain/
├── drops/          Files awaiting ingestion
├── raw/            Extracted Markdown and source metadata
├── inbox/          Chats awaiting review
├── wiki/           Compiled Markdown and Git history
├── .trash/         Removed sources
├── logs/           Application logs
├── manifest.db     Import records, OCR results, triage decisions, and build history
├── search.db       Search index rebuilt from the wiki
├── config.yaml     Vault settings and watched folders
└── .backend/       Private keys, locks, backups, and build snapshots
```

See [data-lifecycle](lifecycle.md) for re-imports, recovery, and manual edits.
