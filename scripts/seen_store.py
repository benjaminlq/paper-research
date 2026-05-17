#!/usr/bin/env python3
"""Dedup store for paper-research.

Append-only JSONL of papers that have already appeared in a digest or summary.
Importable (load_seen, append_seen, mark_unseen) and CLI (--list, --mark-unseen).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

DEFAULT_PATH = Path.home() / ".claude/skills/paper-research/state/seen.jsonl"

_PUNCT_RE = re.compile(r"[^\w\s]", flags=re.UNICODE)
_WS_RE = re.compile(r"\s+")


def normalize_title(title: str) -> str:
    if not title:
        return ""
    t = title.strip().lower()
    t = _PUNCT_RE.sub(" ", t)
    t = _WS_RE.sub(" ", t).strip()
    return t


def load_seen(path: Path = DEFAULT_PATH) -> tuple[set[str], set[str]]:
    """Return (id_keys, title_keys) seen so far."""
    id_keys: set[str] = set()
    title_keys: set[str] = set()
    if not path.exists():
        return id_keys, title_keys
    with path.open() as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("id_key"):
                id_keys.add(rec["id_key"])
            if rec.get("title_key"):
                title_keys.add(rec["title_key"])
    return id_keys, title_keys


def append_seen(
    path: Path,
    candidates: Iterable[dict],
    report_path: str,
    mode: str,
) -> int:
    """Append seen records. Returns number written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat()
    written = 0
    with path.open("a") as fh:
        for c in candidates:
            rec = {
                "seen_at": now,
                "mode": mode,
                "id_key": c.get("id_key"),
                "title_key": c.get("title_key") or normalize_title(c.get("title", "")),
                "source": c.get("source"),
                "title": c.get("title"),
                "url": c.get("url"),
                "published": c.get("published"),
                "reported_in": report_path,
            }
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            written += 1
    return written


def mark_unseen(path: Path, id_key: str) -> int:
    """Remove all entries matching id_key. Returns count removed."""
    if not path.exists():
        return 0
    kept: list[str] = []
    removed = 0
    with path.open() as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                kept.append(line)
                continue
            if rec.get("id_key") == id_key:
                removed += 1
                continue
            kept.append(line)
    if removed:
        path.write_text("".join(kept))
    return removed


def _cmd_list(args: argparse.Namespace) -> int:
    path = Path(args.path).expanduser()
    id_keys, title_keys = load_seen(path)
    print(f"seen_store: {path}")
    print(f"  id_keys:    {len(id_keys)}")
    print(f"  title_keys: {len(title_keys)}")
    if args.show and id_keys:
        for k in sorted(id_keys)[: args.show]:
            print(f"  - {k}")
    return 0


def _cmd_mark_unseen(args: argparse.Namespace) -> int:
    path = Path(args.path).expanduser()
    n = mark_unseen(path, args.id_key)
    print(f"removed {n} entries for id_key={args.id_key}")
    return 0


def _cmd_mark_summary(args: argparse.Namespace) -> int:
    """Mark a single paper (from a summarize_paper.py extract JSON) as seen."""
    extracted_path = Path(args.extracted_json).expanduser()
    if not extracted_path.exists():
        raise SystemExit(f"extracted json not found: {extracted_path}")
    data = json.loads(extracted_path.read_text())
    r = data.get("resolved") or {}
    if not r.get("id_key"):
        raise SystemExit("extracted json has no resolved.id_key")
    cand = {
        "id_key": r["id_key"],
        "title_key": normalize_title(r.get("title", "")),
        "source": r.get("source"),
        "title": r.get("title"),
        "url": r.get("url"),
        "published": r.get("published"),
    }
    n = append_seen(Path(args.path).expanduser(), [cand], args.reported_in, "summary")
    print(f"appended {n} entry for {r['id_key']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", default=str(DEFAULT_PATH), help="Path to seen.jsonl")
    sub = parser.add_subparsers(dest="cmd", required=False)

    p_list = sub.add_parser("list", help="Show counts (default if no command)")
    p_list.add_argument("--show", type=int, default=0, help="Show first N id_keys")

    p_unseen = sub.add_parser("mark-unseen", help="Remove entries for an id_key")
    p_unseen.add_argument("id_key")

    p_summary = sub.add_parser("mark-summary", help="Mark a single paper as seen from a summarize_paper extract JSON")
    p_summary.add_argument("extracted_json", help="Path to cache/extracted/<slug>.json")
    p_summary.add_argument("reported_in", help="Path to the written summary markdown")

    # Legacy --list flag
    parser.add_argument("--list", action="store_true", help=argparse.SUPPRESS)

    args = parser.parse_args(argv)

    if args.cmd == "mark-unseen":
        return _cmd_mark_unseen(args)
    if args.cmd == "mark-summary":
        return _cmd_mark_summary(args)
    # default: list
    if not hasattr(args, "show"):
        args.show = 0
    return _cmd_list(args)


if __name__ == "__main__":
    sys.exit(main())
