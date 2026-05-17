#!/usr/bin/env python3
"""Resolve a paper URL/ID, download its PDF, extract sections, write summary JSON.

Inputs accepted:
  - arxiv URL:  https://arxiv.org/abs/2405.12345 (with or without vN)
  - arxiv pdf:  https://arxiv.org/pdf/2405.12345 (or .pdf)
  - arxiv id:   2405.12345  or  arxiv:2405.12345
  - direct PDF URL

CLI:
  summarize_paper.py <url-or-id> [--json <path>]
                                 [--pdf-cache <dir>]
                                 [--no-download]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from extract_pdf import extract_sections, first_n_pages_text
from sources_semantic_scholar import enrich_paper as s2_enrich, get_recommendations as s2_recs

SKILL_DIR = Path.home() / ".claude/skills/paper-research"
PDF_CACHE = SKILL_DIR / "cache/pdfs"
EXTRACTED_CACHE = SKILL_DIR / "cache/extracted"

ARXIV_API = "http://export.arxiv.org/api/query"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}

USER_AGENT = "paper-research-skill/0.1 (+https://github.com/) python-urllib"


def _arxiv_id_from(input_str: str) -> str | None:
    s = input_str.strip()
    s = s.replace("arxiv:", "")
    # arXiv URL forms
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,6})(v\d+)?", s, flags=re.IGNORECASE)
    if m:
        return m.group(1)
    # Bare ID with optional version
    m = re.match(r"^([0-9]{4}\.[0-9]{4,6})(v\d+)?$", s)
    if m:
        return m.group(1)
    return None


def _slug_from_id_or_url(input_str: str) -> str:
    aid = _arxiv_id_from(input_str)
    if aid:
        return aid
    # Slugify URL
    s = re.sub(r"^https?://", "", input_str)
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-").lower()
    return s[:120] or "paper"


def _http_get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def resolve_arxiv(arxiv_id: str) -> dict:
    """Hit arXiv API for metadata. Returns dict with title, authors, abstract, published, categories, pdf_url, url."""
    params = urllib.parse.urlencode({"id_list": arxiv_id, "max_results": 1})
    url = f"{ARXIV_API}?{params}"
    raw = _http_get(url)
    root = ET.fromstring(raw)
    entry = root.find("atom:entry", ATOM_NS)
    if entry is None:
        raise RuntimeError(f"arXiv API returned no entry for id={arxiv_id}")

    def t(tag: str) -> str:
        el = entry.find(f"atom:{tag}", ATOM_NS)
        return (el.text or "").strip() if el is not None and el.text else ""

    title = re.sub(r"\s+", " ", t("title"))
    summary = t("summary")
    published = t("published")
    updated = t("updated")
    authors = [
        (a.find("atom:name", ATOM_NS).text or "").strip()
        for a in entry.findall("atom:author", ATOM_NS)
        if a.find("atom:name", ATOM_NS) is not None
    ]
    cats = [c.get("term", "") for c in entry.findall("atom:category", ATOM_NS)]
    abs_url = ""
    pdf_url = ""
    for link in entry.findall("atom:link", ATOM_NS):
        href = link.get("href", "")
        rel = link.get("rel", "")
        typ = link.get("type", "")
        title_attr = link.get("title", "")
        if title_attr == "pdf" or href.endswith(".pdf"):
            pdf_url = href
        elif rel == "alternate" or "/abs/" in href:
            abs_url = href
    if not pdf_url:
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"
    if not abs_url:
        abs_url = f"https://arxiv.org/abs/{arxiv_id}"

    return {
        "source": "arXiv",
        "id_key": f"arxiv:{arxiv_id}",
        "arxiv_id": arxiv_id,
        "title": title,
        "authors": authors,
        "abstract_meta": summary,
        "published": published,
        "updated": updated,
        "categories": cats,
        "url": abs_url,
        "pdf_url": pdf_url,
    }


def resolve_source(input_str: str) -> dict:
    aid = _arxiv_id_from(input_str)
    if aid:
        return resolve_arxiv(aid)
    # Direct PDF URL fallback
    if input_str.lower().endswith(".pdf") or "/pdf/" in input_str:
        slug = _slug_from_id_or_url(input_str)
        return {
            "source": "direct_pdf",
            "id_key": f"url:{slug}",
            "arxiv_id": None,
            "title": "",
            "authors": [],
            "abstract_meta": "",
            "published": "",
            "updated": "",
            "categories": [],
            "url": input_str,
            "pdf_url": input_str,
        }
    raise SystemExit(
        f"could not resolve input '{input_str}': only arXiv URLs/IDs and direct PDF URLs are supported in MVP"
    )


def download_pdf(resolved: dict, cache_dir: Path = PDF_CACHE, timeout: int = 90) -> Path | None:
    if not resolved.get("pdf_url"):
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    slug = resolved.get("arxiv_id") or _slug_from_id_or_url(resolved["pdf_url"])
    out = cache_dir / f"{slug}.pdf"
    if out.exists() and out.stat().st_size > 1000:
        return out
    try:
        data = _http_get(resolved["pdf_url"], timeout=timeout)
    except urllib.error.URLError as e:
        print(f"WARN: PDF download failed for {resolved['pdf_url']}: {e}", file=sys.stderr)
        return None
    if data[:4] != b"%PDF":
        print(f"WARN: downloaded bytes do not look like a PDF (head={data[:20]!r})", file=sys.stderr)
        return None
    out.write_bytes(data)
    return out


def build_summary(
    input_str: str,
    no_download: bool = False,
    pdf_cache: Path = PDF_CACHE,
    enrich_s2: bool = True,
    recommendations_limit: int = 8,
) -> dict:
    resolved = resolve_source(input_str)
    pdf_path = None if no_download else download_pdf(resolved, cache_dir=pdf_cache)
    extracted: dict = {}
    fallback_text = ""
    if pdf_path:
        try:
            extracted = extract_sections(pdf_path)
        except Exception as e:  # extraction is best-effort
            print(f"WARN: PDF extraction failed: {e}", file=sys.stderr)
            extracted = {"warnings": [f"extraction error: {e}"]}
        if not extracted.get("abstract") and not extracted.get("sections"):
            try:
                fallback_text = first_n_pages_text(pdf_path, n=3)
            except Exception as e:
                print(f"WARN: fallback text extraction failed: {e}", file=sys.stderr)

    s2_enrichment: dict | None = None
    s2_recommendations: list = []
    if enrich_s2 and resolved.get("arxiv_id"):
        aid = resolved["arxiv_id"]
        s2_enrichment = s2_enrich(aid)
        if recommendations_limit > 0:
            s2_recommendations = s2_recs(aid, limit=recommendations_limit)

    summary = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "input": input_str,
        "resolved": resolved,
        "local_pdf_path": str(pdf_path) if pdf_path else None,
        "extracted": extracted,
        "fallback_first_pages_text": fallback_text,
        "s2_enrichment": s2_enrichment,
        "s2_recommendations": s2_recommendations,
    }
    # Pick best abstract: prefer arXiv metadata (cleaner), fall back to extracted.
    abstract = resolved.get("abstract_meta") or extracted.get("abstract") or ""
    summary["abstract"] = abstract
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="arXiv URL/ID or direct PDF URL")
    parser.add_argument("--json", dest="json_out", default=None, help="Output JSON path (default: cache/extracted/<slug>.json)")
    parser.add_argument("--pdf-cache", default=str(PDF_CACHE), help="PDF cache dir")
    parser.add_argument("--no-download", action="store_true", help="Skip PDF download — metadata only")
    parser.add_argument("--no-s2", action="store_true", help="Skip Semantic Scholar enrichment")
    parser.add_argument("--recs-limit", type=int, default=8, help="Semantic Scholar recommendations to fetch (0 = none)")
    args = parser.parse_args(argv)

    pdf_cache = Path(args.pdf_cache).expanduser()
    summary = build_summary(
        args.input,
        no_download=args.no_download,
        pdf_cache=pdf_cache,
        enrich_s2=not args.no_s2,
        recommendations_limit=args.recs_limit,
    )
    slug = summary["resolved"].get("arxiv_id") or _slug_from_id_or_url(args.input)
    if args.json_out:
        out = Path(args.json_out).expanduser()
    else:
        EXTRACTED_CACHE.mkdir(parents=True, exist_ok=True)
        out = EXTRACTED_CACHE / f"{slug}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"wrote {out}")
    print(f"  title: {summary['resolved'].get('title','(none)')[:100]}")
    print(f"  pdf:   {summary.get('local_pdf_path') or '(not downloaded)'}")
    print(f"  abstract chars: {len(summary.get('abstract',''))}")
    if summary.get("s2_enrichment"):
        s2 = summary["s2_enrichment"]
        print(f"  s2: cites={s2.get('citation_count')} influential={s2.get('influential_citation_count')} tldr={'yes' if s2.get('tldr') else 'no'}")
    if summary.get("s2_recommendations"):
        print(f"  s2 recs: {len(summary['s2_recommendations'])}")
    if summary["extracted"].get("warnings"):
        print(f"  warnings: {summary['extracted']['warnings']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
