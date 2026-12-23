# Second Brain

**Second Brain** is a local-first macOS app that turns your PDFs, notes, and ChatGPT history into a structured, relational [Obsidian](https://obsidian.md/) knowledge base. Browse visually as an interconnected graph, or connect it to Claude Desktop, ChatGPT Desktop, or Cursor for deep, traversable context.

> Supported on macOS only.

<p align="center">
  <img src="docs/images/second-brain-app.png" width="400" alt="The Second Brain menu bar app">
</p>

## Highlights

- **Structured compilation pipeline.** Second Brain equips its compilation agent with tools to inspect your existing wiki before writing. Instead of dumping isolated summaries, the agent checks what you already know, searches for existing pages, updates concepts with new evidence, and wires new topics into the broader graph with citations.
- **Relational graph with prerequisites.** Pages connect through bidirectional links, shared domains, and prerequisite relationships that document what should be understood/read before another.
- **MCP integration for agents.** A built-in MCP server connects your knowledge base directly to assistants like Claude Desktop, ChatGPT Desktop, and Cursor. When you ask questions, agents can navigate your actual notes, prerequisites, and source citations rather than improvising generic explanations. When you discover something new, the agent can also write notes back into the compilation queue to keep the wiki growing.
- **Curated taxonomy and health tracking.** The app tracks unwritten concepts (topics linked by existing pages that do not have their own note yet), orphan notes with no references, and potential duplicates. You can also rename, merge, or delete domain tags across the entire vault to keep your vocabulary focused.
- **Background monitoring and automatic intake.** Point the app at folders where you regularly save papers, slides, or notes. Second Brain watches them in the background, ingesting and staging them for compilation automatically.
- **Local parsing and bounded build cost.** Typed PDFs, scans, and handwritten notes are converted into clean Markdown locally on Apple Silicon for free. You can preview estimated compilation costs and set a dollar spend cap per build.
- **Provider integration.** Second Brain supports Anthropic, OpenAI, Google, OpenRouter, other providers, and BYOK through [Pi](https://github.com/earendil-works/pi) for compilation.

## How it works

1. **Ingest**: Drop files into the app or save them into watched folders. Local parsing models extract clean Markdown on your Mac (including handwriting and layout OCR). When you import chat history, a local model filters out low-value chats.
2. **Review**: Staged sources appear in the menu bar app with cost estimates. You can inspect parsed files, remove sources you do not want, or group related chats and adjust those groups before building.
3. **Compile**: When you choose **Build wiki**, the selected model can search for related pages, update them with information from your sources, and create new pages with links to their prerequisites.
4. **Access**: Open the wiki in Obsidian or connect a desktop assistant through MCP to ask questions about your notes.

## What you get

A single wiki page can draw on several documents and conversations, even if you import them months apart. By default, Second Brain stores your knowledge base as standard Markdown files in `~/second-brain/wiki/`. You can open this folder as an Obsidian vault.

- Pages are grouped by type into **concepts**, **problems**, **papers**, **projects**, and **insights**, and linked together with `[[wikilinks]]`.
- YAML front matter on every page tracking prerequisite concepts to read first, relevant subject domains, and citations back to the files that produced them.
- Second Brain generates a main index, an index for each subject, and a list of missing topics (`gaps.md`) under `_views/`.
- Obsidian renders LaTeX equations and formatted tables directly in your notes.

<p align="center">
  <img src="docs/images/wiki-graph.png" width="520" alt="The compiled wiki in Obsidian's graph view">
</p>

See [Wiki structure](docs/wiki-structure.md) for an example of a compiled page and how it relates to other pages.

Connecting via MCP gives desktop assistants access to the same graph. Assistants can search your notes by meaning or keyword, follow prerequisite chains, and trace citations back to your sources.

You can also ask an assistant to save an explanation, solution, or observation from your conversation--Second Brain stages the note as a new source for you to review before the next build.

<p align="center">
  <img src="docs/images/settings-mcp-buttons.png" width="520" alt="MCP integration buttons in settings">
</p>

See [Querying over MCP](docs/mcp.md) for setup instructions and the available tools.

## Installation

### Prerequisites

- An Apple Silicon Mac running macOS 15 or later. 16 GB of unified memory recommended.
- Allow about 20 GB of free disk space for the source build, app, and default models.
- Xcode Command Line Tools (`xcode-select --install`) for Git and Swift, and [uv](https://docs.astral.sh/uv/) for Python.

### Install

Clone the repository and run the installer:

```bash
git clone https://github.com/khyyle/second-brain.git
cd second-brain
./install.sh
```

The installer builds and installs a standalone app in `/Applications`. The app downloads models as needed and stores them outside the app bundle.

## First run

Launch Second Brain from Applications, then click its menu bar icon:

1. Open Settings and connect a model provider by signing in or adding an API key. You can set a per-build spend cap to keep cloud costs bounded.
2. Select files to add into the knowledge base on the Ingest tab (or drag a file anywhere in the app window). These files will be parsed and subsequently staged for compilation.
3. Switch to the Build tab, choose a model, and review staged sources and estimated costs. You can inspect parsed files or remove anything you do not want to compile.
4. Click **Build wiki** to compile your staged sources into pages.
5. Open `~/second-brain/wiki/` in Obsidian, or connect Claude Desktop, ChatGPT Desktop, or Cursor over MCP.

## Supported sources

Drop any of these on the app, or copy them into `~/second-brain/drops/`:

- **PDFs** (`.pdf`): typed documents, handwritten notes, scans, or a mix. Individual pages are routed to OCR or layout parsers automatically.
- **Notes and text** (`.md`, `.txt`, `.tex`): Markdown notes, plain text files, and LaTeX source.
- **ChatGPT exports**: `conversations.json` or split export files from a ChatGPT data archive. Drop the file or unzipped folder directly; only conversation data is kept.

> Only ChatGPT's export format is supported. Exports from other assistants will not work.

## Documentation

- [Querying over MCP](docs/mcp.md): configure desktop AI clients and query tools.
- [Architecture](docs/architecture.md): document processing, wiki compilation, and model responsibilities.
- [Contributing](CONTRIBUTING.md): set up, run, and test the app from source.
- [Wiki structure](docs/wiki-structure.md): wiki directory layout, metadata conventions, and link semantics.
- [Data lifecycle](docs/lifecycle.md): vault layout, re-imports, removal, and wiki history.

## License

Second Brain is licensed under the MIT License. See [LICENSE](LICENSE).
