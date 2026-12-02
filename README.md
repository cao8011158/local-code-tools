# Agentic TRPG Local Code Tools

Local Code Tools (LCT) uses Code-Graph-RAG 0.6.31 from the `agentic-trpg/code-graph-rag` fork for the code graph, Python analysis and vector search. The exact commit is pinned in `pyproject.toml` and `uv.lock`. LCT owns a small SQLite BM25 index for code and Markdown, combines BM25 with CGR vector results, and exposes a companion MCP search server. This checkout contains no project indexes, vectors or model weights.

## Install and configure

Requires Python 3.12, Git and uv. From this checkout:

```powershell
uv sync --locked
```

Edit [configs/agentic-trpg.toml](configs/agentic-trpg.toml) for your sibling repository layout. Its index and model cache paths resolve relative to the TOML file and default to this checkout's ignored `.local/` directory. A local Qdrant HTTP service must be available at the configured loopback address. You can optionally configure a downloaded Qdrant executable and data directory so `lct up` starts it when needed. See [CGR local retrieval](docs/CGR_LOCAL_RETRIEVAL.md) for setup and data-flow details.

```powershell
uv run --locked lct up --config configs/agentic-trpg.toml
uv run --locked lct refresh --config configs/agentic-trpg.toml --project SM
uv run --locked lct hybrid-search --config configs/agentic-trpg.toml --project trpg-state-machine "SessionMemory publication"
uv run --locked lct hybrid-search --config configs/agentic-trpg.toml --mode sparse "Command Receipt"
uv run --locked lct doc-search --config configs/agentic-trpg.toml "命令回执"
```

The Agentic TRPG configuration uses `voyage-code-4` and reads the shared DOC glossary from `terminology_file`. Set `VOYAGE_API_KEY` in the process environment before running `up`, code refresh, or dense and hybrid code searches. Voyage receives the indexed code snippets or normalized query text as applicable. Keep the Voyage indexes in their own `index_dir` and keep the configured `voyage_document_port` stable across refreshes.

`up` builds missing indexes through CGR and registers two MCP servers in the current Codex config. `refresh` explicitly updates one configured project. Searches use published data. Configurations that select the local UniXcoder profile use its offline model cache.

## MCP and ownership

- `lct_graph` delegates to CGR's read-only workspace MCP. Its allowlist is `resolve`, `definition`, `context`, `callers`, `callees`, `list_projects`.
- `lct_search` exposes LCT's `hybrid_search`, `search_docs`, `refresh_index` and `index_repository`. The first two read published indexes; the others explicitly mutate local index data. `index_repository` takes the workspace name, absolute Git checkout root and unique CGR project name, with an optional LCT alias. It adds one code repository to the same index and requires a graph MCP restart after success.
- The configured prefix can rename these servers. `python -m lct.entrypoint local-mcp --config <path>` remains a direct stdio entry point for the supplemental server.

CGR owns graph construction, Jedi-based Python semantics, code snippet extraction and Qdrant storage. LCT adds the Voyage document and query adapter, language-specific glossary normalization, BM25, and ranking. Use Chinese terms for `search_docs` and English terms for code searches. The `mode` argument selects dense, sparse, or hybrid code search. Voyage profiles default to dense. Legacy UniXcoder profiles default to hybrid.

`tests/test_cgr_retrieval.py` contains focused offline tests for lexical changes, ranking and registration. `tools/cgr_codex_smoke.py` is an optional live Codex MCP probe; run it only with a prepared local installation and index.
