<h1 align="center">Jarvis</h1>

<p align="center">
  <b>A personal AI assistant that remembers everything you give it, and shows you where every answer came from.</b><br/>
  Documents, scans, photos and your own conversations go into one searchable memory. Answers stream back with citations that open the exact page and highlight the passage.
</p>

<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white">
  <img alt="Postgres + pgvector" src="https://img.shields.io/badge/Postgres-pgvector-4169E1?logo=postgresql&logoColor=white">
  <img alt="Next.js 16" src="https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white">
  <img alt="Claude" src="https://img.shields.io/badge/LLM-Claude-D97757">
  <img alt="Tests" src="https://img.shields.io/badge/tests-27%20passing-2ea44f">
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/hero-dark.png">
  <img alt="Jarvis answering a question from a text PDF and a scanned memo. The cited passage is highlighted on the scanned page." src="docs/screenshots/hero-light.png">
</picture>

<p align="center"><sub>One question, two sources: a text PDF and a <b>scanned memo read with OCR</b>. Clicking a citation opens the scan with the passage highlighted.</sub></p>

---

## Why it's interesting

Most RAG demos embed some text and paste the top results into a prompt. Jarvis is built around the parts that matter when people rely on the answers:

| Problem | What Jarvis does |
|---|---|
| **Models invent citations and page numbers** | The model only ever cites *paragraph IDs* it was given. The server maps each ID to the stored paragraph, its page and its position, and drops anything out of range. Page numbers are never written by the model. |
| **Scanned PDFs are invisible to text extraction** | Image-only pages are rendered and read with local OCR. Figures and photos are captured and stored, and their text is embedded with its **position on the page**, so the viewer highlights the exact region of a scan. |
| **"X, and what about Y?" loses half the answer** | Multi-part questions are split. Each part is retrieved and reranked on its own, so a passage that answers only one part isn't dropped. |
| **Questions the documents can't answer** | A cross-encoder relevance floor keeps unrelated chunks away from the model, and the prompt requires it to say what's missing instead of guessing. |
| **Assistants forget** | Every exchange becomes a memory chunk. A new conversation can recall "what I told you last week" and cite the conversation it came from. Deleting a conversation erases that memory. |
| **One customer must never see another's data** | Tenant isolation is enforced by **Postgres row-level security**, not just `WHERE` clauses. The API runs as a role that can't bypass it, and tests check it at the SQL level. |
| **Big documents** | Uploads stream to disk while being hashed (a 58 MB, 120-page PDF uploads in under a second), the limit defaults to 500 MB, and the UI shows live progress ("Pages 97 / 120", "Embedding 1,200 / 5,000"). A heartbeat keeps hour-long OCR jobs from being mistaken for crashed ones. |
| **Boilerplate drowns retrieval** | Running headers, footers and page numbers are detected across pages and stripped before chunking, including OCR's misreadings of them. |

## Features

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/streaming-dark.png" alt="Streaming answer with live status"><br/><b>Streaming answers.</b> A live stage line (searching → reading N sources) appears before the first token, then the text streams in smoothly with inline citation pills. A stop button cancels mid-answer.</td>
    <td width="50%"><img src="docs/screenshots/search-light.png" alt="Command palette search"><br/><b>Ctrl/Cmd + K search.</b> Hybrid search across documents, notes, scans and past conversations, with no LLM call. Or hand the query to Jarvis.</td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/knowledge-light.png" alt="Knowledge panel"><br/><b>Knowledge panel.</b> Drag and drop anywhere: PDF, Word, Markdown, text, PNG/JPG/WebP. Shows indexing status, OCR'd pages, captured images, notes, reindex and delete.</td>
    <td align="center"><img src="docs/screenshots/mobile-light.png" alt="Mobile layout" width="230"><br/><b>Responsive</b>, with light and dark themes that follow the system.</td>
  </tr>
</table>

## Quick start

