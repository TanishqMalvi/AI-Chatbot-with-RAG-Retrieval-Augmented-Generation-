"""Wipe the vector collection and re-ingest /data with the configured embedder.

Run this after changing EMBEDDING_PROVIDER / FASTEMBED_MODEL /
HUGGINGFACE_EMBEDDING_MODEL — vectors from different models are incompatible.

Usage (from repo root):
    python -m scripts.reingest
"""

from __future__ import annotations

from pathlib import Path

from app.config import get_settings
from app.ingestion.pipeline import ingest_directory
from app.vectordb.client import get_vector_store


def main() -> None:
    settings = get_settings()
    store = get_vector_store()
    if settings.vector_db != "pinecone":
        try:
            store._collection.delete(where={})
        except Exception:
            pass
        try:
            count = store._collection.count()
            print(f"Cleared collection; remaining chunks: {count}")
        except Exception:
            pass
    data_dir = Path(settings.data_dir)
    if not data_dir.is_dir():
        raise FileNotFoundError(f"Data directory not found: {data_dir}")
    results = ingest_directory(
        data_dir,
        metadata_override={"access_tags": ["all-employees"], "pii_flags": []},
    )
    failed = sum(1 for v in results.values() if v < 0)
    total = sum(v for v in results.values() if v > 0)
    print(f"Re-ingested {total} chunks from {len(results)} files ({failed} failed).")
    if failed:
        raise RuntimeError(f"Re-ingestion failed for {failed} files.")


if __name__ == "__main__":
    main()
