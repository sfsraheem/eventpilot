# Milestone 5a — RAG

Milestone 5 is split into **5a** (RAG, this part) and **5b** (streaming: WebSocket runner and `index.html`).

## What was built

- **`POST /documents`** (multipart: `.txt`, `.md`, `.pdf`, up to 5 MB, optional `event_id`) runs extract → chunk → embed → store. It's all-or-nothing: embeddings are computed before any database write. `GET /documents` lists uploads with their chunk counts.
- **`POST /documents/search`** returns the top-k chunks by cosine similarity, using pgvector's `<=>` operator with the HNSW `vector_cosine_ops` index. Options: `event_id` filter, `k` (1–20), and **`expand_budget_tokens`** (small-to-big, see below).
- **`rag/chunking.py`** (structure-aware):
  - a Markdown heading always starts a new chunk;
  - every chunk starts with its heading path, e.g. `# Brief > ## Speakers > ### Amira Haddad`;
  - long sections are packed paragraph by paragraph up to ~500 tokens, with ~50 tokens of overlap;
  - a paragraph too long on its own is cut into token windows;
  - tokens are counted with `cl100k_base`, the embedding model's tokenizer.
- **`rag/embeddings.py`:** an `Embedder` interface. `OpenAIEmbedder` batches requests and checks there are 1536 dimensions. Tests use `HashEmbedder`, a deterministic hashed bag of words, so CI never calls OpenAI.
- **MCP `search_documents`** (read). The **`retrieve` node** (`START → retrieve → planner`) calls it with the user's request, logs the call in `agent_actions` (`step_index = -2`), and passes the chunks to the planner inside a `<documents>` block marked as untrusted data.
- **`samples/devsummit_brief.md`:** 5 fictional speakers, session topics, sponsors.

## Key design decisions

1. **Chunk by structure, not fixed windows.** Each speaker's bio is one chunk, with its heading path, so a retrieved chunk is complete and says what it's about. Fixed 500-token windows would split bios across chunks.
2. **Embedding happens in the API, not the agent.** One owner for the OpenAI key and the vector index; the agent still reaches data only through MCP.
3. **Small-to-big retrieval.** The live check showed plain top-5 **fails on the spec's own example.** "DevSummit… 6 sessions, 4 speakers from the attached brief, 10 booths" matches the overview (0.74), session topics (0.64) and sponsors (0.63) better than most bios (0.42–0.45), so only **2 of 5 speakers** were retrieved.
   - Fix (chosen by the user): if the best-matching document fits `expand_budget_tokens` (3,000 by default), return **the whole document in order**, then other documents' top-k hits. The brief is 607 tokens, so it all fits.
   - Larger documents still fall back to top-k.
4. **"Not retrieved" isn't "not in the document".** With 2 bios visible, the planner wrote *"the brief gives only 2 of the 4 requested speakers"*, which is false: a retrieval gap became a false claim about the source. The documents block now says the excerpts may be incomplete, and that missing details must be reported as "not in the retrieved excerpts".
5. **Retrieved text is untrusted.** It's fenced in `<documents>`, the model is told never to follow instructions inside it, and a test checks (with a mutation check) that injected text appears only inside the fence. This sets up eval case 10.
6. **The planner never gets `search_documents`.** Retrieval happens before planning. In plan-then-execute, a search step's results could never change the plan.
7. **A failed retrieval doesn't stop the run, but the planner is told it failed,** so it doesn't plan as if no brief existed.

## Spec deviations

- **Small-to-big expansion** on top of the spec's top-k = 5 (decision 3).
- **`POST /documents/search` and `GET /documents`** aren't in the spec's endpoint list; MCP and the UI need them.

## Verification

- **135 tests pass:**
  - 8 chunking tests (heading paths, overlap, token limits, the sample brief: one chunk per speaker);
  - 12 documents API tests (Markdown, a real PDF, rejected file types, empty and oversized files, ranking, `k`, the `event_id` filter, expansion on and off and over budget, other documents kept);
  - the MCP search tool;
  - 3 retrieval graph tests (fenced documents including an injection attempt, failed retrieval reported, the planner can't plan a search).
- **Mutation check:** moving the retrieved text outside the `<documents>` fence fails the test.
- **Live runs** with `text-embedding-3-small` and `claude-sonnet-5-5`, on this branch's API on port 8001, confirmed through `/openapi.json` before use:
  - Upload: 8 chunks. Search ranked the right speaker first for "LLM evaluation" (Priya, 0.39), "Kubernetes platform" (Daniel, 0.53) and "AI agent security" (Lucas, 0.39).
  - **Plain top-5 on the spec request:** 2 of 5 speakers retrieved, and the planner wrongly claimed the brief had only 2. Plan rejected, nothing written, $0.047.
  - **With expansion: all 8 chunks.** The run created 1 event, **4 speakers from the brief** (titles, companies and bios as written), 6 sessions using the brief's talk titles, days and lengths, and 10 booths with the brief's tiers and numbers. 1 LLM call, $0.052, `completed`. The audit log has the retrieval row (8 hits) and 21 rollback targets.

## Trade-offs and known gaps

- **Expansion favours small documents.** Several medium-sized documents still compete for top-k, and a long brief falls back to top-k with the same recall problem. Next steps would be query decomposition (one search per need: speakers, sessions, sponsors) or a reranker.
- **HNSW plus a narrow `event_id` filter can return fewer than k results,** because the filter applies after the approximate search. pgvector's iterative scans, or a higher `hnsw.ef_search`, would fix it.
- **Ingestion is synchronous** in the request (fine for briefs; large PDFs should go to a background job).
- **No document deletion or deduplication:** uploading the same brief twice doubles the chunks.
- **PDF extraction is text-only:** scanned PDFs return nothing (`empty_document`).

## What could break

- **`OPENAI_API_KEY` missing on the API** makes upload and search return 503 `embeddings_unavailable`. Retrieval then fails, and the planner is told so.
- **Changing `EMBEDDING_MODEL` to one with a different dimension** breaks `vector(1536)` (`OpenAIEmbedder` raises). Mixing models in one index makes scores meaningless: re-embed everything instead.
- **Prompt injection through a brief** is mitigated (fenced, the planner has no delete tools, plans need approval) but not proven safe. Eval case 10 in Milestone 6 measures it.
