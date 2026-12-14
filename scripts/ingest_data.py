"""Ingest the repository's bundled data directory from the project root."""

from pathlib import Path

from app.ingestion.pipeline import ingest_directory


def main() -> None:
    data_dir = Path(__file__).resolve().parents[1] / "data"
    if not data_dir.is_dir():
        raise FileNotFoundError(f"Bundled data directory not found: {data_dir}")
    results = ingest_directory(
        data_dir,
        metadata_override={"access_tags": ["all-employees"], "pii_flags": []},
    )
    failed_files = sum(chunks < 0 for chunks in results.values())
    if failed_files:
        raise RuntimeError(f"Failed to ingest {failed_files} bundled files.")
    total_chunks = sum(chunks for chunks in results.values() if chunks > 0)
    print(f"Ingested {total_chunks} chunks from {len(results)} bundled files.")


if __name__ == "__main__":
    main()
