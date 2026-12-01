---
title: Sweden Tax RAG
emoji: ⚖️
colorFrom: blue
colorTo: green
sdk: docker
app_port: 7860
pinned: false
license: apache-2.0
---

# Sweden Tax RAG Service

Swedish Tax Bench is an independent research interface for Swedish tax legislation. It returns the relevant statutory provision, the indexed source date, and a link to the official text. The application runs locally or in a single Docker container.

- Localized research workspace with Swedish originals and English or Turkish machine translations.
- Chroma vectors and Fernet-encrypted SQLite chunks.
- Verified index releases with atomic activation and rollback.

The bundled corpus covers selected Swedish statutes and regulations. The public workspace provides legal information for research. Its institutional directory links to external sources, including court decisions and agency guidance.

## Architecture

```text
Gradio workspace → scoped legal research endpoint → SFS retrieval
                                                       │
                               ┌───────────────────────┴─────────────────────┐
                               │                                             │
                      Exact citation and date                       Natural-language search
                      Provision version catalog                     FTS5 BM25 + Chroma vectors
                               │                                             │
                               └───────────────────────┬─────────────────────┘
                                                       │
                             Decrypt matching SQLite chunks and reassemble provisions
                                                       │
                             Original or checked machine translation + official source
```

The default `sfs` profile serves source-linked findings without a generative answer model. For a dated search, it requires an indexed version that covers the requested interval. Chroma stores embeddings and metadata. The document store encrypts chunks with Fernet, and the public corpus snapshot separately supplies the in-memory full-text index. See [retrieval](src/engine/sfs_search.py), [presentation](src/services/legal_research.py), and [release management](src/pipelines/vector_ingest/sfs_release.py).

## Deploy on Hugging Face Spaces

### 1. Create Space

- Create a **Docker Space**.
- Use the repository's root `Dockerfile`.

### 2. Required secrets

- `MASTER_ENCRYPTION_KEY`

Keep the same encryption key across restarts and releases. The default SFS profile uses public models.

### 3. Persistence

Mount persistent storage at `/data` to retain releases in `/data/sfs_data` and cached models in `/data/huggingface`. The first startup downloads the embedding model and builds the bundled corpus if the release directory is empty. To publish a refreshed corpus on a persistent deployment, run `--index-only` against the same data directory before restarting the app.

## Local Run (No Docker)

### Swedish Tax Law dataset

From the repository root, run the research interface with the expanded index:

```bash
bash scripts/run_swedish_tax_law.sh
```

