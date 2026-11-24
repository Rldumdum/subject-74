<h1 align="center">Subject 74</h1>

<p align="center">
  <b>A personal AI assistant that remembers everything you give it, and shows you where every answer came from.</b><br/>
  Documents, scans, photos and your own conversations go into one searchable memory. Answers stream back with citations that open the exact page and highlight the passage. Type or talk: Whisper hears you, Deepgram answers out loud.
</p>

<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white">
  <img alt="MongoDB Atlas Vector Search" src="https://img.shields.io/badge/MongoDB-Atlas%20Vector%20Search-47A248?logo=mongodb&logoColor=white">
  <img alt="LiveKit voice" src="https://img.shields.io/badge/Voice-LiveKit%20%C2%B7%20Whisper%20%C2%B7%20Deepgram-1F1F1F">
  <img alt="Next.js 16" src="https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white">
  <img alt="Claude" src="https://img.shields.io/badge/LLM-Claude-D97757">
  <img alt="Tests" src="https://img.shields.io/badge/tests-54%20passing-2ea44f">
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/hero-dark.png">
  <img alt="Subject 74 answering a question from a text PDF and a scanned memo. The cited passage is highlighted on the scanned page." src="docs/screenshots/hero-light.png">
</picture>

<p align="center"><sub>One question, two sources: a text PDF and a <b>scanned memo read with OCR</b>. Clicking a citation opens the scan with the passage highlighted.</sub></p>

---

## Why it's interesting

Most RAG demos embed some text and paste the top results into a prompt. Subject 74 is built around the parts that matter when people rely on the answers:

| Problem | What Subject 74 does |
|---|---|
| **Models invent citations and page numbers** | The model only ever cites *paragraph IDs* it was given. The server maps each ID to the stored paragraph, its page and its position, and drops anything out of range. Page numbers are never written by the model. |
| **Scanned PDFs are invisible to text extraction** | Image-only pages are rendered and read with local OCR. Figures and photos are captured and stored, and their text is embedded with its **position on the page**, so the viewer highlights the exact region of a scan. |
| **"X, and what about Y?" loses half the answer** | Multi-part questions are split. Each part is retrieved and reranked on its own, so a passage that answers only one part isn't dropped. |
| **Questions the documents can't answer** | A cross-encoder relevance floor keeps unrelated chunks away from the model, and the prompt requires it to say what's missing instead of guessing. |
| **Assistants forget** | Every exchange becomes a memory chunk. A new conversation can recall "what I told you last week" and cite the conversation it came from. Deleting a conversation erases that memory. |
| **One customer must never see another's data** | Tenant-owned collections are only reachable through a tenant-scoped handle that injects `tenant_id` into every filter, insert, aggregation and the **`$vectorSearch` pre-filter**, and refuses a foreign tenant id. Application code never writes a tenant filter by hand, and tests check isolation at the data layer. |
| **Embeddings that quietly don't match** | Asymmetric models need instructions (`Represent this sentence…` for BGE, `query:`/`passage:` for E5, `search_query:` for Nomic) that fastembed doesn't add; Subject 74 applies them per model family. Vectors are stored as packed float32 BSON, the database records which model and prefix scheme produced them and refuses to mix spaces (`subject74 reembed` migrates), and passages that overflow the model's 512-token window are logged. |
| **Talking, not typing** | Push-to-talk dictation uses **Whisper on Groq's free tier** (large-v3-turbo, sub-second), falling back to **local Whisper** when rate-limited or offline. **Talk** starts a **LiveKit** call *inside the chat*: no overlay, you can keep typing, and spoken turns stream into the conversation. Deepgram Nova-3 (or Whisper) hears you, the turn goes through the same chat, retrieval, citations, tools and memory as typed chat, and **Deepgram Aura** speaks the answer. Spoken turns are saved and remembered like any other, including answers you talk over. |
| **Dead air on a call** | While an answer is on its way she chats casually about your question: a fast model on Groq (`SUBJECT74_VOICE_SMALLTALK_MODEL`, ~0.8 s) writes a few easygoing lines, with canned ones as the fallback, plus "let me check your notes" when she searches and "okay, opening that now" when she uses a tool. Each line goes out only once the previous one should have been said, so when the answer arrives she finishes her sentence and bridges in ("Okay, found it. ...") instead of jumping in or making you sit through a backlog. Each line and each answer sentence is flushed to the TTS on its own, so speech starts ~2.8 s after you stop talking instead of after the whole answer. |
| **An assistant that does things** | Besides search, the model gets action tools: **update what she knows about you** (your name, facts to remember or forget), **create artifacts** (self-contained HTML pages, Markdown documents, SVG, code files) and **PDFs** (rendered from Markdown with fpdf2), shown as cards in the chat that open in a side panel (HTML runs in a sandboxed iframe with an opaque origin) or download through signed links. For the machine's owner only (`SUBJECT74_HOST_TOOLS_USERS`): **open pages in your browser**, **GitHub through the `gh` CLI** (credentials, secrets and deletes blocked) and any **MCP servers** in `mcp.json`, such as Playwright to drive a real browser. MCP servers stay running between turns, so a page opened in one message is still open in the next. |
| **Not every question is a search** | Subject 74 answers from her own knowledge by default and calls a `search_knowledge_base` tool only when the question needs the user's documents, notes or past conversations. She writes the search query herself (resolving "it" and "that module" from the conversation) and can search more than once per answer. |
| **It should know who you are** | After a conversation goes quiet, a background job distils what the user said about themselves (name, studies, work, plans, people, preferences, "remember that…") into a short profile that goes into every prompt. Users can see and edit it in the Knowledge panel. Facts are written without pronouns, so gender is never guessed from a name. |
| **Big documents** | Uploads stream to disk while being hashed (a 58 MB, 120-page PDF uploads in under a second), the limit defaults to 500 MB, and the UI shows live progress ("Pages 97 / 120", "Embedding 1,200 / 5,000"). A heartbeat keeps hour-long OCR jobs from being mistaken for crashed ones. |
| **Boilerplate drowns retrieval** | Running headers, footers and page numbers are detected across pages and stripped before chunking, including OCR's misreadings of them. |

