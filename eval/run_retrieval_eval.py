#!/usr/bin/env python3
"""Evaluate ZhiYi RAG retrieval against a courseware golden set.

Usage:
  # validate the golden set only (no network, no temp resources)
  PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval.py
  # full evaluation: real embedding, isolated temp DB/ES index/MinIO bucket
  PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval.py --run
  # smaller debugging run for one dataset
  PYTHONPATH=backend .venv/bin/python eval/run_retrieval_eval.py --run --dataset-id easyv-engineering

The script never calls an LLM. It ingests all selected courseware through the
real upload + ingestion pipeline, embeds documents and queries with the
configured platform embedding model, and compares section-level retrieval
against gold evidence locations.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import secrets
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
os.chdir(REPO_ROOT)

DEFAULT_GOLDEN = REPO_ROOT / "eval" / "retrieval_golden.json"
DEFAULT_OUTPUT = REPO_ROOT / "eval" / "results" / "retrieval_eval.json"
COURSEWARE_ROOT = REPO_ROOT / "courseware"
TOP_K_POINTS = (1, 3, 5, 8)
MODE_NAMES = ("hybrid_rrf", "bm25_only", "vector_only")
ALLOWED_TYPES = {"concept", "procedure", "comparison", "scenario", "terminology", "architecture"}
ALLOWED_DIFFICULTY = {"easy", "medium", "hard"}


@dataclass(frozen=True)
class SourceDocument:
    dataset_id: str
    filename: str
    data: bytes
    sections: dict[str, dict[str, Any]]


@dataclass(frozen=True)
class SourceDataset:
    dataset_id: str
    title: str
    documents: list[SourceDocument]


def normalize(text: str) -> str:
    return " ".join(text.split())


def load_courseware() -> dict[str, SourceDataset]:
    from app.ingest.parsers import parse_document

    datasets: dict[str, SourceDataset] = {}
    for manifest_path in sorted(COURSEWARE_ROOT.glob("*/manifest.json")):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        dataset_id = manifest_path.parent.name
        documents: list[SourceDocument] = []
        for item in manifest["documents"]:
            relative = item["path"]
            path = manifest_path.parent / relative
            data = path.read_bytes()
            parsed = parse_document(path.name, data)
            sections: dict[str, dict[str, Any]] = {}
            for section in parsed:
                sections[section.locator] = {
                    "text": section.text,
                    "page": section.page,
                    "slide": section.slide,
                }
            documents.append(
                SourceDocument(
                    dataset_id=dataset_id,
                    filename=path.name,
                    data=data,
                    sections=sections,
                )
            )
        datasets[dataset_id] = SourceDataset(
            dataset_id=dataset_id,
            title=manifest.get("title") or dataset_id,
            documents=documents,
        )
    return datasets


def load_golden(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise RuntimeError(f"golden set not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("datasets"), list):
        raise RuntimeError("golden set must be an object with a datasets list")
    return data


def validate_golden(
    golden: dict[str, Any], courseware: dict[str, SourceDataset]
) -> tuple[list[str], dict[str, Any]]:
    errors: list[str] = []
    golden_ids = [dataset.get("dataset_id") for dataset in golden["datasets"] if isinstance(dataset, dict)]
    if set(golden_ids) != set(courseware):
        errors.append(
            f"golden datasets {sorted(str(x) for x in set(golden_ids))} do not match courseware {sorted(courseware)}"
        )
    seen_ids: set[str] = set()
    seen_questions: set[str] = set()
    stats: dict[str, Any] = {"datasets": {}, "queries": 0, "gold_spans": 0}
    for dataset in golden["datasets"]:
        if not isinstance(dataset, dict):
            errors.append("dataset entry must be an object")
            continue
        dataset_id = dataset.get("dataset_id")
        if dataset_id not in courseware:
            errors.append(f"unknown dataset_id: {dataset_id!r}")
            continue
        queries = dataset.get("queries")
        if not isinstance(queries, list) or not queries:
            errors.append(f"{dataset_id}: queries must be a non-empty list")
            continue
        source_docs = {doc.filename: doc for doc in courseware[dataset_id].documents}
        dataset_gold = 0
        for index, query in enumerate(queries, start=1):
            prefix = f"{dataset_id}[{index}]"
            if not isinstance(query, dict):
                errors.append(f"{prefix}: query must be an object")
                continue
            qid = query.get("id")
            if not isinstance(qid, str) or not qid.strip():
                errors.append(f"{prefix}: missing id")
            elif qid in seen_ids:
                errors.append(f"{prefix}: duplicate id {qid}")
            else:
                seen_ids.add(qid)
                prefix = f"{dataset_id}/{qid}"
            question = query.get("question")
            if not isinstance(question, str) or not question.strip():
                errors.append(f"{prefix}: missing question")
            elif question.strip() in seen_questions:
                errors.append(f"{prefix}: duplicate question")
            else:
                seen_questions.add(question.strip())
            if not isinstance(query.get("answer"), str) or not query["answer"].strip():
                errors.append(f"{prefix}: missing answer")
            if query.get("type") not in ALLOWED_TYPES:
                errors.append(f"{prefix}: invalid type {query.get('type')!r}")
            if query.get("difficulty") not in ALLOWED_DIFFICULTY:
                errors.append(f"{prefix}: invalid difficulty {query.get('difficulty')!r}")
            gold = query.get("gold")
            if not isinstance(gold, list) or not gold:
                errors.append(f"{prefix}: gold must be a non-empty list")
                continue
            for gindex, item in enumerate(gold, start=1):
                gprefix = f"{prefix}.gold[{gindex}]"
                if not isinstance(item, dict):
                    errors.append(f"{gprefix}: must be an object")
                    continue
                document = item.get("document")
                locator = item.get("locator")
                evidence = item.get("evidence")
                if document not in source_docs:
                    errors.append(f"{gprefix}: unknown document {document!r}")
                    continue
                sections = source_docs[document].sections
                if not isinstance(locator, str) or locator not in sections:
                    errors.append(f"{gprefix}: unknown locator {locator!r}")
                    continue
                source = sections[locator]
                if not isinstance(evidence, str) or not evidence.strip():
                    errors.append(f"{gprefix}: missing evidence")
                    continue
                if normalize(evidence) not in normalize(source["text"]):
                    errors.append(f"{gprefix}: evidence not found in {document} / {locator}")
                if source["page"] is not None and item.get("page") != source["page"]:
                    errors.append(f"{gprefix}: page should be {source['page']}")
                if source["slide"] is not None and item.get("slide") != source["slide"]:
                    errors.append(f"{gprefix}: slide should be {source['slide']}")
                if source["page"] is None and "page" in item:
                    errors.append(f"{gprefix}: non-PDF section should not have page")
                if source["slide"] is None and "slide" in item:
                    errors.append(f"{gprefix}: non-PPTX section should not have slide")
                dataset_gold += 1
        stats["datasets"][dataset_id] = {"queries": len(queries), "gold_spans": dataset_gold}
        stats["queries"] += len(queries)
        stats["gold_spans"] += dataset_gold
    return errors, stats


@contextmanager
def evaluation_environment() -> Iterator[dict[str, str]]:
    """Create isolated PG/ES/MinIO resources and tear them down afterwards."""
    import psycopg
    from psycopg import sql

    from app.core.config import Settings, get_settings

    base = Settings()
    token = secrets.token_hex(4)
    database = f"zhiyi_eval_{token}"
    index_prefix = f"zhiyi_eval_{token}"
    bucket = f"zhiyi-eval-{token}"
    env_keys = ("POSTGRES_DB", "ELASTICSEARCH_INDEX_PREFIX", "MINIO_BUCKET", "LOG_LEVEL")
    previous = {key: os.environ.get(key) for key in env_keys}

    def create_database() -> None:
        admin = psycopg.connect(**base.postgres_admin_conninfo, autocommit=True)
        try:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        finally:
            admin.close()

    create_database()
    os.environ["POSTGRES_DB"] = database
    os.environ["ELASTICSEARCH_INDEX_PREFIX"] = index_prefix
    os.environ["MINIO_BUCKET"] = bucket
    os.environ["LOG_LEVEL"] = "WARNING"
    get_settings.cache_clear()

    try:
        from app.db.connection import connect
        from app.db.migrate import MigrationRunner

        with connect(autocommit=True) as conn:
            MigrationRunner(conn).up()
        print(f"[setup] temp db={database} es_prefix={index_prefix} bucket={bucket}", flush=True)
        yield {"database": database, "index_prefix": index_prefix, "bucket": bucket}
    finally:
        try:
            try:
                from app.clients import storage
                from app.clients.search import _client as search_client

                settings = get_settings()
                try:
                    minio = storage._client()
                    for item in minio.list_objects(settings.minio_bucket, recursive=True):
                        minio.remove_object(settings.minio_bucket, item.object_name)
                    minio.remove_bucket(settings.minio_bucket)
                except Exception:
                    pass
                try:
                    elasticsearch = search_client()
                    elasticsearch.indices.delete(index=settings.chunks_index, ignore_unavailable=True)
                    elasticsearch.close()
                except Exception:
                    pass
            except Exception:
                pass
            admin = psycopg.connect(**base.postgres_admin_conninfo, autocommit=True)
            try:
                admin.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(database))
                )
            finally:
                admin.close()
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            get_settings.cache_clear()


def expect(response, status: int, label: str) -> None:
    if response.status_code != status:
        raise RuntimeError(
            f"{label} failed: HTTP {response.status_code}: {response.text[:500]}"
        )


def wait_for_documents(client, headers, course_id: int, filenames: set[str], timeout: float = 900.0) -> list[dict]:
    deadline = time.monotonic() + timeout
    last_notice = 0.0
    while True:
        response = client.get(f"/api/v1/courses/{course_id}/documents", headers=headers)
        expect(response, 200, f"list documents for course {course_id}")
        documents = response.json()
        by_name = {item["filename"]: item for item in documents}
        failed = [
            item for item in documents
            if item["filename"] in filenames and item["status"] == "failed"
        ]
        if failed:
            detail = "; ".join(f"{item['filename']}: {item.get('error')}" for item in failed)
            raise RuntimeError(f"ingestion failed: {detail}")
        ready = {
            item["filename"] for item in documents
            if item["filename"] in filenames and item["status"] == "ready"
        }
        if filenames <= ready:
            return documents
        if time.monotonic() >= deadline:
            missing = sorted(filenames - ready)
            raise RuntimeError(f"ingestion timeout for course {course_id}; missing ready docs: {missing}")
        if time.monotonic() - last_notice >= 15:
            print(f"[ingest] waiting for {len(filenames - ready)} document(s) in course {course_id}", flush=True)
            last_notice = time.monotonic()
        time.sleep(2)


def ingest_selected_datasets(
    client, courseware: dict[str, SourceDataset], selected_ids: list[str]
) -> dict[str, dict[str, Any]]:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": f"retrieval-eval-{secrets.token_hex(4)}@example.com",
            "password": "retrieval-eval-password-123",
        },
    )
    expect(response, 201, "register eval user")
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    corpus: dict[str, dict[str, Any]] = {}
    for dataset_id in selected_ids:
        dataset = courseware[dataset_id]
        response = client.post(
            "/api/v1/courses",
            headers=headers,
            json={"title": dataset.title, "description": "offline retrieval evaluation"},
        )
        expect(response, 201, f"create course for {dataset_id}")
        course_id = response.json()["id"]
        print(f"[ingest] {dataset_id}: uploading {len(dataset.documents)} document(s)", flush=True)
        for document in dataset.documents:
            content_type = mimetypes.guess_type(document.filename)[0] or "application/octet-stream"
            response = client.post(
                f"/api/v1/courses/{course_id}/documents",
                headers=headers,
                files={"file": (document.filename, document.data, content_type)},
            )
            expect(response, 202, f"upload {dataset_id}/{document.filename}")
            print(f"[ingest]   uploaded {document.filename}", flush=True)
        expected_names = {doc.filename for doc in dataset.documents}
        documents = wait_for_documents(client, headers, course_id, expected_names)
        by_name = {item["filename"]: item for item in documents if item["filename"] in expected_names}
        if set(by_name) != expected_names:
            raise RuntimeError(f"not all documents found for {dataset_id}")
        corpus[dataset_id] = {
            "course_id": course_id,
            "document_ids": sorted(int(item["id"]) for item in by_name.values()),
            "documents": [
                {
                    "filename": name,
                    "document_id": int(by_name[name]["id"]),
                    "chunk_count": int(by_name[name].get("chunk_count") or 0),
                }
                for name in sorted(by_name)
            ],
            "chunks": sum(int(item.get("chunk_count") or 0) for item in by_name.values()),
        }
        print(f"[ingest] {dataset_id}: ready, chunks={corpus[dataset_id]['chunks']}", flush=True)
    return corpus


def hit_context(hit: dict[str, Any]) -> dict[str, Any]:
    source = hit.get("_source") or {}
    return {
        "document_title": source.get("document_title") or "",
        "locator": source.get("locator") or "",
        "content": source.get("content") or "",
    }


def bm25_only(client, index: str, filters: list[dict], query_text: str, top_k: int) -> list[dict[str, Any]]:
    response = client.search(
        index=index,
        query={
            "bool": {
                "filter": filters,
                "must": [{"match": {"content": {"query": query_text}}}],
            }
        },
        size=top_k,
        source=["document_title", "locator", "content"],
    )
    return [hit_context(hit) for hit in response["hits"]["hits"]]


def vector_only(
    client, index: str, filters: list[dict], query_vector: list[float],
    top_k: int, candidate_k: int,
) -> list[dict[str, Any]]:
    response = client.search(
        index=index,
        knn={
            "field": "embedding",
            "query_vector": query_vector,
            "k": top_k,
            "num_candidates": max(50, candidate_k * 3),
            "filter": {"bool": {"filter": filters}},
        },
        size=top_k,
        source=["document_title", "locator", "content"],
    )
    return [hit_context(hit) for hit in response["hits"]["hits"]]


def _matches_gold(hit: dict[str, Any], gold: dict[str, Any]) -> bool:
    return hit.get("document_title") == gold.get("document") and hit.get("locator") == gold.get("locator")


def score_hits(hits: list[dict[str, Any]], gold: list[dict[str, Any]], ks: list[int], top_k: int) -> dict[str, Any]:
    first_rank: int | None = None
    for rank, hit in enumerate(hits, start=1):
        if any(_matches_gold(hit, item) for item in gold):
            first_rank = rank
            break
    covered: set[int] = set()
    for hit in hits[:top_k]:
        for index, item in enumerate(gold):
            if _matches_gold(hit, item):
                covered.add(index)
    result: dict[str, Any] = {
        "first_relevant_rank": first_rank,
        f"mrr@{top_k}": (1.0 / first_rank) if first_rank else 0.0,
        f"evidence_recall@{top_k}": len(covered) / len(gold) if gold else 0.0,
    }
    for k in ks:
        result[f"hit@{k}"] = bool(first_rank is not None and first_rank <= k)
    return result


def aggregate(rows: list[dict[str, Any]], mode: str, ks: list[int], top_k: int) -> dict[str, Any]:
    mode_rows = [row["modes"][mode] for row in rows]
    count = len(mode_rows)
    result: dict[str, Any] = {
        "queries": count,
        "gold_spans": sum(len(row["gold"]) for row in rows),
        f"mrr@{top_k}": round(sum(item[f"mrr@{top_k}"] for item in mode_rows) / count, 4) if count else 0.0,
        f"evidence_recall@{top_k}": round(
            sum(item[f"evidence_recall@{top_k}"] for item in mode_rows) / count, 4
        ) if count else 0.0,
    }
    for k in ks:
        hits = sum(1 for item in mode_rows if item[f"hit@{k}"])
        result[f"hit@{k}"] = {"count": hits, "rate": round(hits / count, 4) if count else 0.0}
    return result


def evaluate(
    courseware: dict[str, SourceDataset], golden: dict[str, Any],
    selected_ids: list[str], corpus: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    from app.clients import embedding
    from app.clients.search import _client as search_client, search_hybrid
    from app.core.config import get_settings

    settings = get_settings()
    top_k = settings.retrieval_top_k
    candidate_k = settings.retrieval_candidate_k
    ks = sorted({k for k in TOP_K_POINTS if k <= top_k} | {top_k})
    selected_queries: list[dict[str, Any]] = []
    for dataset in golden["datasets"]:
        if dataset["dataset_id"] in selected_ids:
            for query in dataset["queries"]:
                selected_queries.append({"dataset_id": dataset["dataset_id"], **query})
    if not selected_queries:
        raise RuntimeError("no queries selected")
    print(f"[eval] embedding {len(selected_queries)} queries", flush=True)
    vectors = embedding.embed_texts([query["question"] for query in selected_queries])
    vector_by_id = {query["id"]: vector for query, vector in zip(selected_queries, vectors, strict=True)}
    es_client = search_client()
    index = settings.chunks_index
    query_results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    try:
        for dataset_id in selected_ids:
            dataset_corpus = corpus[dataset_id]
            filters = [
                {"term": {"course_id": dataset_corpus["course_id"]}},
                {"terms": {"document_id": dataset_corpus["document_ids"]}},
            ]
            dataset_queries = [q for q in selected_queries if q["dataset_id"] == dataset_id]
            print(f"[eval] retrieving {len(dataset_queries)} queries for {dataset_id}", flush=True)
            for query in dataset_queries:
                query_vector = vector_by_id[query["id"]]
                hybrid_hits = search_hybrid(
                    course_id=dataset_corpus["course_id"],
                    query_text=query["question"],
                    query_vector=query_vector,
                    document_ids=dataset_corpus["document_ids"],
                    candidate_k=candidate_k,
                    top_k=top_k,
                )
                bm25_hits = bm25_only(es_client, index, filters, query["question"], top_k)
                vector_hits = vector_only(es_client, index, filters, query_vector, top_k, candidate_k)
                hits_by_mode = {
                    "hybrid_rrf": hybrid_hits,
                    "bm25_only": bm25_hits,
                    "vector_only": vector_hits,
                }
                modes = {
                    mode: score_hits(hits, query["gold"], ks, top_k)
                    for mode, hits in hits_by_mode.items()
                }
                row = {
                    "id": query["id"],
                    "dataset_id": dataset_id,
                    "question": query["question"],
                    "type": query["type"],
                    "difficulty": query["difficulty"],
                    "gold": [
                        {"document": item["document"], "locator": item["locator"]}
                        for item in query["gold"]
                    ],
                    "modes": modes,
                }
                query_results.append(row)
                if modes["hybrid_rrf"][f"hit@{top_k}"] is False:
                    failures.append(
                        {
                            "id": query["id"],
                            "dataset_id": dataset_id,
                            "question": query["question"],
                            "gold": row["gold"],
                            "retrieved": [
                                {
                                    "rank": rank,
                                    "document": hit.get("document_title") or "",
                                    "locator": hit.get("locator") or "",
                                    "snippet": normalize(hit.get("content") or "")[:160],
                                }
                                for rank, hit in enumerate(hybrid_hits, start=1)
                            ],
                        }
                    )
    finally:
        es_client.close()
    by_dataset: dict[str, Any] = {}
    for dataset_id in selected_ids:
        rows = [row for row in query_results if row["dataset_id"] == dataset_id]
        by_dataset[dataset_id] = {mode: aggregate(rows, mode, ks, top_k) for mode in MODE_NAMES}
    overall = {mode: aggregate(query_results, mode, ks, top_k) for mode in MODE_NAMES}
    return {
        "config": {
            "embedding_model": settings.embedding_model,
            "embedding_dimensions": settings.embedding_dimensions,
            "retrieval_candidate_k": candidate_k,
            "retrieval_top_k": top_k,
            "ks": ks,
            "relevance": "a retrieved chunk is relevant when document_title and locator match a gold evidence section",
            "modes": {
                "hybrid_rrf": "product search_hybrid: ES BM25 + kNN, RRF top-k",
                "bm25_only": "ES BM25 only, top-k",
                "vector_only": "ES kNN only, top-k",
            },
        },
        "metrics": {"overall": overall, "by_dataset": by_dataset},
        "failures": failures,
        "query_results": query_results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--golden", type=Path, default=DEFAULT_GOLDEN)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--run", action="store_true", help="ingest courseware with real embedding and run retrieval")
    parser.add_argument("--dataset-id", action="append", dest="datasets", help="limit run to a dataset (repeatable)")
    args = parser.parse_args()
    args.golden = args.golden.resolve()
    args.output = args.output.resolve()

    started = time.monotonic()
    courseware = load_courseware()
    golden = load_golden(args.golden)
    errors, stats = validate_golden(golden, courseware)
    for dataset_id, item in stats["datasets"].items():
        print(f"[validate] {dataset_id}: queries={item['queries']} gold_spans={item['gold_spans']}")
    print(f"[validate] total queries={stats['queries']} gold_spans={stats['gold_spans']}")
    if errors:
        print(f"[validate] FAILED with {len(errors)} error(s):")
        for error in errors:
            print(" -", error)
        return 1
    if not args.run:
        print("[validate] OK; use --run to execute the retrieval evaluation", flush=True)
        return 0

    selected_ids = args.datasets or list(courseware)
    unknown = [dataset_id for dataset_id in selected_ids if dataset_id not in courseware]
    if unknown:
        print(f"[run] unknown dataset(s): {unknown}")
        return 2
    chosen = set(selected_ids)
    golden = {"datasets": [d for d in golden["datasets"] if d["dataset_id"] in chosen]}
    print("[run] this will call the configured real embedding API and create temporary PostgreSQL/ES/MinIO resources", flush=True)
    with evaluation_environment():
        from fastapi.testclient import TestClient
        from app.main import create_app

        with TestClient(create_app()) as client:
            corpus = ingest_selected_datasets(client, courseware, selected_ids)
            result = evaluate(courseware, golden, selected_ids, corpus)
    result["generated_at"] = datetime.now(UTC).isoformat()
    result["duration_seconds"] = round(time.monotonic() - started, 1)
    result["corpus"] = {
        dataset_id: {
            "documents": corpus[dataset_id]["documents"],
            "chunks": corpus[dataset_id]["chunks"],
            "queries": sum(1 for row in result["query_results"] if row["dataset_id"] == dataset_id),
        }
        for dataset_id in selected_ids
    }
    result["golden_set"] = str(args.golden.relative_to(REPO_ROOT))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[done] wrote {args.output.relative_to(REPO_ROOT)}", flush=True)
    for mode in MODE_NAMES:
        overall = result["metrics"]["overall"][mode]
        ks = result["config"]["ks"]
        top_k = result["config"]["retrieval_top_k"]
        hit_bits = " ".join(
            "hit@%s=%.2f" % (k, overall[f"hit@{k}"]["rate"])
            for k in ks
        )
        print(
            f"[{mode}] {hit_bits} mrr@{top_k}={overall[f'mrr@{top_k}']:.2f}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
