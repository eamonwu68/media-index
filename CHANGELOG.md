# Changelog

All notable changes to MediaIndex are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/) (pre-1.0 while the API stabilizes).

## [0.1.0] - 2026-12-26

First public release.

### Added

- Local image understanding pipeline: read-only folder scanner → Qwen3-VL 4B
  Instruct through Ollama → normalized Chinese caption, seven tag categories,
  OCR text and a quality score → SQLite feature store.
- Native web dashboard (`app.py --open`, local-only on `127.0.0.1:8766`) with:
  overview and queue progress, searchable asset library, asset detail modal,
  configurable source folders, recognition settings and AI-access snippets.
- Multiple configurable sources with include/exclude globs, recursion toggle,
  enable/disable, per-source stats and incremental scanning.
- Durable background worker: one model at a time, per-asset commits, resume
  after restart, retry failed items, pause/resume, and Windows sleep prevention
  while analyzing.
- Automatic GPU release: the model stays loaded while a batch is running and is
  unloaded (`keep_alive=0`) as soon as the queue drains or is paused.
- Agent access: MCP stdio server (`search_assets`, `get_asset`, `list_sources`,
  `index_stats`), JSON CLI (`query.py`) and local HTTP API.
- Schema ready for video: `shots` rows carry `start_ms`/`end_ms` time ranges;
  an `embeddings` table is reserved for a later CLIP/SigLIP step.
- Portable defaults: data directory via `MEDIAINDEX_DATA` or a git-ignored
  `config.local.json`; standard-library HTTP server and vanilla JS frontend
  (no CDN or Node needed).

### Notes

- This release intentionally indexes **images only**. Video inputs are skipped
  until the video worker is enabled in a future release.
- The optional UI smoke scripts with real screenshots live outside the public
  repository because they can contain private material.

[0.1.0]: https://github.com/eamonwu68/media-index/releases/tag/v0.1.0
