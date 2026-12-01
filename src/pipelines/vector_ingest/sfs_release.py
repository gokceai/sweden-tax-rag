"""Build, verify, publish, and start an immutable SFS index release."""

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
import fcntl
import hashlib
import hmac
from itertools import batched
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

from cryptography.fernet import Fernet
from dotenv import load_dotenv

from src.legal.catalog import SWEDEN
from src.pipelines.vector_ingest import dataset_normalizer
from src.pipelines.vector_ingest.dataset_validator import SFS_VERSION_FIELDS, read_and_validate_chunks


ROOT = Path(__file__).resolve().parents[3]
MODULE = "src.pipelines.vector_ingest.sfs_release"
MODEL_ID = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MODEL_REVISION = "e8f8c21"
MODEL_NAME = MODEL_ID.rsplit("/", 1)[1]
MODEL_FILES = (
    "1_Pooling/config.json", "config.json", "config_sentence_transformers.json",
    "model.safetensors", "modules.json", "sentence_bert_config.json",
    "sentencepiece.bpe.model", "special_tokens_map.json", "tokenizer.json", "tokenizer_config.json",
)
COLLECTION = "swedish_tax_law"
DISTANCE = "cosine"
DIMENSION = 384
FORMAT = 1
ID = re.compile(r"[a-f0-9]{64}")
SOURCE_FIELDS = (
    "url", "sfs_number", "provision", "snapshot_date", "content_hash", "chunk_text_hash", "title",
    "section_heading", "topic", "jurisdiction", "amended_through", "provision_amendment", *SFS_VERSION_FIELDS,
)


def digest(value: dict) -> str:
    content = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(content).hexdigest()


