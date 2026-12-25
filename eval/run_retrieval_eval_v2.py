#!/usr/bin/env python3
"""Evaluate ZhiYi RAG retrieval on the v2 golden set (120 questions, including negatives).

This evaluator keeps the v1 baseline (`eval/run_retrieval_eval.py` + v1 result files)
untouched and reuses its isolated ingestion / embedding / retrieval helpers.

v2 adds:
- answerable vs unanswerable split;
- focus breakdown: core (v1 retained), multi_hop, colloquial;
- retrieval nonempty / empty statistics for unanswerable queries;
- v1 subset comparison via focus=core.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = Path(__file__).resolve().parent
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

from run_retrieval_eval import (
    MODE_NAMES,
    REPO_ROOT as BASE_REPO_ROOT,
    TOP_K_POINTS,
    aggregate,
    bm25_only,
    evaluation_environment,
    ingest_selected_datasets,
    load_courseware,
    load_golden,
    normalize,
    score_hits,
    vector_only,
)

DEFAULT_GOLDEN = REPO_ROOT / "eval" / "retrieval_golden_v2.json"
DEFAULT_OUTPUT = REPO_ROOT / "eval" / "results" / "retrieval_eval_v2.json"
ALLOWED_TYPES = {"concept", "procedure", "comparison", "scenario", "terminology", "architecture", "unanswerable"}
ALLOWED_DIFFICULTY = {"easy", "medium", "hard"}
ALLOWED_FOCUS = {"core", "multi_hop", "colloquial", "unanswerable"}
ALLOWED_UNANSWERABLE = {"cross_dataset", "out_of_scope", "not_in_courseware"}
ALLOWED_ORIGINS = {"v1", "v2"}


def validate_golden(golden: dict[str, Any], courseware: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    errors: list[str] = []
    strict = int(golden.get("schema_version", 1)) >= 2
    golden_ids = [dataset.get("dataset_id") for dataset in golden["datasets"] if isinstance(dataset, dict)]
    if set(golden_ids) != set(courseware):
        errors.append(
            f"golden datasets {sorted(str(x) for x in set(golden_ids))} do not match courseware {sorted(courseware)}"
        )
    seen_ids: set[str] = set()
    seen_questions: set[str] = set()
    stats: dict[str, Any] = {
        "datasets": {},
        "queries": 0,
        "answerable": 0,
        "unanswerable": 0,
        "gold_spans": 0,
        "focus": Counter(),
    }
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
        all_text = normalize(" ".join(section["text"] for doc in source_docs.values() for section in doc.sections.values())).lower()
        dataset_stats = {"queries": len(queries), "answerable": 0, "unanswerable": 0, "gold_spans": 0, "focus": Counter()}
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
            focus = query.get("focus", "core")
            answerable = query.get("answerable", True)
            if strict:
                for field in ("answerable", "focus", "origin"):
                    if field not in query:
                        errors.append(f"{prefix}: missing v2 field {field}")
            if not isinstance(focus, str) or focus not in ALLOWED_FOCUS:
                errors.append(f"{prefix}: invalid focus {focus!r}")
            if query.get("origin", "v1") not in ALLOWED_ORIGINS:
                errors.append(f"{prefix}: invalid origin {query.get('origin')!r}")
            if not isinstance(answerable, bool):
                errors.append(f"{prefix}: answerable must be a boolean")
                continue
            if not answerable:
                if focus != "unanswerable":
                    errors.append(f"{prefix}: unanswerable must have focus=unanswerable")
                if query.get("type") != "unanswerable":
                    errors.append(f"{prefix}: unanswerable must have type=unanswerable")
                if query.get("gold") not in ([], None):
                    errors.append(f"{prefix}: unanswerable must have empty gold")
                if query.get("unanswerable_type") not in ALLOWED_UNANSWERABLE:
                    errors.append(f"{prefix}: invalid or missing unanswerable_type")
                probes = query.get("probe_terms")
                if not isinstance(probes, list) or not probes or not all(isinstance(term, str) and term.strip() for term in probes):
                    errors.append(f"{prefix}: probe_terms must be a non-empty list of strings")
                else:
                    for term in probes:
                        if normalize(term).lower() in all_text:
                            errors.append(f"{prefix}: probe term {term!r} exists in dataset text")
                dataset_stats["unanswerable"] += 1
                stats["unanswerable"] += 1
                stats["focus"][focus] += 1
                dataset_stats["focus"][focus] += 1
                continue
            if focus == "unanswerable":
                errors.append(f"{prefix}: answerable question cannot have focus=unanswerable")
            gold = query.get("gold")
            if not isinstance(gold, list) or not gold:
                errors.append(f"{prefix}: answerable question must have non-empty gold")
                continue
            distinct_locators: set[tuple[str, str]] = set()
            dataset_gold = 0
            for gindex, item in enumerate(gold, start=1):
                gprefix = f"{prefix}.gold[{gindex}]"
                if not isinstance(item, dict):
                    errors.append(f"{gprefix}: must be an object")
                    continue
                document, locator, evidence = item.get("document"), item.get("locator"), item.get("evidence")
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
                distinct_locators.add((document, locator))
                dataset_gold += 1
            if focus == "multi_hop" and len(distinct_locators) < 2:
                errors.append(f"{prefix}: multi_hop requires at least two distinct (document, locator) evidence spans")
            dataset_stats["answerable"] += 1
            dataset_stats["gold_spans"] += dataset_gold
            dataset_stats["focus"][focus] += 1
            stats["answerable"] += 1
            stats["gold_spans"] += dataset_gold
            stats["focus"][focus] += 1
        stats["datasets"][dataset_id] = {
            **dataset_stats,
            "focus": dict(dataset_stats["focus"]),
        }
        stats["queries"] += len(queries)
    stats["focus"] = dict(stats["focus"])
    return errors, stats


def unanswerable_summary(rows: list[dict[str, Any]], top_k: int) -> dict[str, Any]:
    modes: dict[str, Any] = {}
    for mode in MODE_NAMES:
        stats = [row["modes"][mode] for row in rows]
        count = len(stats)
        nonempty = sum(1 for item in stats if item["nonempty"])
        retrieved = sum(item["retrieved_count"] for item in stats)
        modes[mode] = {
            f"nonempty@{top_k}": {"count": nonempty, "rate": round(nonempty / count, 4) if count else 0.0},
            f"empty@{top_k}": {"count": count - nonempty, "rate": round((count - nonempty) / count, 4) if count else 0.0},
            "avg_retrieved": round(retrieved / count, 2) if count else 0.0,
        }
    return {"queries": len(rows), "modes": modes}


def vector_top1_cosine(client, index: str, filters: list[dict], query_vector: list[float], candidate_k: int) -> float | None:
    """Raw cosine between the query and the closest vector-only candidate."""
    response = client.search(
        index=index,
        knn={
            "field": "embedding",
            "query_vector": query_vector,
            "k": 1,
            "num_candidates": max(50, candidate_k * 3),
            "filter": {"bool": {"filter": filters}},
        },
        size=1,
        source=["embedding"],
    )
    hits = response["hits"]["hits"]
    if not hits:
        return None
    embedding = (hits[0].get("_source") or {}).get("embedding")
    if not isinstance(embedding, list) or len(embedding) != len(query_vector):
        return None
    dot = math.fsum(float(q) * float(e) for q, e in zip(query_vector, embedding))
    q_norm = math.sqrt(math.fsum(float(q) * float(q) for q in query_vector))
    e_norm = math.sqrt(math.fsum(float(e) * float(e) for e in embedding))
    if q_norm == 0 or e_norm == 0:
        return None
    return round(dot / (q_norm * e_norm), 4)


def abstention_analysis(answerable: list[dict[str, Any]], unanswerable: list[dict[str, Any]]) -> dict[str, Any]:
    positive_scores = [row["top1_vector_similarity"] for row in answerable if row.get("top1_vector_similarity") is not None]
    negative_scores = [row["top1_vector_similarity"] for row in unanswerable if row.get("top1_vector_similarity") is not None]
    result: dict[str, Any] = {
        "note": "exploratory only; current retrieval has no abstention threshold",
        "score": "top-1 raw cosine similarity from vector-only kNN on the same course index",
        "answerable_queries_with_score": len(positive_scores),
        "unanswerable_queries_with_score": len(negative_scores),
    }
    if not positive_scores or not negative_scores:
        result["auc_top1_vector_cosine"] = None
        return result
    result["answerable_mean"] = round(statistics.mean(positive_scores), 4)
    result["answerable_median"] = round(statistics.median(positive_scores), 4)
    result["unanswerable_mean"] = round(statistics.mean(negative_scores), 4)
    result["unanswerable_median"] = round(statistics.median(negative_scores), 4)
    wins = 0.0
    for positive in positive_scores:
        for negative in negative_scores:
            if positive > negative:
                wins += 1.0
            elif positive == negative:
                wins += 0.5
    result["auc_top1_vector_cosine"] = round(wins / (len(positive_scores) * len(negative_scores)), 4)
    sweep = []
    for threshold in (0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75):
        retained = sum(1 for score in positive_scores if score > threshold)
        rejected = sum(1 for score in negative_scores if score <= threshold)
        sweep.append(
            {
                "threshold": threshold,
                "rule": "reject if top1 cosine <= threshold",
                "answerable_retained": retained,
                "answerable_retained_rate": round(retained / len(positive_scores), 4),
                "unanswerable_rejected": rejected,
                "unanswerable_rejected_rate": round(rejected / len(negative_scores), 4),
                "balanced_accuracy": round((retained / len(positive_scores) + rejected / len(negative_scores)) / 2, 4),
            }
        )
    result["threshold_sweep"] = sweep
    best: dict[str, Any] | None = None
    for threshold in sorted(set(round(score, 4) for score in positive_scores + negative_scores)):
        retained = sum(1 for score in positive_scores if score > threshold)
        rejected = sum(1 for score in negative_scores if score <= threshold)
        balanced = (retained / len(positive_scores) + rejected / len(negative_scores)) / 2
        if best is None or balanced > best["balanced_accuracy"]:
            best = {
                "threshold": threshold,
                "rule": "reject if top1 cosine <= threshold",
                "answerable_retained": retained,
                "answerable_retained_rate": round(retained / len(positive_scores), 4),
                "unanswerable_rejected": rejected,
                "unanswerable_rejected_rate": round(rejected / len(negative_scores), 4),
                "balanced_accuracy": round(balanced, 4),
            }
    result["best_balanced_threshold"] = best
    return result
def evaluate(
    courseware: dict[str, Any], golden: dict[str, Any], selected_ids: list[str], corpus: dict[str, dict[str, Any]]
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
    unanswerable_rows: list[dict[str, Any]] = []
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
                top1_cosine = vector_top1_cosine(es_client, index, filters, query_vector, candidate_k)
                hits_by_mode = {
                    "hybrid_rrf": hybrid_hits,
                    "bm25_only": bm25_hits,
                    "vector_only": vector_hits,
                }
                if query.get("answerable", True):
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
                        "focus": query.get("focus", "core"),
                        "origin": query.get("origin", "v1"),
                        "top1_vector_similarity": top1_cosine,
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
                else:
                    unanswerable_rows.append(
                        {
                            "id": query["id"],
                            "dataset_id": dataset_id,
                            "question": query["question"],
                            "focus": "unanswerable",
                            "unanswerable_type": query.get("unanswerable_type"),
                            "probe_terms": query.get("probe_terms", []),
                            "top1_vector_similarity": top1_cosine,
                            "modes": {
                                mode: {
                                    "retrieved_count": len(hits),
                                    "nonempty": bool(hits),
                                    "top": [
                                        {
                                            "rank": rank,
                                            "document": hit.get("document_title") or "",
                                            "locator": hit.get("locator") or "",
                                            "snippet": normalize(hit.get("content") or "")[:120],
                                        }
                                        for rank, hit in enumerate(hits[:3], start=1)
                                    ],
                                }
                                for mode, hits in hits_by_mode.items()
                            },
                        }
                    )
    finally:
        es_client.close()
    by_dataset: dict[str, Any] = {}
    for dataset_id in selected_ids:
        rows = [row for row in query_results if row["dataset_id"] == dataset_id]
        by_dataset[dataset_id] = {mode: aggregate(rows, mode, ks, top_k) for mode in MODE_NAMES}
    overall = {mode: aggregate(query_results, mode, ks, top_k) for mode in MODE_NAMES}
    by_focus: dict[str, Any] = {}
    for focus in sorted({row["focus"] for row in query_results}):
        rows = [row for row in query_results if row["focus"] == focus]
        by_focus[focus] = {
            "overall": {mode: aggregate(rows, mode, ks, top_k) for mode in MODE_NAMES},
            "by_dataset": {
                dataset_id: {
                    mode: aggregate([row for row in rows if row["dataset_id"] == dataset_id], mode, ks, top_k)
                    for mode in MODE_NAMES
                }
                for dataset_id in selected_ids
                if any(row["dataset_id"] == dataset_id for row in rows)
            },
        }
    unanswerable_by_dataset = {
        dataset_id: unanswerable_summary(
            [row for row in unanswerable_rows if row["dataset_id"] == dataset_id], top_k
        )
        for dataset_id in selected_ids
        if any(row["dataset_id"] == dataset_id for row in unanswerable_rows)
    }
    unanswerable_by_type = {
        kind: unanswerable_summary([row for row in unanswerable_rows if row["unanswerable_type"] == kind], top_k)
        for kind in sorted({row["unanswerable_type"] for row in unanswerable_rows})
    }
    unanswerable_metrics = {
        "queries": len(unanswerable_rows),
        "overall": unanswerable_summary(unanswerable_rows, top_k),
        "by_dataset": unanswerable_by_dataset,
        "by_type": unanswerable_by_type,
    }
    abstention = abstention_analysis(query_results, unanswerable_rows)
    return {
        "config": {
            "schema_version": int(golden.get("schema_version", 1)),
            "embedding_model": settings.embedding_model,
            "embedding_dimensions": settings.embedding_dimensions,
            "retrieval_candidate_k": candidate_k,
            "retrieval_top_k": top_k,
            "ks": ks,
            "relevance": "a retrieved chunk is relevant when document_title and locator match a gold evidence section",
            "answerable_definition": "answerable queries are scored with Hit@k, MRR and evidence recall; unanswerable queries are not in those denominators",
            "unanswerable_definition": "unanswerable queries have no gold evidence; we report whether retrieval still returns candidates (no abstention) for each mode",
            "focus": {
                "core": "v1 baseline questions retained unchanged",
                "multi_hop": "v2 questions requiring at least two distinct evidence sections",
                "colloquial": "v2 colloquial/paraphrased questions",
                "unanswerable": "v2 questions with no evidence in the current courseware",
            },
            "modes": {
                "hybrid_rrf": "product search_hybrid: ES BM25 + kNN, RRF top-k",
                "bm25_only": "ES BM25 only, top-k",
                "vector_only": "ES kNN only, top-k",
            },
        },
        "metrics": {"overall": overall, "by_dataset": by_dataset},
        "focus_metrics": by_focus,
        "unanswerable_metrics": unanswerable_metrics,
        "abstention_analysis": abstention,
        "failures": failures,
        "query_results": query_results,
        "unanswerable_query_results": unanswerable_rows,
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
        print(
            f"[validate] {dataset_id}: queries={item['queries']} answerable={item['answerable']} "
            f"unanswerable={item['unanswerable']} gold_spans={item['gold_spans']} focus={item['focus']}"
        )
    print(
        f"[validate] total queries={stats['queries']} answerable={stats['answerable']} "
        f"unanswerable={stats['unanswerable']} gold_spans={stats['gold_spans']} focus={stats['focus']}"
    )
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
    golden = {**golden, "datasets": [d for d in golden["datasets"] if d["dataset_id"] in chosen]}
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
            "queries": sum(1 for row in result["query_results"] if row["dataset_id"] == dataset_id)
            + sum(1 for row in result["unanswerable_query_results"] if row["dataset_id"] == dataset_id),
        }
        for dataset_id in selected_ids
    }
    result["golden_set"] = str(args.golden.relative_to(REPO_ROOT))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[done] wrote {args.output.relative_to(REPO_ROOT)}", flush=True)
    ks = result["config"]["ks"]
    top_k = result["config"]["retrieval_top_k"]
    for mode in MODE_NAMES:
        overall = result["metrics"]["overall"][mode]
        hit_bits = " ".join("hit@%s=%.2f" % (k, overall[f"hit@{k}"]["rate"]) for k in ks)
        print(
            f"[answerable:{mode}] {hit_bits} mrr@{top_k}={overall[f'mrr@{top_k}']:.2f}",
            flush=True,
        )
    for focus, focus_data in result["focus_metrics"].items():
        overall = focus_data["overall"]
        h1 = overall["hybrid_rrf"]["hit@1"]["rate"]
        mrr = overall["hybrid_rrf"][f"mrr@{top_k}"]
        print(f"[focus:{focus}] n={overall['hybrid_rrf']['queries']} hybrid_hit@1={h1:.2f} hybrid_mrr@{top_k}={mrr:.2f}", flush=True)
    un = result["unanswerable_metrics"]
    if un["queries"]:
        for mode in MODE_NAMES:
            nonempty = un["overall"]["modes"][mode][f"nonempty@{top_k}"]
            print(f"[unanswerable:{mode}] queries={un['queries']} nonempty@{top_k}={nonempty['rate']:.2f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
