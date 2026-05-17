#!/usr/bin/env python3
"""HuggingFace daily papers source.

Endpoint: https://huggingface.co/api/daily_papers
Returns up to ~50 trending papers per day with upvotes, github repos, AI summaries.

CLI:
  sources_huggingface.py [--days N] [--json <out>]
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DAILY_PAPERS_URL = "https://huggingface.co/api/daily_papers"
USER_AGENT = "paper-research-skill/0.1 (+https://github.com/) python-urllib"


def _http_get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_day(day: date, timeout: int = 20) -> list[dict]:
    """Fetch HF daily papers for a specific date. Returns list of HF entries.

    Each entry has top-level keys: paper, publishedAt, title, summary, thumbnail, numComments.
    paper sub-keys: id (arxiv id), authors, title, summary, upvotes, githubRepo, githubStars, ai_summary, ai_keywords.
    """
    params = urllib.parse.urlencode({"date": day.isoformat()})
    url = f"{DAILY_PAPERS_URL}?{params}"
    try:
        raw = _http_get(url, timeout=timeout)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, list):
            return []
        return data
    except (urllib.error.URLError, json.JSONDecodeError) as e:
        print(f"WARN: HF fetch failed for {day}: {e}", file=sys.stderr)
        return []


def fetch_recent(days: int = 3, timeout: int = 20) -> list[dict]:
    """Fetch HF daily papers across the last N days (including today).

    Returns flat list of HF entries, annotated with `fetched_for_date` for each.
    Deduplicated by paper.id, keeping the entry with the highest upvotes.
    """
    today = datetime.now(timezone.utc).date()
    all_entries: list[dict] = []
    seen_ids: dict[str, dict] = {}
    for offset in range(days):
        d = today - timedelta(days=offset)
        entries = fetch_day(d, timeout=timeout)
        for e in entries:
            e["fetched_for_date"] = d.isoformat()
            pid = (e.get("paper") or {}).get("id")
            if not pid:
                continue
            prior = seen_ids.get(pid)
            if prior is None:
                seen_ids[pid] = e
            else:
                # keep entry with higher upvotes
                if (e.get("paper", {}).get("upvotes", 0) or 0) > (prior.get("paper", {}).get("upvotes", 0) or 0):
                    seen_ids[pid] = e
        all_entries.extend(entries)
    return list(seen_ids.values())


def build_trend_index(entries: list[dict]) -> dict[str, dict]:
    """Index HF entries by arxiv id → trend signal dict for use in scoring."""
    index: dict[str, dict] = {}
    for e in entries:
        paper = e.get("paper") or {}
        arxiv_id = paper.get("id")
        if not arxiv_id:
            continue
        index[arxiv_id] = {
            "source": "huggingface_daily",
            "date": e.get("fetched_for_date"),
            "upvotes": int(paper.get("upvotes") or 0),
            "num_comments": int(e.get("numComments") or 0),
            "github_repo": paper.get("githubRepo") or None,
            "github_stars": int(paper.get("githubStars") or 0) if paper.get("githubStars") else 0,
            "project_page": paper.get("projectPage") or None,
            "ai_summary": paper.get("ai_summary") or None,
            "ai_keywords": paper.get("ai_keywords") or [],
            "submitted_by": (e.get("submittedBy") or {}).get("name"),
        }
    return index


def hf_popularity_score(trend: dict | None, cap: int = 45) -> int:
    """Convert a trend signal dict to a 0..cap popularity score."""
    if not trend:
        return 0
    score = 0
    # Upvotes: log-ish scaling — 10=5, 30=10, 100=20, 200=30
    upvotes = trend.get("upvotes", 0) or 0
    if upvotes >= 200:
        score += 30
    elif upvotes >= 100:
        score += 20
    elif upvotes >= 30:
        score += 10
    elif upvotes >= 10:
        score += 5
    # Comments add small boost
    score += min(int(trend.get("num_comments", 0) or 0), 5)
    # GitHub presence
    if trend.get("github_repo"):
        score += 5
    return min(score, cap)


def hf_artifact_score(trend: dict | None, cap: int = 15) -> int:
    """Github repo / project page contributes to artifact score."""
    if not trend:
        return 0
    score = 0
    if trend.get("github_repo"):
        score += 8
        stars = trend.get("github_stars", 0) or 0
        if stars >= 500:
            score += 5
        elif stars >= 100:
            score += 3
        elif stars >= 10:
            score += 1
    if trend.get("project_page"):
        score += 2
    return min(score, cap)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=3, help="Lookback window")
    parser.add_argument("--json", dest="json_out", default=None, help="Write trend index JSON")
    args = parser.parse_args(argv)

    entries = fetch_recent(args.days)
    index = build_trend_index(entries)
    print(f"fetched {len(entries)} HF entries across {args.days} day(s); indexed {len(index)} unique arxiv ids", file=sys.stderr)
    payload = {"index": index, "fetched_at": datetime.now(timezone.utc).isoformat(), "days": args.days}
    if args.json_out:
        out = Path(args.json_out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
        print(f"wrote {out}")
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