def file_hash(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _sync_dir(path: Path):
    handle = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def _write_json(path: Path, value: dict):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        staged = Path(output.name)
        try:
            json.dump(value, output, sort_keys=True, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
            output.close()
            staged.replace(path)
            _sync_dir(path.parent)
        finally:
            staged.unlink(missing_ok=True)


def _read_json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return data


def _key_id() -> str:
    key = os.getenv("MASTER_ENCRYPTION_KEY", "").encode()
    Fernet(key)
    return hmac.digest(key, b"sweden-tax-rag/index-key/v1", "sha256").hex()


def _model_files(path: Path) -> dict[str, str]:
    return {name: file_hash(path / name) for name in MODEL_FILES}


def _freeze_embedding(root: Path) -> tuple[Path, dict]:
    model = Path(os.getenv("SFS_EMBEDDING_PATH", str(ROOT / "docker/llm_models" / MODEL_NAME)))
    if not model.is_dir():
        from huggingface_hub import snapshot_download

        model = Path(snapshot_download(MODEL_ID, revision=MODEL_REVISION, allow_patterns=list(MODEL_FILES)))
    files = _model_files(model)
    embedding = {"files": files, "dimension": DIMENSION, "distance": DISTANCE}
    model_id = digest(embedding)
    models = root / "models"
    models.mkdir(exist_ok=True)
    frozen = models / model_id
    if not frozen.exists():
        with TemporaryDirectory(prefix=".model-", dir=models) as temporary:
            staged = Path(temporary) / "model"
            for name in MODEL_FILES:
                target = staged / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(model / name, target)
            if _model_files(staged) != files:
                raise ValueError("Embedding files changed while the release was being prepared")
            _sync_tree(staged)
            staged.rename(frozen)
            _sync_dir(models)
    elif _model_files(frozen) != files:
        raise ValueError("The stored embedding artifacts failed their checksum")
    return frozen, embedding


def _sync_tree(path: Path):
    for directory, _, files in os.walk(path, topdown=False):
        folder = Path(directory)
        for name in files:
            with (folder / name).open("rb") as artifact:
                os.fsync(artifact.fileno())
        _sync_dir(folder)


def _dataset(path: Path) -> tuple[dict, dict]:
    entries, valid, report = read_and_validate_chunks(path)
    if not valid or any(row["source_type"] != "consolidated_sfs" for row in entries):
        raise ValueError(f"Invalid SFS corpus: {report}")
    if any(row["jurisdiction"] != SWEDEN.code for row in entries):
        raise ValueError(f"An SFS release requires jurisdiction {SWEDEN.code}")
    snapshots = {row["snapshot_date"] for row in entries}
    if len(snapshots) != 1:
        raise ValueError("The corpus must contain a single SFS snapshot date")
    grouped = defaultdict(set)
    for row in entries:
        grouped[row["sfs_number"]].add((row["content_hash"], row["amended_through"]))
    if any(len(revisions) != 1 for revisions in grouped.values()):
        raise ValueError("The corpus contains conflicting source revisions")
    sources = {}
    for number, revisions in grouped.items():
        checksum, amended_through = next(iter(revisions))
        sources[number] = {"source_sha256": checksum, "amended_through": amended_through}
    descriptor = {"sha256": file_hash(path), "snapshot": next(iter(snapshots)), "chunks": len(entries), "sources": sources}
    versioned = [row for row in entries if "provision_version" in row]
    if versioned:
        if len(versioned) != len(entries):
            raise ValueError("The corpus mixes versioned and unversioned provisions")
        versions = defaultdict(dict)
        for row in versioned:
            key = row["sfs_number"], row["source_kind"], row["provision"]
            version = row["provision_version"]
            bounds = row["valid_from"], row["valid_until"], row["snapshot_current"], row["url"], row["evidence_sha256"]
            if versions[key].setdefault(version, bounds) != bounds:
                raise ValueError(f"Conflicting metadata in provision version {version}")
        for key, variants in versions.items():
            rows_for_key = list(variants.values())
            if sum(current for _, _, current, _, _ in rows_for_key) > 1:
                raise ValueError(f"Multiple active versions for {key}")
            windows = sorted((start, end or "9999-12-31") for start, end, _, _, _ in rows_for_key if start)
            if any(previous[1] > following[0] for previous, following in zip(windows, windows[1:])):
                raise ValueError(f"Overlapping effective dates for {key}")
        descriptor["provision_versions"] = sum(len(items) for items in versions.values())
        descriptor["alternate_evidence"] = {
            row["url"]: row["evidence_sha256"] for row in versioned if row["evidence_sha256"] != row["content_hash"]
        }
    return {row["chunk_id"]: row for row in entries}, descriptor


def _index_env(release: Path, model: Path) -> dict[str, str]:
    return {
        **os.environ,
        "CHROMA_PERSIST_DIR": str(release / "chroma"),
        "CHROMA_COLLECTION_NAME": COLLECTION,
        "CHROMA_DISTANCE": DISTANCE,
        "SQLITE_DB_PATH": str(release / "documents.db"),
        "EMBEDDING_MODEL": str(model),
        "EMBEDDING_DEVICE": os.getenv("SFS_EMBEDDING_DEVICE", "cpu"),
        "OMP_NUM_THREADS": os.getenv("OMP_NUM_THREADS", "4"),
        "SFS_HYBRID_SEARCH": "true",
        "SFS_RELEASE_ID": "",
        "SFS_CORPUS_PATH": str(release / "corpus.jsonl"),
        "SFS_REUSE_CHROMA_DIR": "",
        "RETRIEVAL_MAX_DISTANCE": os.getenv("SFS_RETRIEVAL_MAX_DISTANCE", "0.5"),
        "ANONYMIZED_TELEMETRY": "False",
    }


def _check_stores(release: Path):
    # Run this in a separate process so Chroma closes its handles before promotion.
    import chromadb
    import numpy as np

    rows, _ = _dataset(release / "corpus.jsonl")
    for row in rows.values():
        row["text"] = dataset_normalizer.normalize_text(row["text"])
        row["chunk_text_hash"] = dataset_normalizer.sha256_hex(row["text"])
    database = release / "documents.db"
    vector_path = release / "chroma"
    if not database.is_file() or not (vector_path / "chroma.sqlite3").is_file():
        raise ValueError("The release is missing an index store")

    cipher = Fernet(os.environ["MASTER_ENCRYPTION_KEY"].encode())
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite failed its integrity check")
        found = set()
        for chunk_id, index, ciphertext, metadata_json in conn.execute(
            "SELECT chunk_id, chunk_index, encrypted_text, extra_metadata FROM document_chunks"
        ):
            metadata = json.loads(metadata_json)
            expected = rows.get(chunk_id)
            if (
                expected is None
                or cipher.decrypt(ciphertext.encode()).decode() != expected["text"]
                or index != expected["chunk_index"]
                or any(metadata.get(field) != expected.get(field) for field in SOURCE_FIELDS)
            ):
                raise ValueError(f"SQLite differs from the frozen corpus at {chunk_id}")
            if chunk_id in found:
                raise ValueError(f"SQLite contains a duplicate chunk {chunk_id}")
            found.add(chunk_id)
        if found != rows.keys():
            raise ValueError(f"SQLite contains {len(found)} of {len(rows)} expected chunks")

    collection = chromadb.PersistentClient(path=str(vector_path)).get_collection(COLLECTION, embedding_function=None)
    if collection.count() != len(rows):
        raise ValueError("Chroma chunk count differs from the frozen corpus")
    if (collection.metadata or {}).get("hnsw:space") != DISTANCE:
        raise ValueError("Chroma similarity metric differs from the release contract")

    for ids in batched(rows, 256):
        result = collection.get(ids=list(ids), include=["metadatas", "embeddings"])
        vectors = np.asarray(result["embeddings"])
        if set(result["ids"]) != set(ids) or vectors.shape != (len(ids), DIMENSION) or not np.isfinite(vectors).all():
            raise ValueError("Chroma IDs or embedding dimensions differ from the release contract")
        for chunk_id, metadata in zip(result["ids"], result["metadatas"], strict=True):
            expected = rows[chunk_id]
            if any(metadata.get(field) != expected.get(field) for field in (*SOURCE_FIELDS, "chunk_index")):
                raise ValueError(f"Chroma metadata differs from the frozen corpus at {chunk_id}")


def _verify(release: Path):
    subprocess.run(
        [sys.executable, "-m", MODULE, "--verify-staging", str(release)],
        check=True, env={**os.environ, "ANONYMIZED_TELEMETRY": "False"},
    )


def _manifest(root: Path, release_id: str) -> tuple[Path, dict]:
    if not isinstance(release_id, str) or not ID.fullmatch(release_id):
        raise ValueError("Invalid release ID")
    path = root / "releases" / release_id
    manifest = _read_json(path / "manifest.json")
    identity = manifest["identity"]
    if identity["format"] != FORMAT or digest(identity) != release_id:
        raise ValueError("Release manifest does not match its directory")
    if not hmac.compare_digest(identity["key_id"], _key_id()):
        raise ValueError("The configured encryption key does not match the selected release")
    if file_hash(path / "corpus.jsonl") != identity["corpus"]["sha256"]:
        raise ValueError("The frozen corpus failed its checksum")
    if not (path / "documents.db").is_file() or not (path / "chroma/chroma.sqlite3").is_file():
        raise ValueError("The release is missing an index store")
    model = root / "models" / digest(identity["embedding"])
    if _model_files(model) != identity["embedding"]["files"]:
        raise ValueError("The release embedding artifacts failed their checksums")
    return path, manifest


def _compatible_vectors(root: Path, active: str | None, identity: dict) -> Path | None:
    if not active:
        return None
    try:
        path, manifest = _manifest(root, active)
    except (OSError, ValueError, KeyError):
        return None
    previous = manifest["identity"]
    if all(previous.get(field) == identity[field] for field in ("embedding", "normalizer_sha256")):
        return path / "chroma"
    return None


def _publish(root: Path, dataset: Path, state: dict) -> str:
    releases = root / "releases"
    releases.mkdir(exist_ok=True)
    key_id = _key_id()
    with TemporaryDirectory(prefix=".release-", dir=releases) as temporary:
        stage = Path(temporary) / "index"
        stage.mkdir()
        shutil.copyfile(dataset, stage / "corpus.jsonl")
        _, corpus = _dataset(stage / "corpus.jsonl")
        model, embedding = _freeze_embedding(root)
        identity = {
            "format": FORMAT, "corpus": corpus, "embedding": embedding,
            "normalizer_sha256": file_hash(Path(dataset_normalizer.__file__)), "key_id": key_id,
        }
        release_id = digest(identity)
        destination = releases / release_id
        if destination.exists():
            _manifest(root, release_id)
            if state.get("active") != release_id:
                _verify(destination)
        else:
            env = _index_env(stage, model)
            if reusable := _compatible_vectors(root, state.get("active"), identity):
                env["SFS_REUSE_CHROMA_DIR"] = str(reusable)
            subprocess.run(
                [sys.executable, "-m", "src.pipelines.vector_ingest.pipeline_cli",
                 "--input", str(stage / "corpus.jsonl"), "--normalized-output", str(stage / "normalized.jsonl"),
                 "--batch-size", "32", "--apply"],
                env=env, check=True,
            )
            _verify(stage)
            _write_json(stage / "manifest.json", {
                "identity": identity, "created_at": datetime.now(UTC).isoformat(), "collection": COLLECTION,
            })
            _sync_tree(stage)
            stage.rename(destination)
            _sync_dir(releases)

    if state.get("active") != release_id:
        _write_json(root / "active.json", {"active": release_id, "previous": state.get("active")})
    return release_id


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path(os.getenv("SFS_DATA_ROOT", ROOT / "docker/sfs_data")))
    parser.add_argument("--dataset", type=Path, default=Path(os.getenv("SFS_DATASET", ROOT / "example-dataset/swedish-tax-law.jsonl")))
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--index-only", action="store_true", help="Build and publish the selected corpus")
    actions.add_argument("--rollback", action="store_true", help="Verify and activate the previous release")
    actions.add_argument("--status", action="store_true", help="Print the active and previous release IDs")
    actions.add_argument("--verify", action="store_true", help="Recheck the active index stores against the frozen corpus")
    actions.add_argument("--verify-staging", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.verify_staging:
            _check_stores(args.verify_staging.resolve())
            return 0
        root = args.data_root.resolve()
        if args.status:
            state = _read_json(root / "active.json") if (root / "active.json").exists() else {}
            print(json.dumps({key: state.get(key) for key in ("active", "previous")}, indent=2))
            return 0
        pointer = root / "active.json"
        if pointer.is_file() and not (args.rollback or args.verify or args.index_only):
            # Published directories survive pointer changes, so readers can pin one without waiting for a build.
            active = _read_json(pointer)["active"]
        else:
            root.mkdir(parents=True, exist_ok=True)
            with (root / "publish.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                state = _read_json(pointer) if pointer.exists() else {}
                active = state.get("active")
                if args.rollback:
                    previous = state.get("previous")
                    if not previous:
                        raise ValueError("No previous SFS release is available")
                    path, _ = _manifest(root, previous)
                    _verify(path)
                    _write_json(pointer, {"active": previous, "previous": active})
                    print(f"Activated previous SFS release {previous}")
                    return 0
                if args.verify:
                    path, _ = _manifest(root, active)
                    _verify(path)
                    print(f"Verified SFS release {active}")
                    return 0
                if args.index_only or not active:
                    active = _publish(root, args.dataset.resolve(), state)
                    print(f"Published SFS release {active}", flush=True)
                    if args.index_only:
                        return 0
        release, manifest = _manifest(root, active)
        model = root / "models" / digest(manifest["identity"]["embedding"])
        env = _index_env(release, model)
        env.update(SFS_RELEASE_ID=active, API_HOST=os.getenv("API_HOST", "127.0.0.1"), GRADIO_ANALYTICS_ENABLED="False")
        for option, directory in (
            ("SFS_TRANSLATION_MODEL", "opus-mt-sv-en"), ("SFS_TURKISH_MODEL", "opus-mt_tiny_eng-tur"),
        ):
            local_model = ROOT / "docker/llm_models" / directory
            if option not in os.environ and all(
                (local_model / name).is_file()
                for name in ("model.safetensors", "config.json", "vocab.json", "source.spm", "target.spm")
            ):
                env[option] = str(local_model)
        os.execve(sys.executable, [sys.executable, "-m", "src.api.main"], env)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"SFS release: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
