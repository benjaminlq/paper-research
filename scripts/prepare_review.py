#!/usr/bin/env python3
"""Prepare a literature review manifest for a topic.

Workflow:
  1. Expand the topic into 1+ arXiv search queries (auto-derived or user-supplied).
  2. Fetch arXiv results for each query.
  3. Dedup across queries + against state/seen.jsonl (optional).
  4. Score by topic-keyword relevance + recency + category.
  5. Enrich top --enrich-top with Semantic Scholar (tldr, citations).
  6. For top --recs-from candidates, fetch S2 recommendations and append the
     arXiv-resolvable ones into the pool with provenance "via_recs_from:<id>".
  7. Re-score, take top --max-papers, optionally download PDFs.
  8. Write review manifest JSON to cache/reviews/<slug>-<date>.json.

Claude then reads the manifest, spawns parallel reads of the top papers, and
synthesizes into ~/research/reviews/<slug>-<date>.md using templates/literature_review.md.

CLI:
  prepare_review.py "<topic>" [--queries "q1|q2|q3"]
                              [--max-papers 15]
                              [--days 365]
                              [--enrich-top 10]
                              [--recs-from 3]
                              [--download-pdfs]
                              [--include-seen]
                              [--json-output <path>]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from fetch_candidates import (
    SEEN_PATH,
    apply_suppress,
    dedup_against_seen,
    download_pdfs,
    fetch_arxiv,
    filter_by_date,
    load_config,
    score_candidates,
    write_candidates,
)
from fetch_candidates import _merge_duplicates, _prefs_snapshot
from seen_store import normalize_title
from sources_semantic_scholar import enrich_paper as s2_enrich
from sources_semantic_scholar import get_recommendations as s2_recs
from summarize_paper import resolve_arxiv

SKILL_DIR = Path.home() / ".claude/skills/paper-research"
REVIEWS_DIR = SKILL_DIR / "cache/reviews"
PDF_CACHE = SKILL_DIR / "cache/pdfs"


def _slugify(s: str, maxlen: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", s.strip().lower()).strip("-")
    return s[:maxlen] or "topic"


def expand_queries(topic: str, override: list[str] | None) -> list[str]:
    """If override is provided, use those. Otherwise auto-derive."""
    if override:
        return [q.strip() for q in override if q.strip()]
    # Auto: a phrase search, an OR-of-tokens search restricted to common ML cats,
    # and a title-focused search to catch papers that put the topic in the title.
    quoted = f'abs:"{topic}"'
    tokens = [t for t in re.split(r"\W+", topic.lower()) if t and len(t) > 2]
    if tokens:
        or_clause = " AND ".join(f'(abs:{t} OR ti:{t})' for t in tokens[:4])
        return [quoted, or_clause, f'ti:"{topic}"']
    return [quoted]


def fetch_for_queries(
    queries: list[str], sources: dict, max_per_query: int, request_delay: float
) -> tuple[list[dict], list[dict]]:
    """Build a synthetic 'preferences' dict with one topic per query and reuse fetch_arxiv."""
    synthetic_topics = []
    for q in queries:
        synthetic_topics.append({
            "name": f"_review_query_{len(synthetic_topics)}",
            "weight": 1,
            "aliases": [],
            "arxiv_categories": [],
            # carry the verbatim search_query via a side-channel
            "_search_query_override": q,
        })

    # Monkey-patch a tiny helper: build_arxiv_query checks for _search_query_override
    from fetch_candidates import _build_arxiv_query as orig_build

    def patched_build(topic, default_categories):
        if topic.get("_search_query_override"):
            return topic["_search_query_override"]
        return orig_build(topic, default_categories)

    import fetch_candidates as fc_mod
    fc_mod._build_arxiv_query = patched_build
    try:
        prefs = {"topics": synthetic_topics}
        return fetch_arxiv(prefs, sources, max_per_query, request_delay)
    finally:
        fc_mod._build_arxiv_query = orig_build


def _topic_relevance_score(c: dict, topic: str) -> int:
    """Lightweight relevance: count topic phrase + tokens in title/abstract."""
    text = (c.get("title", "") + " " + c.get("abstract", "")).lower()
    score = 0
    if topic.lower() in text:
        score += 10
    for tok in re.split(r"\W+", topic.lower()):
        if len(tok) > 2 and tok in text:
            score += 2
    return score


def score_for_review(candidates: list[dict], topic: str, cfg: dict) -> list[dict]:
    """Score candidates with topic relevance + recency + category (no popularity in review prep)."""
    score_caps = cfg.get("score_caps", {})
    for c in candidates:
        relevance = _topic_relevance_score(c, topic)
        # recency for review: longer horizon than digest — 0..14 over last 365d
        recency = 0
        from datetime import datetime as _dt, timezone as _tz
        from fetch_candidates import _parse_dt
        dt = _parse_dt(c.get("published") or c.get("updated") or "")
        if dt:
            days = (_dt.now(_tz.utc) - dt).days
            if days <= 30:
                recency = 14
            elif days <= 90:
                recency = 10
            elif days <= 180:
                recency = 6
            elif days <= 365:
                recency = 3
        cats = set(c.get("categories", []))
        category = 3 if cats & {"cs.CL", "cs.AI", "cs.LG", "cs.SE", "stat.ML"} else 0
        # S2 boost if already enriched (review prep enriches before final score)
        s2 = c.get("s2_enrichment") or {}
        cc = int(s2.get("citation_count") or 0)
        if cc >= 200:
            citation_boost = 12
        elif cc >= 50:
            citation_boost = 8
        elif cc >= 10:
            citation_boost = 4
        else:
            citation_boost = 0
        total = relevance + recency + category + citation_boost
        c["score"] = total
        c["score_breakdown"] = {
            "relevance": relevance,
            "recency": recency,
            "category": category,
            "citation_boost": citation_boost,
        }
    candidates.sort(key=lambda x: -x.get("score", 0))
    return candidates


def enrich_top(candidates: list[dict], n: int, delay: float = 1.0) -> int:
    """Enrich top-N candidates with S2 metadata. Returns count enriched."""
    enriched = 0
    for c in candidates[:n]:
        aid = c.get("arxiv_id")
        if not aid:
            continue
        info = s2_enrich(aid)
        if info:
            c["s2_enrichment"] = info
            enriched += 1
        time.sleep(delay)
    return enriched


def expand_via_recommendations(
    candidates: list[dict],
    recs_from: int,
    per_paper: int = 8,
    delay: float = 1.0,
) -> list[dict]:
    """For top-`recs_from` candidates, fetch S2 recommendations and resolve any new arXiv IDs."""
    known_ids = {c.get("arxiv_id") for c in candidates if c.get("arxiv_id")}
    added: list[dict] = []
    for src in candidates[:recs_from]:
        aid = src.get("arxiv_id")
        if not aid:
            continue
        recs = s2_recs(aid, limit=per_paper)
        time.sleep(delay)
        for r in recs:
            rec_arxiv = r.get("arxiv_id")
            if not rec_arxiv or rec_arxiv in known_ids:
                continue
            try:
                meta = resolve_arxiv(rec_arxiv)
            except Exception as e:
                print(f"WARN: failed to resolve recommendation arXiv:{rec_arxiv}: {e}", file=sys.stderr)
                continue
            time.sleep(0.5)
            cand = {
                "source": "arXiv",
                "id_key": meta["id_key"],
                "title_key": normalize_title(meta.get("title", "")),
                "arxiv_id": meta["arxiv_id"],
                "title": meta.get("title"),
                "authors": meta.get("authors", []),
                "abstract": meta.get("abstract_meta", ""),
                "published": meta.get("published"),
                "updated": meta.get("updated"),
                "categories": meta.get("categories", []),
                "url": meta.get("url"),
                "pdf_url": meta.get("pdf_url"),
                "matched_topics": ["(via_recommendations)"],
                "via_recs_from": aid,
            }
            known_ids.add(rec_arxiv)
            added.append(cand)
    return added


def cmd_prepare(args: argparse.Namespace) -> int:
    bundle = load_config()
    cfg = bundle["config"]
    sources = bundle["sources"]
    prefs = bundle["preferences"]

    queries = expand_queries(args.topic, args.queries.split("|") if args.queries else None)
    print(f"queries ({len(queries)}):", file=sys.stderr)
    for q in queries:
        print(f"  - {q}", file=sys.stderr)

    arxiv_cfg = sources.get("arxiv", {})
    max_per_query = int(args.per_query or arxiv_cfg.get("max_results_per_query", 30))
    request_delay = float(
        arxiv_cfg.get("request_delay_seconds", cfg.get("arxiv_request_delay_seconds", 3))
    )

    fetched, failures = fetch_for_queries(queries, sources, max_per_query, request_delay)
    n_fetched = len(fetched)

    merged = _merge_duplicates(fetched)
    n_merged = len(merged)

    merged, n_old = filter_by_date(merged, args.days)
    merged, n_suppressed = apply_suppress(merged, prefs.get("suppress", []))
    if not args.include_seen:
        merged, n_seen = dedup_against_seen(merged, SEEN_PATH)
    else:
        n_seen = 0

    # Initial score without S2 enrichment
    merged = score_for_review(merged, args.topic, cfg)

    # Enrich top-N
    enriched_n = 0
    if args.enrich_top > 0:
        print(f"enriching top {args.enrich_top} with Semantic Scholar...", file=sys.stderr)
        enriched_n = enrich_top(merged, args.enrich_top, delay=1.0)
        # Re-score with citation boost factored in
        merged = score_for_review(merged, args.topic, cfg)

    # Expand via recommendations
    added: list[dict] = []
    if args.recs_from > 0:
        print(f"fetching S2 recommendations for top {args.recs_from}...", file=sys.stderr)
        added = expand_via_recommendations(merged, args.recs_from, per_paper=args.recs_per_paper, delay=1.0)
        if added:
            merged.extend(added)
            merged = _merge_duplicates(merged)
            merged, _ = apply_suppress(merged, prefs.get("suppress", []))
            if not args.include_seen:
                merged, _ = dedup_against_seen(merged, SEEN_PATH)
            merged = score_for_review(merged, args.topic, cfg)

    kept = merged[: args.max_papers]

    if args.download_pdfs and kept:
        timeout = int(cfg.get("pdf_download_timeout_seconds", 60))
        print(f"downloading {len(kept)} PDF(s)...", file=sys.stderr)
        download_pdfs(kept, PDF_CACHE, timeout)

    counters = {
        "fetched": n_fetched,
        "after_merge": n_merged,
        "skipped_old": n_old,
        "skipped_suppressed": n_suppressed,
        "skipped_seen": n_seen,
        "added_via_recs": len(added),
        "enriched_s2": enriched_n,
        "candidates": len(kept),
    }

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    slug = _slugify(args.topic)
    if args.json_output:
        out = Path(args.json_output).expanduser()
    else:
        REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
        out = REVIEWS_DIR / f"{slug}-{today}.json"

    snapshot = _prefs_snapshot(prefs)
    snapshot["review_topic"] = args.topic
    snapshot["review_queries"] = queries

    write_candidates(
        kept,
        out,
        mode="review",
        prefs_snapshot=snapshot,
        counters=counters,
        source_failures=failures,
    )
    print(f"wrote {out}")
    print(f"  counters: {counters}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("topic", help="Topic phrase for the review")
    parser.add_argument("--queries", default=None, help="Pipe-separated arXiv search queries (overrides auto-expansion)")
    parser.add_argument("--max-papers", type=int, default=15)
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--per-query", type=int, default=0, help="Override max_results per arXiv query (0=config default)")
    parser.add_argument("--enrich-top", type=int, default=10, help="Enrich top-N with Semantic Scholar (0 = skip)")
    parser.add_argument("--recs-from", type=int, default=3, help="Fetch S2 recommendations from top-N (0 = skip)")
    parser.add_argument("--recs-per-paper", type=int, default=6)
    parser.add_argument("--download-pdfs", action="store_true")
    parser.add_argument("--include-seen", action="store_true", help="Do not filter against seen.jsonl")
    parser.add_argument("--json-output", default=None)
    args = parser.parse_args(argv)
    return cmd_prepare(args)


if __name__ == "__main__":
    sys.exit(main())
