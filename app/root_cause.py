"""
app/root_cause.py
=================
Phase 4d — RAG-based root-cause hypothesis generator.

WHAT THIS MODULE DOES
---------------------
build_rag_index()         : chunks a per-incident "descriptor" string for every
                            ticket, embeds each chunk with Google's embedding
                            model, and stores the vectors in a local
                            ChromaDB collection at data/chroma_db/.
generate_hypotheses(p)    : given a natural-language "pattern" (a tower,
                            category, supplier, or free text), retrieves the
                            TOP_K_RETRIEVAL most similar tickets and asks the
                            LLM to produce a RANKED list of hypotheses, each
                            backed by specific ticket IDs.

IMPORTANT CAVEAT ABOUT TEXT INPUT
---------------------------------
The Kaggle dataset contains ONLY coded fields ("Category 26", "Symptom 72")
and no free-form description or resolution notes. To demonstrate the RAG
pattern faithfully we therefore generate a compact synthesised descriptor
per ticket — priority + tower + supplier + category + sla_status + rough
resolution-time bucket. This is transparent about provenance: the prompts,
the README, and the generated output all make clear that the underlying
text was derived from the fact row, not scraped from free narrative.

INTERVIEW NOTE — WHY 'HYPOTHESES' NOT 'ROOT CAUSE'
--------------------------------------------------
"Root cause identification requires domain expertise and investigation.
The LLM is NOT qualified to make that call — it can only surface PATTERNS
in the retrieved tickets. Framing as 'hypotheses' and forcing the prompt
to cite specific ticket IDs keeps the human in the loop and makes the
output auditable. It's a deliberate guardrail around a high-stakes task."
"""

from __future__ import annotations

import json
import logging
from typing import Dict, List

import pandas as pd

from app import config
from app import llm_client

logger = logging.getLogger("root_cause")


# ---------------------------------------------------------------------------
# 1) Build the per-ticket descriptor
# ---------------------------------------------------------------------------
def _descriptor(row: pd.Series) -> str:
    """
    Turn one row into a short English-ish string the embedder can use.

    The string is ~15-25 tokens — tight enough that Chroma's HNSW index
    stays fast, rich enough that semantic search genuinely works.
    """
    # Rough resolution-time bucket (fast / slow / very slow) gives the
    # embedder a semantic hook independent of the numeric value, which
    # the retriever can then use for "slow tickets in X" queries.
    hours = row.get("resolution_hours")
    if pd.isna(hours):
        bucket = "still open"
    elif hours <= 4:
        bucket = "resolved fast"
    elif hours <= 48:
        bucket = "resolved same week"
    else:
        bucket = "resolved slowly after more than 48 hours"

    return (
        f"Incident {row.get('number', '?')} — priority {row.get('priority', '?')} "
        f"in {row.get('tower', '?')} tower, category {row.get('category', '?')}, "
        f"subcategory {row.get('subcategory', '?')}, handled by "
        f"{row.get('supplier_name', '?')} ({row.get('contract_tier', '?')} tier). "
        f"SLA {row.get('sla_status', '?')}, {bucket}. "
        f"Closed code {row.get('closed_code', '?')}, reassigned "
        f"{int(row.get('reassignment_count', 0) or 0)} time(s)."
    )


