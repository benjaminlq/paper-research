#!/usr/bin/env python3
"""Fetch, dedup, score, and rank paper candidates for a digest run.

Workflow:
  1. Load preferences (topics + weights + suppress) and sources config.
  2. For each topic, query arXiv (one API call per topic).
  3. Dedup across queries + against state/seen.jsonl.
  4. Score: relevance (topic weight × keyword matches) + recency + category + popularity + artifact.
  5. Filter suppress matches, drop candidates outside the date window.
  6. Sort by score desc, take top --max-items.
  7. Optionally download PDFs for the kept set.
  8. Write manifest JSON.

Post-step (separate invocation):
  --mark-seen <manifest.json> --reported-in <report.md>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from seen_store import (
    DEFAULT_PATH as SEEN_PATH,
    append_seen,
    load_seen,
    normalize_title,
)
from sources_huggingface import (
    build_trend_index,
    fetch_recent as fetch_hf_recent,
    hf_artifact_score,
    hf_popularity_score,
)

SKILL_DIR = Path.home() / ".claude/skills/paper-research"
STATE_DIR = SKILL_DIR / "state"
CACHE_DIR = SKILL_DIR / "cache"
CANDIDATES_DIR = CACHE_DIR / "candidates"
PDF_CACHE = CACHE_DIR / "pdfs"

USER_AGENT = "paper-research-skill/0.1 (+https://github.com/) python-urllib"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}


# ---------- config / preferences loading ----------

def _load_yaml(path: Path, default: dict | None = None) -> dict:
    if not path.exists():
        if default is not None:
            return default
        raise SystemExit(f"missing config: {path}")
    with path.open() as fh:
        return yaml.safe_load(fh) or {}


def load_config(state_dir: Path = STATE_DIR) -> dict:
    cfg = _load_yaml(state_dir / "config.yaml")
    srcs = _load_yaml(state_dir / "sources.yaml")
    prefs = _load_yaml(state_dir / "preferences.yaml")
    if not prefs.get("topics"):
        raise SystemExit(
            "preferences.yaml has no topics. Add one first:\n"
            "  python3 ~/.claude/skills/paper-research/scripts/update_preferences.py add \"LLM agents\" --weight 9"
        )
    return {"config": cfg, "sources": srcs, "preferences": prefs}


# ---------- arXiv fetch ----------

def _build_arxiv_query(topic: dict, default_categories: list[str]) -> str:
    """Build arXiv search_query for a topic. Categories optional."""
    terms = [topic["name"]] + list(topic.get("aliases") or [])
    # quote multi-word terms
    abs_clauses = [f'abs:"{t}"' if " " in t else f"abs:{t}" for t in terms if t]
    cats = topic.get("arxiv_categories") or default_categories
    cat_clauses = [f"cat:{c}" for c in cats if c]
    parts = []
    if abs_clauses:
        parts.append("(" + " OR ".join(abs_clauses) + ")")
    if cat_clauses:
        parts.append("(" + " OR ".join(cat_clauses) + ")")
    return " AND ".join(parts) if parts else f'abs:"{topic["name"]}"'


def _http_get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _parse_arxiv_atom(raw: bytes, topic_name: str) -> list[dict]:
    root = ET.fromstring(raw)
    out: list[dict] = []
    for entry in root.findall("atom:entry", ATOM_NS):
        def t(tag: str) -> str:
            el = entry.find(f"atom:{tag}", ATOM_NS)
            return (el.text or "").strip() if el is not None and el.text else ""

        id_url = t("id")
        m = re.search(r"abs/([0-9]{4}\.[0-9]{4,6})(v\d+)?", id_url)
        if not m:
            continue
        arxiv_id = m.group(1)
        title = re.sub(r"\s+", " ", t("title"))
        abstract = t("summary")
        published = t("published")
        updated = t("updated")
        authors = [
            (a.find("atom:name", ATOM_NS).text or "").strip()
            for a in entry.findall("atom:author", ATOM_NS)
            if a.find("atom:name", ATOM_NS) is not None
        ]
        cats = [c.get("term", "") for c in entry.findall("atom:category", ATOM_NS)]
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"
        abs_url = f"https://arxiv.org/abs/{arxiv_id}"
        for link in entry.findall("atom:link", ATOM_NS):
            href = link.get("href", "")
            if link.get("title") == "pdf":
                pdf_url = href
            elif link.get("rel") == "alternate":
                abs_url = href

        out.append({
            "source": "arXiv",
            "id_key": f"arxiv:{arxiv_id}",
            "title_key": normalize_title(title),
            "arxiv_id": arxiv_id,
            "title": title,
            "authors": authors,
            "abstract": abstract,
            "published": published,
            "updated": updated,
            "categories": cats,
            "url": abs_url,
            "pdf_url": pdf_url,
            "matched_topics": [topic_name],
            "matched_via_query": True,
        })
    return out


def fetch_arxiv(prefs: dict, sources: dict, max_per_topic: int, request_delay: float) -> tuple[list[dict], list[dict]]:
    """Returns (candidates, source_failures)."""
    arxiv_cfg = sources.get("arxiv", {})
    base_url = arxiv_cfg.get("base_url", "http://export.arxiv.org/api/query")
    default_categories = arxiv_cfg.get("default_categories", [])
    all_candidates: list[dict] = []
    failures: list[dict] = []

    for topic in prefs["topics"]:
        query = _build_arxiv_query(topic, default_categories)
        params = urllib.parse.urlencode({
            "search_query": query,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
            "start": 0,
            "max_results": max_per_topic,
        })
        url = f"{base_url}?{params}"
        try:
            raw = _http_get(url)
            entries = _parse_arxiv_atom(raw, topic["name"])
            all_candidates.extend(entries)
        except (urllib.error.URLError, ET.ParseError) as e:
            failures.append({
                "source": "arXiv",
                "topic": topic["name"],
                "query": query,
                "error": str(e),
            })
        time.sleep(request_delay)

    return all_candidates, failures


# ---------- dedup, score, filter ----------

def _merge_duplicates(candidates: list[dict]) -> list[dict]:
    """Merge candidates that share id_key — union matched_topics."""
    by_id: dict[str, dict] = {}
    for c in candidates:
        key = c["id_key"]
        if key in by_id:
            existing = by_id[key]
            for t in c.get("matched_topics", []):
                if t not in existing["matched_topics"]:
                    existing["matched_topics"].append(t)
        else:
            by_id[key] = c
    return list(by_id.values())


def _parse_dt(s: str) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def filter_by_date(candidates: list[dict], days: int) -> tuple[list[dict], int]:
    if not days or days <= 0:
        return candidates, 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    kept, dropped = [], 0
    for c in candidates:
        dt = _parse_dt(c.get("published") or c.get("updated") or "")
        if dt and dt < cutoff:
            dropped += 1
            continue
        kept.append(c)
    return kept, dropped


def dedup_against_seen(candidates: list[dict], seen_path: Path) -> tuple[list[dict], int]:
    id_keys, title_keys = load_seen(seen_path)
    kept, dropped = [], 0
    for c in candidates:
        if c["id_key"] in id_keys or (c.get("title_key") and c["title_key"] in title_keys):
            dropped += 1
            continue
        kept.append(c)
    return kept, dropped


def apply_suppress(candidates: list[dict], suppress_terms: list[str]) -> tuple[list[dict], int]:
    if not suppress_terms:
        return candidates, 0
    lowered = [s.lower() for s in suppress_terms if s]
    kept, dropped = [], 0
    for c in candidates:
        haystack = (c.get("title", "") + " " + c.get("abstract", "")).lower()
        if any(term in haystack for term in lowered):
            dropped += 1
            continue
        kept.append(c)
    return kept, dropped


# ---------- scoring ----------

def _count_term(text: str, term: str) -> int:
    if not term:
        return 0
    return len(re.findall(r"\b" + re.escape(term.lower()) + r"\b", text.lower()))


def score_candidate(c: dict, prefs: dict, score_caps: dict) -> dict:
    text = (c.get("title", "") + " " + c.get("abstract", "")).lower()

    # relevance: sum across topics of weight × count(term) capped per-topic
    relevance = 0
    for topic in prefs["topics"]:
        terms = [topic["name"]] + list(topic.get("aliases") or [])
        per_topic = 0
        for term in terms:
            per_topic += _count_term(text, term)
        # cap per-topic match count at 4 to prevent one keyword dominating
        per_topic = min(per_topic, 4)
        relevance += per_topic * int(topic.get("weight", 5))

    # recency: 0..7 points for last 7 days
    recency = 0
    dt = _parse_dt(c.get("published") or c.get("updated") or "")
    if dt:
        age_days = (datetime.now(timezone.utc) - dt).days
        if age_days <= 0:
            recency = 7
        elif age_days <= 7:
            recency = 7 - age_days

    # category: +3 if any matches default ML/CS categories
    cats = set(c.get("categories", []))
    category = 3 if cats & {"cs.CL", "cs.AI", "cs.LG", "cs.SE", "stat.ML"} else 0

    # popularity: HF upvotes/comments via trend_signals
    pop_cap = int(score_caps.get("popularity", 45))
    hf_trend = None
    for ts in c.get("trend_signals", []):
        if ts.get("source") == "huggingface_daily":
            hf_trend = ts
            break
    popularity = hf_popularity_score(hf_trend, cap=pop_cap)

    # artifact: github mention in abstract OR HF-reported github repo
    art_cap = int(score_caps.get("artifact", 15))
    artifact_kw = 0
    for kw in ("github.com", "github.io", "open-source", "open source", "code release", "we release", "dataset"):
        if kw in text:
            artifact_kw = 5
            break
    artifact_hf = hf_artifact_score(hf_trend, cap=art_cap)
    artifact = min(max(artifact_kw, artifact_hf), art_cap)

    total = relevance + recency + category + popularity + artifact

    c["score"] = total
    c["score_breakdown"] = {
        "relevance": relevance,
        "recency": recency,
        "category": category,
        "popularity": popularity,
        "artifact": artifact,
    }
    return c


def score_candidates(candidates: list[dict], prefs: dict, score_caps: dict) -> list[dict]:
    for c in candidates:
        score_candidate(c, prefs, score_caps)
    candidates.sort(
        key=lambda x: (
            -x.get("score", 0),
            -(int((x.get("published") or "0").replace("-", "").replace(":", "").replace("T", "").replace("Z", "")[:8] or 0)),
        )
    )
    return candidates


# ---------- pdf download ----------

def download_pdfs(candidates: list[dict], cache_dir: Path, timeout: int) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    for c in candidates:
        url = c.get("pdf_url")
        if not url:
            c["local_pdf_path"] = None
            continue
        slug = c.get("arxiv_id") or re.sub(r"[^A-Za-z0-9._-]+", "-", c.get("id_key", "paper"))
        out = cache_dir / f"{slug}.pdf"
        if out.exists() and out.stat().st_size > 1000:
            c["local_pdf_path"] = str(out)
            continue
        try:
            data = _http_get(url, timeout=timeout)
            if data[:4] != b"%PDF":
                print(f"WARN: not a PDF for {url}", file=sys.stderr)
                c["local_pdf_path"] = None
                continue
            out.write_bytes(data)
            c["local_pdf_path"] = str(out)
        except urllib.error.URLError as e:
            print(f"WARN: PDF download failed for {url}: {e}", file=sys.stderr)
            c["local_pdf_path"] = None


# ---------- manifest ----------

def write_candidates(
    candidates: list[dict],
    out_path: Path,
    mode: str,
    prefs_snapshot: dict,
    counters: dict,
    source_failures: list[dict],
) -> dict:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "mode": mode,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "preferences_snapshot": prefs_snapshot,
        "source_failures": source_failures,
        "counters": counters,
        "candidates": candidates,
    }
    out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


def _prefs_snapshot(prefs: dict) -> dict:
    return {
        "topics": [
            {"name": t["name"], "weight": t.get("weight"), "aliases": t.get("aliases") or []}
            for t in prefs.get("topics", [])
        ],
        "suppress": list(prefs.get("suppress", [])),
        "sources_enabled": list(prefs.get("sources_enabled", [])),
    }


# ---------- mark-seen post-step ----------

def cmd_mark_seen(args: argparse.Namespace) -> int:
    manifest_path = Path(args.mark_seen).expanduser()
    if not manifest_path.exists():
        raise SystemExit(f"manifest not found: {manifest_path}")
    manifest = json.loads(manifest_path.read_text())
    candidates = manifest.get("candidates", [])
    mode = manifest.get("mode", "unknown")
    n = append_seen(SEEN_PATH, candidates, args.reported_in, mode)
    print(f"appended {n} entries to {SEEN_PATH}")
    return 0


# ---------- main ----------

def cmd_fetch(args: argparse.Namespace) -> int:
    bundle = load_config()
    cfg = bundle["config"]
    sources = bundle["sources"]
    prefs = bundle["preferences"]

    arxiv_cfg = sources.get("arxiv", {})
    max_per_topic = int(arxiv_cfg.get("max_results_per_query", 50))
    request_delay = float(
        arxiv_cfg.get("request_delay_seconds", cfg.get("arxiv_request_delay_seconds", 3))
    )

    print(f"fetching arXiv for {len(prefs['topics'])} topic(s)...", file=sys.stderr)
    fetched, failures = fetch_arxiv(prefs, sources, max_per_topic, request_delay)
    n_fetched = len(fetched)

    merged = _merge_duplicates(fetched)
    n_merged = len(merged)

    merged, n_old = filter_by_date(merged, args.days)
    merged, n_suppressed = apply_suppress(merged, prefs.get("suppress", []))
    merged, n_seen = dedup_against_seen(merged, SEEN_PATH)

    # Attach trend_signals from HuggingFace daily papers when enabled
    sources_enabled = set(prefs.get("sources_enabled", []))
    if "huggingface" in sources_enabled and not args.no_hf:
        hf_days = int(cfg.get("hf_lookback_days", 3))
        try:
            print(f"fetching HuggingFace daily papers (last {hf_days} day(s))...", file=sys.stderr)
            hf_entries = fetch_hf_recent(days=hf_days)
            hf_index = build_trend_index(hf_entries)
            for c in merged:
                aid = c.get("arxiv_id")
                if aid and aid in hf_index:
                    c.setdefault("trend_signals", []).append(hf_index[aid])
        except Exception as e:
            failures.append({"source": "huggingface_daily", "error": str(e)})

    merged = score_candidates(merged, prefs, cfg.get("score_caps", {}))
    kept = merged[: args.max_items]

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
        "candidates": len(kept),
    }

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if args.json_output:
        out = Path(args.json_output).expanduser()
    else:
        CANDIDATES_DIR.mkdir(parents=True, exist_ok=True)
        out = CANDIDATES_DIR / f"{today}.json"

    write_candidates(
        kept,
        out,
        mode=args.mode,
        prefs_snapshot=_prefs_snapshot(prefs),
        counters=counters,
        source_failures=failures,
    )

    print(f"wrote {out}")
    print(f"  counters: {counters}")
    if failures:
        print(f"  source_failures: {len(failures)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="digest", choices=["digest", "review"], help="Run mode")
    parser.add_argument("--max-items", type=int, default=5)
    parser.add_argument("--days", type=int, default=2, help="Date window in days (0 = unlimited)")
    parser.add_argument("--download-pdfs", action="store_true")
    parser.add_argument("--json-output", default=None)
    parser.add_argument("--no-hf", action="store_true", help="Skip HuggingFace trend fetch even if enabled")
    parser.add_argument("--mark-seen", default=None, metavar="MANIFEST",
                        help="Post-step: mark candidates in MANIFEST as seen")
    parser.add_argument("--reported-in", default="", help="Report path recorded with each seen entry")
    args = parser.parse_args(argv)

    if args.mark_seen:
        return cmd_mark_seen(args)
    return cmd_fetch(args)


if __name__ == "__main__":
    sys.exit(main())