Open [localhost:7860](http://localhost:7860). The script uses the project's `.venv` and reads the encryption settings from `.env`. On the first run it embeds the corpus with multilingual MiniLM, verifies both index stores, and publishes a release under `docker/sfs_data/`. It uses the model under `docker/llm_models/` when available and downloads the pinned revision on a fresh setup. Later starts open the active release. [Multilingual MiniLM revision](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/tree/e8f8c21)

The language selector in the header controls the entire interface, voice input, and results. Swedish shows the original provision. English and Turkish show a single machine translation alongside the official source link. If a translation fails the numeric check or the model is unavailable, the result retains its official source link and shows a message in the selected language. The app reassembles provisions split across multiple chunks and caches repeated translations. [Swedish-to-English model](https://huggingface.co/Helsinki-NLP/opus-mt-sv-en/tree/a66266b25c226b4666d58f8b8c1ee62a74386cfc) · [English-to-Turkish model](https://huggingface.co/Helsinki-NLP/opus-mt_tiny_eng-tur/tree/daadff27d04f77a1f37b43ab4983ee50468ea7d7)

The launcher uses `docker/llm_models/opus-mt-sv-en/` and `docker/llm_models/opus-mt_tiny_eng-tur/` when present. Otherwise it loads the corresponding pinned weights on first use. Install `requirements.txt` for the SentencePiece tokenizer. Dictation uses the browser's on-device speech recognition when the selected language is supported. The user reviews the transcript before submitting it. The application has no audio upload endpoint. [Web Speech API](https://webaudio.github.io/web-speech-api/)

[swedish-tax-law.jsonl](example-dataset/swedish-tax-law.jsonl) contains 10,041 chunks from 15 Swedish statutes and regulations. This includes 1,251 chunks of transitional provisions, 19 annex chunks, and 7 chunks of verified earlier provision versions. Core topics include income tax, VAT, tax procedure, payroll contributions, nonresident tax, property, excise duties, and corporate top-up tax. The [Sveriges riksdag open data feed](https://www.riksdagen.se/sv/dokument-och-lagar/riksdagens-oppna-data/) supplies the consolidated text.

Search combines one vector query with BM25 over titles, headings, and the original provision text. Exact references resolve directly. Try `2023:200 9 kap. 2 §`, `What was the VAT rate on food on 2026-03-31?`, `1999:1229 42 kap. 48 § as of 2025-12-31`, `Övergångsbestämmelser 2026:118`, or `Bilaga 67 i 1999:1229`.

The snapshot is dated 2026-11-24. Results show the source date and known effective dates. Historical coverage includes the standard and food VAT provisions from the 2023 Act's effective date, and the ISK deduction from 2025 onward within the snapshot. Dates can use ISO format or Swedish, English, and Turkish month names. A month or year requires the same version to cover the entire period. Other periods and dates beyond the snapshot receive a coverage message. Transition and annex searches show the source text, including any applicability conditions stated there. [Original VAT Act, p. 44](https://svenskforfattningssamling.se/sites/default/files/sfs/2023-04/SFS2023-200.pdf#page=44) · [ISK amendment](https://svenskforfattningssamling.se/sites/default/files/sfs/2024-11/SFS2024-1132.pdf#page=1)

For a refreshed snapshot, build and publish the corpus. For a past snapshot, pass `--source-dir` with the official HTML archived for that date. Publication reuses embeddings for matching chunk IDs and unchanged normalized text when the model and normalizer still match. Both stores pass verification before activation. A running process stays pinned to its startup release.

```bash
.venv/bin/python scripts/build_swedish_tax_dataset.py --as-of "$(TZ=Europe/Stockholm date +%F)"
bash scripts/run_swedish_tax_law.sh --index-only
bash scripts/run_swedish_tax_law.sh --status
bash scripts/run_swedish_tax_law.sh --verify
bash scripts/run_swedish_tax_law.sh
```

To return to the previous managed publication, run `bash scripts/run_swedish_tax_law.sh --rollback` and restart the app. The previous slot becomes available after publishing a second distinct release. `SFS_DATA_ROOT` and `SFS_DATASET` override the runtime directory and input file.

### Measure concurrent local requests

The harness starts an isolated loopback server using the active release and shuts it down at the end. It checks cited answers, expected coverage refusals, and translations while measuring client-observed latency through the HTTP queue.

```bash
.venv/bin/python scripts/benchmark_sfs.py --requests 72 --concurrency 1 4 8
.venv/bin/python scripts/benchmark_sfs.py --requests 72 --concurrency 1 4 8 --rate 5
.venv/bin/python scripts/benchmark_sfs.py --requests 3601 --concurrency 8 --rate 4
.venv/bin/python scripts/benchmark_sfs.py --cold --concurrency 8
```

### Local setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -e .

export MASTER_ENCRYPTION_KEY="<your_fernet_key>"
bash scripts/run_swedish_tax_law.sh
```

The local launcher binds to `127.0.0.1:7860` by default.

Use Python 3.12, the same version as the Docker image. On Ubuntu, if an existing `.venv` was created with `/usr/bin/python3.12` but now runs a different version after `/usr/bin/python3` changed, restore the link to use the packages already installed for 3.12:

```bash
ln -sfnT /usr/bin/python3.12 .venv/bin/python3
.venv/bin/python --version
```

Generate a Fernet key:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## Local Docker Run

```bash
docker build -t sweden-tax-rag:hf .
docker run --rm -p 127.0.0.1:7860:7860 \
  -e MASTER_ENCRYPTION_KEY \
  -v sweden-tax-rag-data:/data \
  sweden-tax-rag:hf
```

Export `MASTER_ENCRYPTION_KEY` in the shell before running Docker. Append `--status`, `--verify`, `--index-only`, or `--rollback` to the image name and reuse the same volume to manage releases. To publish a refreshed corpus from a bind mount, set `SFS_DATASET` to the file's path inside the container or rebuild the image with the refreshed corpus.

Set `SFS_RUNTIME_PROFILE=legacy` to run the original demo profile. `SEED_ON_STARTUP`, `SEED_DATASET`, `LLM_*`, and gated model credentials apply to that profile.

## Active Configuration

Environment variables actively used by runtime code (`src/core/config.py`, `src/core/security.py`) and startup script (`scripts/entrypoint.sh`):

| Variable | Required | Purpose |
|---|---|---|
| `MASTER_ENCRYPTION_KEY` | Yes | Fernet key for encrypted chunk storage |
| `SFS_DATA_ROOT` | No | Release and frozen embedding directory (`docker/sfs_data` locally, `/data/sfs_data` in Docker) |
| `SFS_DATASET` | No | Corpus JSONL used for an explicit publication or the first startup |
| `SFS_EMBEDDING_PATH` | No | Local model directory to freeze when publishing a release |
| `SFS_TRANSLATION_MODEL` | No | Local Swedish-to-English model directory |
| `SFS_TURKISH_MODEL` | No | Local English-to-Turkish model directory |
| `SFS_OPERATOR_NAME` | For public deployment | Legal name of the service operator shown in the legal notices |
| `SFS_PRIVACY_EMAIL` | For public deployment | Privacy contact address shown in the privacy notice |
| `LEGAL_EMBLEMS_DIR` | No | Local directory of cleared institutional emblems as PNG or WebP |
| `SFS_RUNTIME_PROFILE` | No | Docker launcher profile, defaults to `sfs` |
| `SFS_RESEARCH_CONCURRENCY` | No | SFS request workers, from 1 to 4 and defaulting to 4 |
| `HUGGING_FACE_HUB_TOKEN` | For gated models | Auth for gated model download |
| `API_PORT` | No | Gradio port (default `7860`) |
| `LLM_MODEL_PATH` | No | HF repo id or local model path |
| `LLM_DEVICE` | No | `auto`, `cpu`, `cuda`, `mps` |
| `LLM_EAGER_LOAD` | No | Load model at startup |
| `LLM_USE_INT8` | No | Enable INT8 quantization path |
| `LLM_MAX_NEW_TOKENS` | No | Generation token cap |
| `LLM_TEMPERATURE` | No | Generation temperature |
| `EMBEDDING_MODEL` | No | SentenceTransformer model |
| `EMBEDDING_DEVICE` | No | Embedding device |
| `CHROMA_PERSIST_DIR` | No | Chroma persistence directory |
| `CHROMA_COLLECTION_NAME` | No | Chroma collection name |
| `CHROMA_DISTANCE` | No | Chroma distance metric |
| `SQLITE_DB_PATH` | No | SQLite DB path |
| `CHUNK_SIZE` | No | Chunk size for raw ingest splitting |
| `CHUNK_OVERLAP` | No | Chunk overlap for raw ingest splitting |
| `RETRIEVAL_TOP_K` | No | Final context count target |
| `RETRIEVAL_FETCH_K` | No | Candidate fetch size before filtering |
| `RETRIEVAL_MAX_DISTANCE` | No | Retrieval distance threshold |
| `MAX_CONTEXT_CHUNKS` | No | Max contexts sent to LLM |
| `MAX_CONTEXT_CHARS` | No | Max context chars sent to LLM |
| `SPACE_ID`, `SPACE_HOST` | No | HF detection for defaults |
| `SEED_ON_STARTUP` | No | Enable/disable startup seeding |
| `SEED_DATASET` | No | Seed file path override (default `/app/example-dataset/chunks.jsonl`) |

Note: `.env.example` includes additional legacy keys that are not consumed by this branch runtime.

### Public-facing legal notices

The footer includes localized terms of use and a privacy notice. Before a public release, identify the service operator and review the terms and privacy notice against the actual deployment. Record the purposes and legal basis for personal-data processing, hosting and other recipients, any international transfers, log retention periods, and contact information for privacy requests. The interface labels the service as independent and links to the Ministry of Justice's official website. Obtain applicable permission before using official Swedish insignia in branding. [GDPR Article 13](https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng#art_13) · [Swedish National Archives guidance](https://riksarkivet.se/arkivera-och-forvalta/heraldik-och-statssymboler/anvanda-officiella-beteckningar)

The source directory links to each institution and displays that institution's emblem when a cleared image is supplied. Use filenames such as `se-justice.png` or `se-hfd.webp` under `LEGAL_EMBLEMS_DIR`, up to 512 KiB each. The source cards otherwise show their source-type icons. The complete ID list and official policy links are in [the jurisdiction catalog](src/legal/catalog.py). [Riksdag reuse conditions](https://www.riksdagen.se/sv/dokument-och-lagar/riksdagens-oppna-data/anvandarstod/anvandningsvillkor/) · [Skatteverket trademark conditions](https://www.skatteverket.se/omoss/pressochmedia/logotyper.4.18e1b10334ebe8bc80005771.html)

## Data Ingest

### A) Raw documents JSONL (`text` required)

```bash
python scripts/ingest_documents_jsonl.py \
  --input documents.jsonl \
  --reset-all \
  --fail-on-skip
```

Expected row:

```json
{"doc_id":"vat_doc","title":"VAT note","text":"..."}
```

### B) Pre-chunked dataset pipeline

```bash
python src/pipelines/vector_ingest/pipeline_cli.py \
  --input example-dataset/chunks.jsonl \
  --apply \
  --reset-chroma-collection
```

Pipeline stages:
1. `dataset_validator.py`
2. `dataset_normalizer.py`
3. `ingest_precheck.py`
4. `chunk_ingest_runner.py`

Reset and reconciliation options require `--apply` and a complete, valid input. A limited run can upsert a sample without resetting or reconciling the stores. Run the ingest and retrieval regression suite with `.venv/bin/python -m unittest discover -s tests -v`.

## Legacy Startup Seeding

`scripts/entrypoint.sh`:
- Runs seeding once per dataset hash using marker file `/data/.seeded_<sha256>`.
- Seeding upserts the dataset and preserves other records in the mounted stores.
- Defaults:
  - HF Space: `SEED_ON_STARTUP=false`
  - Local/non-HF: `SEED_ON_STARTUP=true`
- Launches the app with `python -m src.api.main`.

## Troubleshooting (HF Blank Page)

If Space loads but UI appears blank:
1. Check browser console for `Mixed Content` or `assets/*.js 404`.
2. Ensure HTTPS rendering in Space iframe context.
3. Rebuild Space and hard refresh.

## Current Layout

```
.
├── Dockerfile
├── scripts/
│   ├── entrypoint.sh
│   └── ingest_documents_jsonl.py
├── src/
│   ├── api/main.py
│   ├── core/
│   ├── db/
│   ├── engine/
│   ├── frontend/app.py
│   ├── pipelines/vector_ingest/
│   └── services/chunk_ingest_service.py
├── example-dataset/chunks.jsonl
├── requirements/
│   ├── base.in
│   ├── ml.in
│   └── ui.in
└── .env.example
```

## Security Notes

- Raw text is intentionally not stored in Chroma metadata.
- The SQLite document store uses Fernet encryption. The bundled public source text and the frozen corpus copy remain readable on disk. Keep any private corpus out of the public SFS profile.
- If runtime host/process is compromised, secrets can still be exposed.

## License

The code is Apache-2.0. See [`LICENSE`](LICENSE). The legislative dataset is derived from the [Swedish Parliament's open data](https://www.riksdagen.se/sv/dokument-och-lagar/riksdagens-oppna-data/) and selected documents from the [Swedish Code of Statutes](https://svenskforfattningssamling.se/). The JSONL records identify the source of each provision. See the [Parliament's open-data terms](https://www.riksdagen.se/sv/dokument-och-lagar/riksdagens-oppna-data/anvandarstod/anvandningsvillkor/).