# ---------------------------------------------------------------------------
# 2) Build the index
# ---------------------------------------------------------------------------
def build_rag_index(sample_n: int | None = 3000,
                    force: bool = False) -> int:
    """
    Populate the ChromaDB collection with ticket descriptors.

    Args:
        sample_n: if set, embed a random sample of this many tickets.
                  Keeping it modest (2-5k) matters because:
                    (a) the Google embedding API is rate-limited on free
                        tier (~100 requests/min),
                    (b) we only need enough diversity for the retriever
                        to return relevant tickets — 20k would not give
                        meaningfully better answers.
        force:    if True, rebuild the collection even if it already has
                  documents.

    Returns:
        The number of documents written to the collection.
    """
    if not config.PROCESSED_CSV_PATH.exists():
        raise FileNotFoundError(
            f"Run scripts/01_build_dataset.py first — missing "
            f"{config.PROCESSED_CSV_PATH}"
        )
    config.ensure_directories()

    # Lazy-import the vector-store deps so importing this module doesn't
    # force chromadb into every Streamlit page load.
    from langchain_chroma import Chroma

    embeddings = llm_client.get_embeddings()

    # The collection is persistent — Chroma stores SQLite + Parquet under
    # data/chroma_db/. On rebuild we delete the collection first.
    vs = Chroma(
        collection_name=config.CHROMA_COLLECTION_NAME,
        embedding_function=embeddings,
        persist_directory=str(config.CHROMA_DB_DIR),
    )

    existing = vs._collection.count() if hasattr(vs, "_collection") else 0
    if existing > 0 and not force:
        logger.info("Chroma collection already has %d docs — pass force=True to rebuild",
                    existing)
        return existing
    if existing > 0:
        logger.info("Deleting existing collection (%d docs) for rebuild", existing)
        vs.delete_collection()
        vs = Chroma(
            collection_name=config.CHROMA_COLLECTION_NAME,
            embedding_function=embeddings,
            persist_directory=str(config.CHROMA_DB_DIR),
        )

    df = pd.read_csv(config.PROCESSED_CSV_PATH, low_memory=False)
    if sample_n and len(df) > sample_n:
        df = df.sample(n=sample_n, random_state=config.RANDOM_SEED).reset_index(drop=True)
    logger.info("Building descriptors for %d tickets …", len(df))

    texts: List[str] = []
    metadatas: List[Dict] = []
    ids: List[str] = []
    for _, row in df.iterrows():
        texts.append(_descriptor(row))
        metadatas.append({
            "ticket_id": str(row.get("number", "")),
            "priority": str(row.get("priority", "")),
            "tower": str(row.get("tower", "")),
            "supplier": str(row.get("supplier_name", "")),
            "category": str(row.get("category", "")),
            "sla_status": str(row.get("sla_status", "")),
        })
        ids.append(str(row.get("number", "")))

    # Embed in batches. Google embeddings has its own rate limit (~100
    # requests/min free), and one add_texts() call per 100 docs is a
    # sensible trade-off between throughput and quota headroom.
    BATCH = 100
    total = 0
    for i in range(0, len(texts), BATCH):
        vs.add_texts(
            texts=texts[i:i + BATCH],
            metadatas=metadatas[i:i + BATCH],
            ids=ids[i:i + BATCH],
        )
        total += min(BATCH, len(texts) - i)
        if (i // BATCH) % 5 == 0:
            logger.info("  embedded %d / %d …", total, len(texts))

    logger.info("RAG index built: %d docs in collection '%s' at %s",
                total, config.CHROMA_COLLECTION_NAME, config.CHROMA_DB_DIR)
    return total


# ---------------------------------------------------------------------------
# 3) Generate hypotheses
# ---------------------------------------------------------------------------
HYPOTHESIS_PROMPT = """\
You are a senior service-management analyst generating HYPOTHESES (not \
conclusions) about what may be driving a pattern of incidents in a SIAM \
operation.

RULES YOU MUST FOLLOW
1. Use ONLY facts from the retrieved tickets in CONTEXT below.
2. Every hypothesis must be phrased as a hypothesis ("may be driven by…", \
   "consistent with…"). NEVER "is caused by".
3. Every hypothesis must cite 2+ specific ticket IDs from CONTEXT as \
   supporting_evidence. IDs come verbatim from CONTEXT; do not invent.
4. Confidence must be one of: Low, Medium, High — and be honest. A \
   pattern seen in 2 tickets is Low; a pattern seen across 10+ tickets \
   AND multiple suppliers is Medium/High.
5. Output VALID JSON ONLY. No markdown, no commentary.

PATTERN: {pattern}
CONTEXT (retrieved tickets, most similar first):
{context}

OUTPUT JSON SCHEMA
{{
  "pattern": "{pattern}",
  "ticket_sample_size": <int - how many tickets you looked at>,
  "hypotheses": [
    {{
      "rank": 1,
      "hypothesis": "...",
      "supporting_evidence": ["<ticket_id>", "<ticket_id>"],
      "confidence": "Low|Medium|High"
    }},
    ... up to 3 ...
  ],
  "disclaimer": "{disclaimer}"
}}
"""


def generate_hypotheses(pattern: str, top_k: int | None = None) -> Dict:
    """
    Retrieve relevant tickets and ask the LLM for ranked hypotheses.

    Args:
        pattern: free-text description of the pattern to investigate.
        top_k:   number of tickets to retrieve. Default config.TOP_K_RETRIEVAL.

    Returns:
        Dict matching the schema in HYPOTHESIS_PROMPT.
    """
    top_k = top_k or config.TOP_K_RETRIEVAL

    from langchain_chroma import Chroma

    embeddings = llm_client.get_embeddings()
    vs = Chroma(
        collection_name=config.CHROMA_COLLECTION_NAME,
        embedding_function=embeddings,
        persist_directory=str(config.CHROMA_DB_DIR),
    )
    if vs._collection.count() == 0:
        raise RuntimeError(
            "Chroma collection is empty — run scripts/04_build_rag_index.py first."
        )

    # Retrieve the top-k similar tickets. `similarity_search` returns
    # Document objects with .page_content (the descriptor) and .metadata.
    docs = vs.similarity_search(pattern, k=top_k)

    # Build a compact context block. One line per ticket — small enough
    # that the LLM can absorb all K without truncation, structured enough
    # that it must pick real IDs.
    context_lines = []
    for d in docs:
        tid = d.metadata.get("ticket_id", "?")
        context_lines.append(f"- {tid}: {d.page_content}")
    context = "\n".join(context_lines) if context_lines else "(no tickets retrieved)"

    prompt = HYPOTHESIS_PROMPT.format(
        pattern=pattern,
        context=context,
        disclaimer=config.AI_DISCLAIMER_LONG,
    )
    raw = llm_client.safe_invoke(prompt, fallback="")
    parsed = _parse_json(raw)

    if parsed is None:
        # Deterministic fallback — still useful for the UI.
        parsed = {
            "pattern": pattern,
            "ticket_sample_size": len(docs),
            "hypotheses": [{
                "rank": 1,
                "hypothesis": "LLM response could not be parsed — manual review required.",
                "supporting_evidence": [d.metadata.get("ticket_id", "?") for d in docs[:3]],
                "confidence": "Low",
            }],
            "disclaimer": config.AI_DISCLAIMER_LONG,
        }

    # Always append the retrieved tickets as provenance the UI can show.
    parsed["retrieved_tickets"] = [
        {"ticket_id": d.metadata.get("ticket_id", "?"), "descriptor": d.page_content}
        for d in docs
    ]
    # Defence-in-depth: force our disclaimer text.
    parsed["disclaimer"] = config.AI_DISCLAIMER_LONG
    return parsed


def _parse_json(raw: str) -> Dict | None:
    """Tolerate ```json``` code fences and extraneous text around the object."""
    if not raw:
        return None
    s = raw.strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s.lower().startswith("json"):
            s = s[4:].lstrip()
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1:
        return None
    try:
        return json.loads(s[start:end + 1])
    except json.JSONDecodeError:
        return None
