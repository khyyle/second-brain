# Data lifecycle

## Where data lives

Your **vault** is the folder on your Mac where Second Brain stores your sources, wiki, and settings. Its default location is `~/second-brain/`.

```text
~/second-brain/
├── drops/          Queued files, removed after successful ingestion
├── raw/            Extracted Markdown and source metadata
├── inbox/          Copies of chats flagged for review
├── wiki/           Compiled wiki pages and Git history
├── .trash/         Removed files and sources
├── logs/           Application logs
├── manifest.db     Import records, OCR results, chat decisions, and build history
├── search.db       Search index rebuilt from the wiki
├── config.yaml     Vault settings and watched folders
└── .backend/       Private keys, locks, backups, and build snapshots
```

## Importing files

When you import a file through the app or a watched folder, Second Brain works on a copy and leaves the original untouched.

Each Markdown file that Second Brain extracts during ingestion is a **source**. A PDF produces one source, while a ChatGPT export produces one per conversation.

- Chats awaiting review stay out of builds until you choose **Keep**.
- The extracted sources remain in `raw/` after compilation. Several wiki pages can cite the same source.

## Re-importing files

If a file's contents match a previous import, Second Brain reuses the extracted Markdown and skips ingestion, even if you renamed the file. If the Markdown is missing, re-importing the original can recreate it.

To illustrate, suppose you import a 10-page scanned PDF. Second Brain will use OCR to transcribe each page and save the text alongside a hash of the page image. This fingerprint identifies matching pages in later exports.

Now lets say you append five pages, export the PDF again, and re-import it. The file has changed, but the first ten pages still render identically.

```mermaid
flowchart TD
    pdf["Updated 15-page PDF"] --> check["Hash all 15 page images"]
    check -->|10 matching hashes| reuse["Reuse saved text<br/>for pages 1 to 10"]
    check -->|5 new hashes| ocr["Run OCR only on<br/>pages 11 to 15"]
    reuse --> source["One Markdown source<br/>with all 15 pages in order"]
    ocr --> source
```

- Second Brain reuses transcriptions of unchanged page images even if you reorder the pages or the OCR model changes.
- Failed OCR attempts are never cached.

## What goes into a build

By default, a build skips sources whose Markdown hasn't changed since their last compilation. For an updated source, the compiler reads the **entire document**. In the PDF example, only five pages need OCR, but all 15 go into the next build.

- A build uses the sources and settings in place when you choose **Build wiki**. If you update a source during compilation, the new version waits for the next build.
- If the model can't finish a source, Second Brain can set it aside and continue with the others. Select **Set aside** in the Build tab to see why.

## Removing files and skipping chats

Removing a source does not erase its contributions to the wiki. Git history and saved OCR results also remain intact. The vault's `.trash/` folder is separate from macOS Trash.

| Action | What changes | How the file or chat can return |
| --- | --- | --- |
| Remove a file in **Ingest** | The queued copy moves to `.trash/`. If parsing is underway, Second Brain discards the result. | Import the file again. In a watched folder, automatic imports resume when you edit the original. |
| Skip a chat in **Ingest** or **Build** | The chat stays out of builds even if you import the same chat history again. | In **Ingest**, choose **Keep** under **Skipped** while the copy is available. |
| Remove a source in **Build** | The Markdown and metadata move to `.trash/`. Second Brain clears the source's compilation status and any chat decisions. | Re-import the original. If it's in a watched folder, the next scan can import it even if it hasn't changed. |

A successful build can permanently delete skipped copies. Restore any chats you want to keep **before the next build**.

## How the wiki is versioned

Second Brain saves checkpoints as Git commits in `wiki/`. If you stop a build, completed changes remain in the wiki and unfinished edits are discarded.

- Before compilation, Second Brain commits any outstanding manual edits.
- After compiling a source, Second Brain saves any changes to wiki pages.
- At the end of a build, Second Brain updates the wiki index, which groups links by [domain](wiki-structure.md#domains-are-emergent) (subject area). It also updates each domain's index and the lists of recently edited and missing pages.
- Renaming, merging, or deleting a domain also creates a checkpoint.

## Manual edits

You can edit wiki pages directly in Obsidian or another Markdown editor **between builds**. If you edit a page during compilation, stopping the build can discard your changes.

- To update a source, edit the original document and re-import it.
- Avoid editing the generated indexes and lists in `wiki/_views/`. The next build will overwrite those edits.
