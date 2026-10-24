---
name: update-database
description: Update the local arXiv metadata database (papers-agent's Kaggle backup DB) from a freshly downloaded Kaggle archive. Use when the user wants to refresh/re-import the arXiv database, reports downloading a new archive.zip from https://www.kaggle.com/datasets/Cornell-University/arxiv, or asks whether the local paper DB is outdated.
---

# Update the arXiv Metadata Database

Refresh the local Kaggle-snapshot database that powers the `arxiv_backup`
paper source. The archive must be downloaded by the user — Kaggle requires an
account — so ask for the path if not given. The DB, lock files, and progress
files live next to it.

## Inputs

- **Archive path** (required): a `archive.zip` from
  https://www.kaggle.com/datasets/Cornell-University/arxiv containing
  `arxiv-metadata-oai-snapshot.json`. The user points you at it; never
  download it yourself.
- **DB path**: configured in `~/.config/papers-agent/config.toml`
  (`[arxiv] backup_db`). Resolve it via `papers_agent.config.backup_db()`,
  never by hardcoding.

## Workflow

1. **Sanity-check the archive.** Unzip listing should show a single
   `arxiv-metadata-oai-snapshot.json` whose modified date matches the Kaggle
   page's "Updated ... ago" date. If the user asks how fresh the snapshot is,
   compare that date against `MAX(update_date)` in the DB after import.

2. **Check the DB isn't busy.** No running process should hold
   `papers_agent` (the import uses the DB directly). Then run the import:

   ```sh
   cd ~/code/papers-agent && uv run python -m \
     papers_agent.sources.arxiv_backup.kaggle_import <path-to-archive.zip>
   ```

   Re-importing is idempotent: rows are written with an upsert keyed on
   the paper `id` (rowids stay stable), and only new or changed rows are
   written and queued in `papers_dirty`. The script reports
   `done: <total> records (<new> new, <updated> updated)`. Note the stats
   count every already-present id as "updated" even when its content is
   unchanged — queued dirty rows are the real measure of what needs
   indexing.

3. **Confirm the import.** Against the DB, verify:

   - `SELECT count(*), MAX(update_date) FROM papers` — count grows by the
     reported "new" number; `MAX(update_date)` should approach the snapshot
     date minus a few days (arXiv's release lag).
   - `SELECT count(*) FROM papers_dirty` — the number of new/changed papers
     waiting to be indexed; zero after an unchanged re-import.

4. **Indexing happens in the background.** The importer itself spawns
   `python -m papers_agent.sources.arxiv_backup.index <db>` when it
   finishes, and every `PaperSource` query runs `prepare()` →
   `Indexer.ensure_started()` which spawns it whenever state is
   `unindexed`/`stale`. Only the queued dirty rows get indexed (the FTS
   index is maintained row-by-row by triggers on `papers`); a full rebuild
   runs only when `meta.schema_version` changes or the recorded index state
   is missing. Monitor:

   ```sh
   cd ~/code/papers-agent && uv run python -c "
   from papers_agent.sources.arxiv_backup.source import ArxivBackupSource
   s = ArxivBackupSource(); s.prepare(); print(s.indexer.state())"
   ```

   Expect `indexing` (or `stale` for a first poll). Progress is written
   to `<db>.index-progress`; completion drops the lock file and `status()`
   flips to `ready` with a fresh `indexed_at`. Incremental drains are
   proportional to the dirty-row count; a full rebuild of ~3.3M papers
   takes on the order of an hour and runs `nice`d, so poll rather than
   block.

5. **Manual indexing when the server is not running.** If the importer's
   background spawn could not run (or the DB is `stale` later on), index
   the pending rows by hand — it runs the same code in the foreground:

   ```sh
   cd ~/code/papers-agent && uv run papers-agent-index
   ```

   or with an explicit path:

   ```sh
   uv run python -m papers_agent.sources.arxiv_backup.index "$(python -c \
     'from papers_agent.config import backup_db; print(backup_db())')"
   ```

   It prints progress to stderr and the final `state`/`indexed_at`/
   `cutoff` when done; it is a no-op when the index is already `ready`.

6. **Restart note.** If the `papers` MCP server has been running since
   before the import, the new counts are picked up immediately by the
   running process, but the running process never re-executes source code —
   if source files changed during the session, the server must be restarted
   to pick them up. After a data-only update a restart is not required.

## Gotchas

- Never delete `papers` rows; the snapshot is a superset keyed by id and
  derived tables are maintained incrementally — imports only touch new or
  changed rows.
- `paper_fts` is an external-content FTS5 table kept in sync by triggers on
  `papers` (insert/delete/update); pending work is tracked in
  `papers_dirty` and surfaced via `Indexer.state()` (`stale`). A
  `meta.papers_count` mismatch with an empty dirty queue means an indexer
  died before its final meta write — the next run repairs it.
- Stray `.index.lock`/`.sync.lock` files left behind by interrupted runs are
  safe to delete only when no `papers_agent` process is running — check with
  `pgrep -af papers_agent` first, since the flock is advisory.
