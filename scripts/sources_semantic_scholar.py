#!/usr/bin/env python3
"""Semantic Scholar Graph API helpers.

No API key required (rate-limited per shared IP — gracefully degrades on 429).
Set SEMANTIC_SCHOLAR_API_KEY env var to lift the rate limit.

Endpoints used:
  GET /graph/v1/paper/<id>?fields=tldr,citationCount,...
  GET /recommendations/v1/papers/forpaper/<id>?fields=...&limit=N
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GRAPH_BASE = "https://api.semanticscholar.org/graph/v1"
RECS_BASE = "https://api.semanticscholar.org/recommendations/v1"
USER_AGENT = "paper-research-skill/0.1 (+https://github.com/) python-urllib"

DEFAULT_ENRICH_FIELDS = ",".join([
    "tldr",
    "citationCount",
    "influentialCitationCount",
    "referenceCount",
    "year",
    "venue",
    "openAccessPdf",
])


class S2RateLimited(Exception):
    pass


def _http_get(url: str, timeout: int = 20, retries: int = 1, retry_sleep: float = 2.0) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY") or os.environ.get("S2_API_KEY")
    if key:
        headers["x-api-key"] = key
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 429:
                if attempt < retries:
                    time.sleep(retry_sleep * (attempt + 1))
                    continue
                raise S2RateLimited(f"429 from {url}") from e
            last_err = e
            break
        except urllib.error.URLError as e:
            last_err = e
            break
    if last_err:
        raise last_err
    raise RuntimeError("unreachable")


def enrich_paper(arxiv_id: str, fields: str = DEFAULT_ENRICH_FIELDS, timeout: int = 15) -> dict | None:
    """Return enrichment dict for an arXiv paper, or None on failure/rate-limit."""
    aid = arxiv_id.replace("arxiv:", "").lstrip("v")
    params = urllib.parse.urlencode({"fields": fields})
    url = f"{GRAPH_BASE}/paper/arXiv:{aid}?{params}"
    try:
        raw = _http_get(url, timeout=timeout)
    except S2RateLimited:
        print(f"WARN: S2 rate-limited for {arxiv_id}", file=sys.stderr)
        return None
    except (urllib.error.URLError, urllib.error.HTTPError) as e:
        print(f"WARN: S2 enrich failed for {arxiv_id}: {e}", file=sys.stderr)
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        return None
    if "message" in data and not data.get("paperId"):
        # error wrapper
        return None
    tldr = data.get("tldr") or {}
    return {
        "source": "semantic_scholar",
        "tldr": tldr.get("text") if isinstance(tldr, dict) else tldr,
        "citation_count": data.get("citationCount"),
        "influential_citation_count": data.get("influentialCitationCount"),
        "reference_count": data.get("referenceCount"),
        "year": data.get("year"),
        "venue": data.get("venue"),
        "open_access_pdf_url": (data.get("openAccessPdf") or {}).get("url") if isinstance(data.get("openAccessPdf"), dict) else None,
        "paper_id": data.get("paperId"),
    }


def get_recommendations(
    arxiv_id: str,
    limit: int = 10,
    fields: str = "title,year,authors.name,externalIds,abstract",
    timeout: int = 15,
) -> list[dict]:
    """Return list of recommended papers (each with externalIds.ArXiv when available). Empty on failure."""
    aid = arxiv_id.replace("arxiv:", "").lstrip("v")
    params = urllib.parse.urlencode({"fields": fields, "limit": limit})
    url = f"{RECS_BASE}/papers/forpaper/arXiv:{aid}?{params}"
    try:
        raw = _http_get(url, timeout=timeout)
    except S2RateLimited:
        print(f"WARN: S2 recs rate-limited for {arxiv_id}", file=sys.stderr)
        return []
    except (urllib.error.URLError, urllib.error.HTTPError) as e:
        print(f"WARN: S2 recs failed for {arxiv_id}: {e}", file=sys.stderr)
        return []
    try:
        data = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        return []
    recs = data.get("recommendedPapers") or []
    out: list[dict] = []
    for r in recs:
        ext = r.get("externalIds") or {}
        arxiv = ext.get("ArXiv")
        out.append({
            "paper_id": r.get("paperId"),
            "title": r.get("title"),
            "year": r.get("year"),
            "arxiv_id": arxiv,
            "doi": ext.get("DOI"),
            "abstract": r.get("abstract"),
            "authors": [a.get("name") for a in (r.get("authors") or []) if a.get("name")],
        })
    return out


def s2_citation_score(enrich: dict | None, cap: int = 45) -> int:
    """Convert citation counts to a popularity-style boost."""
    if not enrich:
        return 0
    score = 0
    cc = int(enrich.get("citation_count") or 0)
    icc = int(enrich.get("influential_citation_count") or 0)
    # Citation tiers (log-ish)
    if cc >= 1000:
        score += 25
    elif cc >= 100:
        score += 15
    elif cc >= 20:
        score += 8
    elif cc >= 5:
        score += 4
    # Influential citations get extra weight (Semantic Scholar's signal of substantive use)
    if icc >= 50:
        score += 15
    elif icc >= 10:
        score += 8
    elif icc >= 3:
        score += 4
    return min(score, cap)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_enrich = sub.add_parser("enrich", help="Enrich a single arXiv paper")
    p_enrich.add_argument("arxiv_id")
    p_enrich.add_argument("--json", dest="json_out", default=None)

    p_recs = sub.add_parser("recommend", help="Get recommendations for a paper")
    p_recs.add_argument("arxiv_id")
    p_recs.add_argument("--limit", type=int, default=10)
    p_recs.add_argument("--json", dest="json_out", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "enrich":
        result = enrich_paper(args.arxiv_id) or {"error": "enrichment failed or rate-limited"}
    else:
        result = {"recommendations": get_recommendations(args.arxiv_id, limit=args.limit)}

    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json_out:
        out = Path(args.json_out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(payload)
        print(f"wrote {out}")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