## Features

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/streaming-dark.png" alt="Streaming answer with live status"><br/><b>Streaming answers.</b> A live stage line (searching → reading N sources) appears before the first token, then the text streams in smoothly with inline citation pills. A stop button cancels mid-answer.</td>
    <td width="50%"><img src="docs/screenshots/search-light.png" alt="Command palette search"><br/><b>Ctrl/Cmd + K search.</b> Hybrid search across documents, notes, scans and past conversations, with no LLM call. Or hand the query to Subject 74.</td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/knowledge-light.png" alt="Knowledge panel"><br/><b>Knowledge panel.</b> Drag and drop anywhere: PDF, Word, Markdown, text, PNG/JPG/WebP. Shows indexing status, OCR'd pages, captured images, notes, reindex and delete.</td>
    <td align="center"><img src="docs/screenshots/mobile-light.png" alt="Mobile layout" width="230"><br/><b>Responsive</b>, with light and dark themes that follow the system.</td>
  </tr>
</table>

## Quick start

Requires [uv](https://docs.astral.sh/uv/), Node 20+ with [pnpm](https://pnpm.io), a free **MongoDB Atlas M0** cluster, and either a [Claude Code](https://claude.com/claude-code) login or an Anthropic API key. Docker is optional ([below](#docker)). Voice additionally uses a local LiveKit server (downloaded for you) and, for spoken replies, a [Deepgram](https://deepgram.com) API key.

```bash
# 0. Database: free Atlas M0 (or use the Atlas UI and copy the connection string)
atlas auth login
atlas setup --clusterName subject74 --tier M0 --provider AWS --region AP_SOUTHEAST_1 --skipSampleData
#    put the connection string in .env as SUBJECT74_MONGODB_URI (see .env.example)

# 1. API: http://127.0.0.1:8100
uv sync
uv run subject74 init                                                     # indexes + Atlas Vector Search index
uv run subject74 create-user --tenant personal --email you@example.com   # prints your API key once
uv run subject74 serve

# 2. Web UI: http://localhost:3500
cd web
pnpm install
pnpm dev
```

Open the UI, paste the key, and drop in a PDF.

**Voice** (two more terminals):

```bash
uv run subject74 livekit        # local LiveKit server, dev mode (downloads livekit-server on first run)
uv run subject74 voice-agent    # the voice agent: Whisper/Deepgram STT -> Subject 74 -> Deepgram TTS
```

Then use the mic button in the composer to dictate, or **Talk** for a live voice conversation. Set `DEEPGRAM_API_KEY` in `.env` for spoken replies; without it the agent answers in on-screen text.

On first start the API creates its MongoDB indexes and the Atlas Vector Search index, and downloads the local embedding and reranker models (~150 MB) into `./data/models` (local Whisper `small`, ~460 MB, only if it's used: without a Groq key, or as the fallback). The OCR models ship inside the Python package. Your documents are embedded on your machine. Only the passages relevant to a question are sent to the LLM.

**Choosing the LLM.** By default Subject 74 uses your local **Claude Code** login with no built-in tools, no MCP servers and no project settings; its only tool is Subject 74's own in-process knowledge-base search. That's handy for development. To use the Anthropic API instead, with native citations and lower latency, set in `.env`:

```bash
SUBJECT74_LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
```

### Docker

The same stack also runs in containers. `Dockerfile` builds the backend image (API by default; `voice-agent` and `worker` run from the same image), `web/Dockerfile` builds the UI, and `compose.yaml` adds LiveKit:

```bash
docker compose up --build       # UI http://localhost:3500, API :8100, LiveKit :7880
```

It reads the same `.env`. Two differences from running locally:

- **LLM:** the host's Claude Code login isn't visible inside a container. Run `claude setup-token` and put `CLAUDE_CODE_OAUTH_TOKEN=...` in `.env`, or use the Anthropic API settings above.
- **Data:** uploads, the signing secret and downloaded models live in the `data` volume, not `./data`.

The UI's API URL is baked in at build time (`NEXT_PUBLIC_SUBJECT74_API`, default `http://localhost:8100`); change the build arg in `compose.yaml` when the API lives elsewhere.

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

  embed --> db[("MongoDB Atlas<br/>Vector Search + text index")]

  subgraph ask["Answering"]
    question["Question"] --> split["Split multi-part question"]
    split --> hybrid["Hybrid search per part<br/>$vectorSearch + $text, RRF"]
    hybrid --> rerank["Cross-encoder rerank<br/>+ relevance floor"]
    rerank --> llm["Claude<br/>cites paragraph IDs"]
    llm --> verify["Verify and map to<br/>page / region / conversation"]
    verify --> sse["Streamed answer (SSE)"]
  end

  db --> hybrid
```

- **One store for everything.** Documents, scans and conversation memories are all `sources` → `chunks` in MongoDB. Each search runs Atlas Vector Search (ANN, tenant as a pre-filter) and a compound text index (`tenant_id` + context/body) concurrently and fuses them with reciprocal rank fusion. The keyword leg deliberately uses the built-in text index rather than a second Atlas Search index, because the free M0 tier allows only three search indexes per cluster. The current conversation's own memory is excluded because it's already in the prompt.
- **Citations by construction.** With the Anthropic API, chunks are sent as `search_result` blocks and Claude's native citations return block indexes. With Claude Code, paragraphs are labelled `[S2.3]` and a streaming parser recovers the labels even when they're split across tokens. Both paths feed the same verification step.
- **Durable background work.** Ingestion and memory indexing run on a MongoDB job queue (atomic `findOneAndUpdate` claims, retries with backoff, heartbeats, stale-job recovery), so uploads return immediately and survive restarts. Re-ingesting writes a new chunk generation before deleting the old one, so a document stays searchable while it's reindexed.
- **Voice is a thin front-end.** The LiveKit agent authenticates with a short-lived HMAC grant (never the API key) and sends each utterance to `POST /api/chat` with `voice: true`, which switches to a faster model and a spoken style. Citations are stripped from the audio and pushed to the screen over the room's data channel.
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
| API | Python 3.12, FastAPI, PyMongo async, SSE | Async streaming, and the best document-processing ecosystem |
| Storage | MongoDB Atlas (M0 free tier): Vector Search, text index, job queue | Vectors, keyword search and data in one managed database; original files stay on local disk |
| Voice | LiveKit Agents + local LiveKit server, Whisper (Groq or faster-whisper), Deepgram Aura (TTS) / Nova-3 (optional STT), Silero VAD | Real-time WebRTC audio; Groq-hosted Whisper when `GROQ_API_KEY` is set, local otherwise |
| Retrieval | `bge-small-en-v1.5` embeddings + `ms-marco-MiniLM` cross-encoder (fastembed / ONNX) | Runs locally on CPU, so nothing is sent out to be indexed |
| OCR | RapidOCR (PP-OCRv4, ONNX) + PDFium rendering | Pip-installable, models bundled, no system dependencies |
| LLM | Claude via the Anthropic API or the Claude Code CLI (`claude-agent-sdk`) | Native citations on the API; zero-setup local development with Claude Code |
| Web | Next.js 16, React 19, Tailwind 4, pdf.js, react-markdown | Streaming UI, in-browser PDF rendering with highlights |

## Project layout

```
src/subject74/
  api/app.py              FastAPI routes, SSE chat, signed file/image links, CORS
  chat.py                 turn orchestration, citation verification and mapping, memory enqueue
  retrieval.py            question splitting, hybrid search, RRF, rerank, interleaving
  ingestion/
    parsers.py            PDF / DOCX / image / text → positioned paragraphs, header removal
    ocr.py                RapidOCR engine, line → paragraph grouping
    chunker.py            section-aware chunking with overlap
    pipeline.py           ingestion jobs (documents and conversation turns)
  adapters/               llm.py (Anthropic API), claude_code.py (Claude Code), embeddings, blob store
  jobs.py                 MongoDB job queue + worker
  db.py                   Mongo client, tenant-scoped collections, indexes, Atlas Vector Search index
  voice/                  whisper.py (STT), agent.py (LiveKit agent), livekit_server.py (local server)
web/src/
  components/subject74-app.tsx   app state and streaming; other components are presentational
  components/pdf-preview.tsx  pdf.js page rendering with citation highlights
  components/voice-mode.tsx   live voice conversation (livekit-client)
  lib/api.ts                  typed API client and SSE parser
scripts/import_from_postgres.py  one-off import of a Jarvis (Postgres) database
scripts/voice_e2e.py            mic-free voice round trip: a scripted LiveKit participant asks a WAV question, checks STT, RAG answer, citations and spoken audio
tests/                        43 tests: units, end-to-end API on Atlas, real OCR + Whisper, tenant isolation, Groq fallback
```

## API

All routes take `Authorization: Bearer <key>`, except file and image downloads, which use signed links.

| Method | Path | |
|---|---|---|
| `POST` | `/api/chat` | `{message, conversation_id?, voice?}` → SSE: `meta`, `status` (thinking / searching / tool + label / answering), `sources`, `delta`, `citation`, `artifact`, `done` / `error` |
| `GET` | `/api/artifacts/{id}` | a file Subject 74 made: metadata, content (text kinds) and a short-lived signed URL (`&download=true` for an attachment) |
| `GET` / `PUT` | `/api/profile` | what Subject 74 knows about you: `{name, facts}`; edits stick |
| `POST` | `/api/transcribe` | multipart `audio` (webm/ogg/wav/mp3/m4a) → `{text, language, duration, engine}` with Whisper (Groq, or local as fallback) |
| `POST` | `/api/voice/session` | `{conversation_id?}` → LiveKit `{url, token, room}`; the Subject 74 agent is dispatched into the room |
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
| `SUBJECT74_LLM_PROVIDER` | `claude-code` | or `anthropic` (needs `ANTHROPIC_API_KEY`) |
| `SUBJECT74_LLM_MODEL` / `SUBJECT74_LLM_EFFORT` | `claude-opus-5-5` / `medium` | |
| `SUBJECT74_MONGODB_URI` / `SUBJECT74_MONGODB_DB` | *(required)* / `subject74` | Atlas connection string |
| `SUBJECT74_EMBED_MODEL` / `SUBJECT74_EMBED_DIM` | `BAAI/bge-small-en-v1.5` / `384` | after changing, run `subject74 reembed` |
| `GROQ_API_KEY` / `SUBJECT74_STT_PROVIDER` | *(none)* / `auto` | free key at console.groq.com; `auto` uses Groq when the key is set, else local Whisper |
| `SUBJECT74_WHISPER_MODEL` / `SUBJECT74_WHISPER_DEVICE` | `small` / `cpu` | `base` is faster; `cuda` needs CUDA 12 cuBLAS + cuDNN 9 |
| `DEEPGRAM_API_KEY` | *(none)* | spoken replies (Aura); `SUBJECT74_VOICE_STT=deepgram` also uses it for hearing |
| `SUBJECT74_LIVEKIT_URL` / `_API_KEY` / `_API_SECRET` | local dev server | LiveKit Cloud works too |
| `SUBJECT74_MAX_UPLOAD_MB` | `500` | uploads stream to disk, so this is a policy limit, not a memory one |
| `SUBJECT74_RERANK_MIN_SCORE` | `-6.0` | relevance floor; chunks below it never reach the model |
| `SUBJECT74_OCR_ENABLED` | `true` | tune with `SUBJECT74_OCR_DPI`, `SUBJECT74_OCR_MIN_SCORE`, `SUBJECT74_FIGURE_MIN_PX` |
| `SUBJECT74_MONTHLY_TOKEN_BUDGET` | `0` (unlimited) | per-tenant token cap, checked before each call |
| `SUBJECT74_DATA_DIR` | `data` | uploads, models and the LiveKit binary (git-ignored) |
| `SUBJECT74_HOST_TOOLS_USERS` | `[]` | emails of accounts that may use this machine's browser, `gh` login and MCP servers, e.g. `["you@example.com"]` |
| `SUBJECT74_MCP_CONFIG` | `mcp.json` | MCP servers, in the Claude Code / Desktop format; copy [`mcp.example.json`](mcp.example.json) (Playwright, plus Sahod: scanning, auto-apply, prioritize-boards, OnlineJobs.ph points per apply and every `/api` route; needs Node 18+ and Sahod running). Status in `/api/health` |

## CLI

```bash
uv run subject74 create-user --tenant T --email E          # create a tenant and user, print an API key
uv run subject74 serve [--port 8100]                       # API + in-process worker
uv run subject74 worker                                    # standalone worker (scale ingestion separately)
uv run subject74 ingest ./docs --tenant T --email E        # bulk import a folder
uv run subject74 reindex --all --tenant T --email E        # re-read everything (e.g. after enabling OCR)
uv run subject74 init                                      # create indexes, wait for the vector index
uv run subject74 reembed                                   # re-embed all chunks after changing the model
uv run subject74 backfill-memory                           # index any recorded turn that isn't in memory yet
uv run subject74 update-profiles                           # refresh what Subject 74 knows about each user now
uv run subject74 livekit                                   # local LiveKit server (dev mode)
uv run subject74 voice-agent                               # LiveKit voice agent
uv run subject74 transcribe recording.webm                 # check the Whisper setup
```

## Testing

```bash
uv run pytest                    # real Atlas (separate `subject74_test` db, per-test tenants), real OCR + Whisper, fake LLM
cd web && pnpm lint && pnpm build
```

The suite covers chunking and segmentation, header/footer detection, OCR layout grouping, the streaming citation-marker parser, multi-part retrieval, scanned-PDF ingestion through to a cited answer with its region, signed links, reindexing, streamed uploads and size limits, progress reporting, job heartbeats, conversation memory, **tenant isolation at the data layer and in `$vectorSearch`**, voice grants, the Groq request format and its fallback to local Whisper on rate limits, outages and bad keys, audio resampling, embedding prefixes, and Whisper transcribing a synthesized recording. Tests wait for Atlas Vector Search to catch up after writes (it's eventually consistent, about a second behind).

## Roadmap

- **Describe pictures with a vision model**, so diagrams and photos with no text become searchable by meaning (today they're stored, not described).
- **Evaluation harness** for retrieval recall and citation accuracy against a gold set, run in CI.
- **SSO (OIDC)**, an S3-compatible blob store, and OpenTelemetry/Langfuse tracing for production deployment.
- Keep partial answers when a response is stopped.

---

<sub>Screenshots use synthetic demo data (a generated equipment manual, a generated scanned memo and a sample note).</sub>
