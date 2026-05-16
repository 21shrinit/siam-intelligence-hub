"""
scripts/04_build_rag_index.py
=============================
Phase 4d driver — build the ChromaDB vector store used by
app.root_cause.generate_hypotheses().

HOW TO RUN
----------
  python scripts/04_build_rag_index.py                 # first build
  python scripts/04_build_rag_index.py --force         # rebuild from scratch
  python scripts/04_build_rag_index.py --sample 1000   # smaller index (faster)

WHAT TO EXPECT
--------------
Default run embeds ~3000 ticket descriptors in ~30 batches of 100.
On free-tier Google embeddings, the whole run takes ~1-3 minutes.
Index lives at data/chroma_db/ — it's gitignored and rebuildable.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import root_cause


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true",
                        help="rebuild even if the collection already has docs")
    parser.add_argument("--sample", type=int, default=3000,
                        help="number of tickets to embed (default 3000)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s")
    print(f"[04_build_rag_index] Building RAG index (sample={args.sample}, "
          f"force={args.force}) …")
    try:
        n = root_cause.build_rag_index(sample_n=args.sample, force=args.force)
    except FileNotFoundError as exc:
        print(f"[04_build_rag_index] FAILED: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[04_build_rag_index] UNEXPECTED ({type(exc).__name__}): {exc}")
        return 2

    print(f"[04_build_rag_index] DONE — {n} docs in collection.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
