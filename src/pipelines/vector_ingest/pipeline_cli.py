"""End-to-end CLI orchestrator for vector ingest dataset pipeline.

Runs stages in order:
1) validate
2) normalize
3) precheck
4) ingest (optional apply)
"""

import argparse
import subprocess
import sys
from pathlib import Path


def run_step(command: list[str], step_name: str) -> None:
    print(f"\n=== {step_name} ===")
    print(" ".join(command))
    result = subprocess.run(command, check=False)
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run full pre-chunked vector ingest pipeline.")
    parser.add_argument("--input", required=True, help="Input chunks JSONL")
    parser.add_argument("--normalized-output", default="", help="Optional normalized output path")
    parser.add_argument("--apply", action="store_true", help="Apply ingest writes")
    parser.add_argument("--reset-chroma-collection", action="store_true", help="Recreate target collection before ingest")
    parser.add_argument("--reset-document-store", action="store_true", help="Delete all rows from SQLite document store before ingest")
    parser.add_argument("--reconcile-missing", action="store_true", help="Delete stale chunk IDs from stores after a successful ingest")
    parser.add_argument("--limit", type=int, default=0, help="Optional ingest row limit")
    parser.add_argument("--batch-size", type=int, default=1, help="Number of chunks to embed and write together")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")
    if args.limit < 0:
        parser.error("--limit cannot be negative")
    destructive = args.reset_chroma_collection or args.reset_document_store or args.reconcile_missing
    if destructive and not args.apply:
        parser.error("reset and reconcile options require --apply")
    if destructive and args.limit:
        parser.error("--limit cannot be combined with reset or reconcile options")

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"ERROR: input file not found: {input_path}")
        return 1

    normalized_output = Path(args.normalized_output) if args.normalized_output else input_path.with_suffix(".normalized.jsonl")

    py = sys.executable
    base = Path(__file__).parent

    run_step([py, str(base / "dataset_validator.py"), "--input", str(input_path)], "Validate")
    run_step(
        [py, str(base / "dataset_normalizer.py"), "--input", str(input_path), "--output", str(normalized_output)],
        "Normalize",
    )
    run_step([py, str(base / "ingest_precheck.py"), "--input", str(normalized_output)], "Precheck")

    ingest_cmd = [py, str(base / "chunk_ingest_runner.py"), "--input", str(normalized_output)]
    if args.batch_size != 1:
        ingest_cmd += ["--batch-size", str(args.batch_size)]
    if args.limit and args.limit > 0:
        ingest_cmd += ["--limit", str(args.limit)]
    if args.apply:
        ingest_cmd.append("--apply")
    if args.reset_chroma_collection:
        ingest_cmd.append("--reset-chroma-collection")
    if args.reset_document_store:
        ingest_cmd.append("--reset-document-store")
    if args.reconcile_missing:
        ingest_cmd.append("--reconcile-missing")

    run_step(ingest_cmd, "Ingest")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
