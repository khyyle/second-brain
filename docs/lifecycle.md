# Data lifecycle and deletion

This document explains what Second Brain records about a source, what happens on re-import, what each kind of delete removes, and which files are safe to edit by hand. For the high-level pipeline, see [the architecture document](architecture.md).

## What gets recorded

`~/second-brain/manifest.db` stores ingestion status, cached OCR results, chat triage decisions, and build history.

The parsed Markdown lives under `~/second-brain/raw/`, the wiki under `~/second-brain/wiki/` (a git repository), and the keyword/embedding index in `~/second-brain/search.db`.

Generating a new preview replaces any changes you made to the previous grouping. A complete build clears the preview if sources and groups have not changed since submission and ingestion is idle. Otherwise, it remains available for review.

## The life of a source

1. Imported files and copies of watched files enter `drops/`. Watched originals remain untouched.
2. The parser writes Markdown into `raw/<source name>/` and removes the queued copy from `drops/`. If parsing fails, **Ingest** shows the reason and a **Retry** button. Automatic scans retry only when the queued copy or original changes.
3. By default, ChatGPT conversations go through triage and other documents skip this step. Triage records a Keep, Review, or Skip decision; chats marked for review are copied into `inbox/`.
4. A build captures eligible Markdown and preferences when submitted. The agent writes wiki pages from those copies, records the compiled versions, and makes a wiki commit. A changed parsed version is eligible for a later build.

Builds and grouping previews read private Markdown copies in `.backend/jobs/<id>/raw/`. The backend removes those copies when the run finishes, fails or stops. If it crashes or can't remove a copy, the build worker checks for leftovers the next time it starts. The run history stays in `manifest.db`. Retry takes a new snapshot of the sources and settings you have now.

## How the wiki is versioned

The wiki directory is its own git repository. The first build runs `git init` if needed, and the pipeline manages the history from there.

A build creates checkpoints as it makes progress. When the compilation agent finishes a source or a reviewed cluster of sources, that wiki change is committed immediately. If a later source fails, or if you stop the build, only the unfinished work is discarded. When the build ends, the backend rebuilds and commits the index, gap list, domain views, and recently-updated list from the saved pages. Domain edits (a rename, merge, or delete, from the app or the CLI) are checkpointed the same way, each in a separate commit.

Each checkpoint stages the whole wiki tree and is skipped when nothing changed. This has one consequence worth knowing: hand edits left uncommitted in the wiki are swept into the next build's checkpoint. They are preserved, not lost, but they will sit under an automatic commit message instead of one of your own. Commit by hand first if you want those edits separated. Use `second-brain wiki log` to inspect checkpoints and `second-brain wiki rollback` to undo them.

On relaunch, a build that was running or still waiting to start requires another press of **Build wiki**. Queued local previews and dry runs can proceed automatically.

If the worker is killed in the middle of a build unit, its uncommitted changes may sit alongside edits you made yourself. In that case, the next build will stop before making a provider call or touching those edits. Inspect `git status -uall` in the wiki directory, commit what you want to keep or set it aside with `git stash -u`, then press Build again. Completed source versions stay recorded.

## Re-imports and retries

- Second Brain skips identical files, even under a different name, as long as the parsed copy is still available.
- When you re-export a notebook, only new or changed page images need OCR. Pages that fail to parse are never cached.
- If you quit during ingestion, Second Brain resumes pending imports on launch. If ingestion crashes while the app stays open, use **Retry** for the interrupted PDF or chat export.

The page cache can be rebuilt by re-OCR, and the backend refreshes `search.db` from the wiki. Stop the backend before removing a damaged search index. Do not delete `manifest.db` to reset a cache: it also contains triage decisions, build records, and job history that cannot be reconstructed from the wiki.

## Deletion

What gets removed depends on how far the source has traveled:

- **Remove a pending input** (an Ingest row, or `second-brain forget-drop`). The copy in `drops/` moves to `.trash/`. You can remove a waiting file or one being parsed; if the parser is already running, its result is discarded. If the file came from an original, the manifest remembers the removed version so a watcher won't immediately copy it back. Editing the original or explicitly importing it again makes it eligible.
- **Skip a chat** (Skip on a review row or a staged chat). The conversation leaves the staged list but its verdict is remembered, so re-importing the same export keeps it skipped instead of resurfacing it for review. A skip, yours or the triage model's, is recoverable until the next build: **Keep** on the skipped row re-stages it, while a complete build can purge the skipped copy (the verdict stays). Cleanup waits if sources or grouping changed after submission or ingestion is still active.
- **Remove a staged source** (a Build row, or `second-brain forget`). The Markdown and its parser-generated JSON metadata move together to the vault's `.trash/`. Removing the source clears its records, so a new import can reuse the original name unless another file or pending input occupies it. An original still in a watched folder can be captured again on a later scan.

Skipping and removing both take a source out of the build. The difference is memory: a skip keeps the verdict and can be undone, while removal forgets immediately. Removal also clears any record that the source was compiled or set aside.

You can delete, triage, or restage unrelated sources during parsing. A source that the current parser could replace, or that a queued or running build or preview has captured, is protected until that work finishes.

## Self-healing

The manifest does not blindly trust its own "complete" status. Before skipping a source it checks that the raw Markdown still exists on disk, so a later scan can recreate missing Markdown if the original input is still available. This keeps a hand-pruned `raw/` tree and the manifest from drifting apart.

## What is safe to edit by hand

Avoid editing source or wiki files by hand during a run; external changes can still interrupt processing.

- **`wiki/*.md`** is yours (or an agent's) to read, edit, and reorganize. Edits stay scoped to the compiled pages, never `raw/` or the manifest, and committing your own changes is fine. Use `second-brain wiki rollback` instead of rewriting Git history by hand so the manifest and links stay in sync.
- **`<vault>/config.yaml`** holds pipeline settings and watched folders. Settings validates and rewrites this file, so saving can replace YAML comments and formatting. Manual edits are picked up on subsequent reads; accepted jobs retain their captured settings.

Avoid hand-editing these:

- **`manifest.db` and `search.db`**: use the app or API for source operations. The backend manages database records and rebuilds the search index.
- **`wiki/_meta/` and `wiki/_views/`**: builds update the topic schema and regenerate navigation. Use domain actions to keep the schema and page metadata in agreement.