Requires [uv](https://docs.astral.sh/uv/), Node 20+ with [pnpm](https://pnpm.io), and either a [Claude Code](https://claude.com/claude-code) login or an Anthropic API key. **No Docker and no database install**: Postgres with pgvector is embedded and starts with the API.

```bash
# 1. API: http://127.0.0.1:8100
uv sync
uv run jarvis create-user --tenant personal --email you@example.com   # prints your API key once
uv run jarvis serve

# 2. Web UI: http://localhost:3500
cd web
pnpm install
pnpm dev
```

Open the UI, paste the key, and drop in a PDF.

On first start the API creates Postgres in `./data/pg` and downloads the local embedding and reranker models (~150 MB) into `./data/models`. The OCR models ship inside the Python package. Your documents are embedded on your machine. Only the passages relevant to a question are sent to the LLM.

**Choosing the LLM.** By default Jarvis uses your local **Claude Code** login as a plain text model: no tools, no MCP servers, no project settings. That's handy for development. To use the Anthropic API instead, with native citations and lower latency, set in `.env`:

```bash
JARVIS_LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
```

## Architecture

```mermaid
flowchart LR
  subgraph ingest["Ingestion (background worker)"]
    up["Upload / note"] --> q[("Job queue")]
    turn["Chat turn"] --> q
    q --> parse["Parse<br/>text layer, OCR, figures"]
    parse --> chunk["Chunk<br/>paragraphs keep page + position"]
    chunk --> embed["Embed locally<br/>bge-small"]
  end

  embed --> db[("Postgres + pgvector<br/>row-level security")]

  subgraph ask["Answering"]
    question["Question"] --> split["Split multi-part question"]
    split --> hybrid["Hybrid search per part<br/>vector + full-text, RRF"]
    hybrid --> rerank["Cross-encoder rerank<br/>+ relevance floor"]
    rerank --> llm["Claude<br/>cites paragraph IDs"]
    llm --> verify["Verify and map to<br/>page / region / conversation"]
    verify --> sse["Streamed answer (SSE)"]
  end

  db --> hybrid
```

- **One store for everything.** Documents, scans and conversation memories are all `sources` → `chunks` in Postgres with pgvector and full-text search. One query searches all of them. The current conversation's own memory is excluded because it's already in the prompt.
- **Citations by construction.** With the Anthropic API, chunks are sent as `search_result` blocks and Claude's native citations return block indexes. With Claude Code, paragraphs are labelled `[S2.3]` and a streaming parser recovers the labels even when they're split across tokens. Both paths feed the same verification step.
- **Durable background work.** Ingestion and memory indexing run on a Postgres job queue (`FOR UPDATE SKIP LOCKED`, retries, stale-job recovery), so uploads return immediately and survive restarts.
- **Ports and adapters.** The embedder, reranker, OCR engine, LLM and blob store sit behind small interfaces. `container.py` is the only place they're wired, which is how tests swap in a fake LLM and why the LLM provider is one setting.

### What happens to a scanned PDF

1. **Text layer first.** `pypdf` extracts text and printed page labels (so "page iv" stays "iv").
2. **Headers and footers removed.** Lines that repeat at page edges are compared by a letters-only signature, so `Unit I Module 1   5` and OCR's `Unit Il Module 363` match.
3. **Scans read with OCR.** Pages with no text but an image are rendered at 200 DPI with PDFium and read by **RapidOCR** (PP-OCRv4, local). Lines are grouped into paragraphs by layout, so a diagram's boxes stay separate and a paragraph stays whole.
4. **Figures captured.** Large images on text pages are cropped, stored and OCR'd. Pictures with no real text keep the image but add nothing to the index.
5. **Stored and embedded.** Every paragraph keeps `page_index`, `page_label`, `origin: "ocr"` and a normalised `bbox`, and becomes part of an embedded chunk. Images go to the blob store and the `assets` table and are served through signed, short-lived URLs.

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| API | Python 3.12, FastAPI, asyncpg, SSE | Async streaming, and the best document-processing ecosystem |
| Storage | Postgres + pgvector + `tsvector`, embedded via `pgserver` | Vectors, keyword search, RLS, queue and data in one database. Point `JARVIS_DATABASE_URL` at a managed Postgres for production |
| Retrieval | `bge-small-en-v1.5` embeddings + `ms-marco-MiniLM` cross-encoder (fastembed / ONNX) | Runs locally on CPU, so nothing is sent out to be indexed |
| OCR | RapidOCR (PP-OCRv4, ONNX) + PDFium rendering | Pip-installable, models bundled, no system dependencies |
| LLM | Claude via the Anthropic API or the Claude Code CLI (`claude-agent-sdk`) | Native citations on the API; zero-setup local development with Claude Code |
| Web | Next.js 16, React 19, Tailwind 4, pdf.js, react-markdown | Streaming UI, in-browser PDF rendering with highlights |

## Project layout

```
src/jarvis/
  api/app.py              FastAPI routes, SSE chat, signed file/image links, CORS
  chat.py                 turn orchestration, citation verification and mapping, memory enqueue
  retrieval.py            question splitting, hybrid search, RRF, rerank, interleaving
  ingestion/
    parsers.py            PDF / DOCX / image / text → positioned paragraphs, header removal
    ocr.py                RapidOCR engine, line → paragraph grouping
    chunker.py            section-aware chunking with overlap
    pipeline.py           ingestion jobs (documents and conversation turns)
  adapters/               llm.py (Anthropic API), claude_code.py (Claude Code), embeddings, blob store
  jobs.py                 Postgres job queue + worker
  db.py                   pool, tenant-scoped transactions, migrations, embedded Postgres
  migrations/             schema, indexes, row-level security policies, grants
web/src/
  components/jarvis-app.tsx   app state and streaming; other components are presentational
  components/pdf-preview.tsx  pdf.js page rendering with citation highlights
  lib/api.ts                  typed API client and SSE parser
tests/                        27 tests: units, end-to-end API, real OCR, tenant isolation
```

## API

All routes take `Authorization: Bearer <key>`, except file and image downloads, which use signed links.

| Method | Path | |
|---|---|---|
| `POST` | `/api/chat` | `{message, conversation_id?}` → SSE: `meta`, `status`, `sources`, `delta`, `citation`, `done` / `error` |
| `POST` | `/api/sources` | multipart upload → `202`, ingested in the background |
| `POST` | `/api/notes` | `{title, text}` |
| `GET` `DELETE` | `/api/sources[/{id}]` | list and status; delete removes chunks, images and the stored file |
| `POST` | `/api/sources/{id}/reindex` | re-run text extraction, OCR, image capture and chunking |
| `GET` | `/api/sources/{id}/assets` | captured images (scanned pages, figures) with OCR text and signed URLs |
| `GET` | `/api/sources/{id}/link` | short-lived signed URL for the original file |
| `POST` | `/api/search` | `{query, k?, kinds?}` → ranked chunks with pages (no LLM) |
| `GET` `PATCH` `DELETE` | `/api/conversations[/{id}]` | list, rename, delete (delete also erases that memory) |
| `GET` | `/api/conversations/{id}/messages` | history with stored citations |
| `GET` | `/api/stats` | counts of documents, chunks and memories |

Interactive docs are at `http://127.0.0.1:8100/docs`.

## Configuration

Everything has a working default. See [`.env.example`](.env.example) for the full list.

| Variable | Default | |
|---|---|---|
| `JARVIS_LLM_PROVIDER` | `claude-code` | or `anthropic` (needs `ANTHROPIC_API_KEY`) |
| `JARVIS_LLM_MODEL` / `JARVIS_LLM_EFFORT` | `claude-opus-5-5` / `medium` | |
| `JARVIS_DATABASE_URL` | *(embedded)* | owner URL for migrations; set `JARVIS_APP_DATABASE_URL` to the restricted runtime role |
| `JARVIS_MAX_UPLOAD_MB` | `500` | uploads stream to disk, so this is a policy limit, not a memory one |
| `JARVIS_RERANK_MIN_SCORE` | `-6.0` | relevance floor; chunks below it never reach the model |
| `JARVIS_OCR_ENABLED` | `true` | tune with `JARVIS_OCR_DPI`, `JARVIS_OCR_MIN_SCORE`, `JARVIS_FIGURE_MIN_PX` |
| `JARVIS_MONTHLY_TOKEN_BUDGET` | `0` (unlimited) | per-tenant token cap, checked before each call |
| `JARVIS_DATA_DIR` | `data` | database, uploads and models (git-ignored) |

## CLI

```bash
uv run jarvis create-user --tenant T --email E          # create a tenant and user, print an API key
uv run jarvis serve [--port 8100]                       # API + in-process worker
uv run jarvis worker                                    # standalone worker (scale ingestion separately)
uv run jarvis ingest ./docs --tenant T --email E        # bulk import a folder
uv run jarvis reindex --all --tenant T --email E        # re-read everything (e.g. after enabling OCR)
uv run jarvis migrate
```

## Testing

```bash
uv run pytest                    # 27 tests, ~40 s: throwaway embedded Postgres, real OCR, fake LLM (no API cost)
cd web && pnpm lint && pnpm build
```

The suite covers chunking and segmentation, header/footer detection, OCR layout grouping, the streaming citation-marker parser, multi-part retrieval, scanned-PDF ingestion through to a cited answer with its region, signed links, reindexing, streamed uploads and size limits, progress reporting, job heartbeats, conversation memory, and **row-level-security isolation checked directly in SQL**.

## Roadmap

- **Describe pictures with a vision model**, so diagrams and photos with no text become searchable by meaning (today they're stored, not described).
- **Evaluation harness** for retrieval recall and citation accuracy against a gold set, run in CI.
- **SSO (OIDC)**, an S3-compatible blob store, and OpenTelemetry/Langfuse tracing for production deployment.
- Keep partial answers when a response is stopped.

---

<sub>Screenshots use synthetic demo data (a generated equipment manual, a generated scanned memo and a sample note).</sub>
