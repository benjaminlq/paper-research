#!/usr/bin/env python3
"""Mutate state/preferences.yaml and re-render state/preferences.md.

Commands:
  add <name> [--weight N] [--aliases "a,b,c"] [--categories "cs.CL,cs.AI"]
  remove <name>
  weight <name> <value>
  adjust <name> <delta>          # delta is signed int, e.g. +1, -1
  signal <kind> --paper <id> [--topics "a,b"]
  suppress add <name>
  suppress remove <name>
  show
  render                         # regenerate preferences.md from yaml only
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

SKILL_DIR = Path.home() / ".claude/skills/paper-research"
PREFS_YAML = SKILL_DIR / "state/preferences.yaml"
PREFS_MD = SKILL_DIR / "state/preferences.md"
MAX_SIGNALS = 200
NOTES_HEADING = "## Notes"


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {
            "schema_version": 1,
            "topics": [],
            "suppress": [],
            "signals": [],
            "sources_enabled": ["arxiv"],
            "output_dir": "~/research",
            "digest_size": 5,
        }
    with path.open() as fh:
        data = yaml.safe_load(fh) or {}
    data.setdefault("schema_version", 1)
    data.setdefault("topics", [])
    data.setdefault("suppress", [])
    data.setdefault("signals", [])
    data.setdefault("sources_enabled", ["arxiv"])
    data.setdefault("output_dir", "~/research")
    data.setdefault("digest_size", 5)
    return data


def _save_yaml(path: Path, data: dict) -> None:
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True)


def _find_topic(data: dict, name: str) -> dict | None:
    name_lower = name.strip().lower()
    for t in data["topics"]:
        if t.get("name", "").strip().lower() == name_lower:
            return t
    return None


def add_topic(
    data: dict,
    name: str,
    weight: int = 5,
    aliases: list[str] | None = None,
    categories: list[str] | None = None,
) -> str:
    existing = _find_topic(data, name)
    if existing:
        existing["weight"] = weight
        if aliases:
            existing["aliases"] = aliases
        if categories:
            existing["arxiv_categories"] = categories
        return f"updated topic '{name}' (weight={weight})"
    topic = {
        "name": name,
        "weight": weight,
        "aliases": aliases or [],
        "arxiv_categories": categories or [],
        "last_signal_at": None,
    }
    data["topics"].append(topic)
    return f"added topic '{name}' (weight={weight})"


def remove_topic(data: dict, name: str) -> str:
    before = len(data["topics"])
    data["topics"] = [t for t in data["topics"] if t.get("name", "").strip().lower() != name.strip().lower()]
    return f"removed {before - len(data['topics'])} topic(s) matching '{name}'"


def set_weight(data: dict, name: str, weight: int) -> str:
    t = _find_topic(data, name)
    if not t:
        raise SystemExit(f"no topic named '{name}'")
    t["weight"] = weight
    return f"set '{name}' weight={weight}"


def adjust_weight(data: dict, name: str, delta: int) -> str:
    t = _find_topic(data, name)
    if not t:
        raise SystemExit(f"no topic named '{name}'")
    t["weight"] = max(1, int(t.get("weight", 5)) + delta)
    return f"adjusted '{name}' weight by {delta:+d} → {t['weight']}"


def _parse_iso(s: str) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _count_recent_signals(data: dict, kind: str, topic_name: str, within_days: int) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=within_days)
    n = 0
    for s in data.get("signals", []):
        if s.get("kind") != kind:
            continue
        if topic_name not in (s.get("topics") or []):
            continue
        dt = _parse_iso(s.get("at", ""))
        if dt and dt >= cutoff:
            n += 1
    return n


def record_signal(
    data: dict,
    kind: str,
    paper: str | None,
    topics: list[str] | None,
    passive_inference: bool = True,
) -> str:
    sig = {
        "at": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        "paper": paper,
        "topics": topics or [],
    }
    data["signals"].append(sig)
    # truncate
    if len(data["signals"]) > MAX_SIGNALS:
        data["signals"] = data["signals"][-MAX_SIGNALS:]
    # bump last_signal_at on referenced topics
    for tname in topics or []:
        t = _find_topic(data, tname)
        if t:
            t["last_signal_at"] = sig["at"]

    auto_notes: list[str] = []
    if passive_inference:
        # Auto-bump weight on 'liked' or 'read' signals — capped per week
        if kind in ("liked", "read"):
            for tname in topics or []:
                t = _find_topic(data, tname)
                if not t:
                    continue
                # Count this-kind signals on this topic in the last 7 days (including the one we just appended)
                bumps_this_week = _count_recent_signals(data, kind, tname, within_days=7)
                if bumps_this_week <= 3:
                    t["weight"] = min(int(t.get("weight", 5)) + 1, 15)
                    auto_notes.append(f"+1 weight on '{tname}' → {t['weight']} ({bumps_this_week}/3 this week)")
                else:
                    auto_notes.append(f"weight cap reached for '{tname}' this week — no bump")
        # On 'dismissed', drop weight by 1 (floor 1)
        if kind == "dismissed":
            for tname in topics or []:
                t = _find_topic(data, tname)
                if t:
                    t["weight"] = max(int(t.get("weight", 5)) - 1, 1)
                    auto_notes.append(f"-1 weight on '{tname}' → {t['weight']}")

    msg = f"recorded signal kind={kind} paper={paper} topics={topics or []}"
    if auto_notes:
        msg += " | " + "; ".join(auto_notes)
    return msg


def sweep(data: dict, dismiss_threshold: int = 2, stale_days: int = 60, lookback_days: int = 14) -> dict:
    """Analyze recent signals; produce suggestions for the agent or user to act on."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=lookback_days)
    suggestions: dict[str, list] = {
        "suggest_suppress": [],
        "suggest_decay": [],
        "high_engagement": [],
    }

    # tally dismissals per topic in the lookback window
    dismissals: dict[str, int] = {}
    for s in data.get("signals", []):
        if s.get("kind") != "dismissed":
            continue
        dt = _parse_iso(s.get("at", ""))
        if not dt or dt < cutoff:
            continue
        for tname in s.get("topics") or []:
            dismissals[tname] = dismissals.get(tname, 0) + 1

    for tname, count in dismissals.items():
        if count >= dismiss_threshold:
            suggestions["suggest_suppress"].append({"topic": tname, "dismissals_14d": count})

    # stale topics — no signal in `stale_days`
    for t in data.get("topics", []):
        last = _parse_iso(t.get("last_signal_at") or "")
        if last is None or (now - last).days > stale_days:
            suggestions["suggest_decay"].append({
                "topic": t["name"],
                "weight": t.get("weight"),
                "last_signal_at": t.get("last_signal_at"),
            })

    # high engagement: topics with >= 5 liked/read signals in last 30 days
    engagement: dict[str, int] = {}
    cutoff30 = now - timedelta(days=30)
    for s in data.get("signals", []):
        if s.get("kind") not in ("liked", "read"):
            continue
        dt = _parse_iso(s.get("at", ""))
        if not dt or dt < cutoff30:
            continue
        for tname in s.get("topics") or []:
            engagement[tname] = engagement.get(tname, 0) + 1
    for tname, n in engagement.items():
        if n >= 5:
            t = _find_topic(data, tname)
            suggestions["high_engagement"].append({
                "topic": tname,
                "engagement_30d": n,
                "current_weight": t.get("weight") if t else None,
            })

    return suggestions


def apply_decay(data: dict, decay_amount: int = 1, floor: int = 1, stale_days: int = 60) -> list[str]:
    """Decrease weight by `decay_amount` (floor `floor`) for topics with no signal in stale_days."""
    now = datetime.now(timezone.utc)
    notes: list[str] = []
    for t in data.get("topics", []):
        last = _parse_iso(t.get("last_signal_at") or "")
        if last is None or (now - last).days > stale_days:
            old = int(t.get("weight", 5))
            new = max(old - decay_amount, floor)
            if new != old:
                t["weight"] = new
                notes.append(f"decay: '{t['name']}' {old} → {new}")
    return notes


def suppress_add(data: dict, name: str) -> str:
    if name not in data["suppress"]:
        data["suppress"].append(name)
        return f"added '{name}' to suppress list"
    return f"'{name}' already in suppress list"


def suppress_remove(data: dict, name: str) -> str:
    before = len(data["suppress"])
    data["suppress"] = [s for s in data["suppress"] if s != name]
    return f"removed {before - len(data['suppress'])} entry from suppress list"


def render_markdown(data: dict, md_path: Path = PREFS_MD) -> str:
    """Regenerate the Current-focus section. Preserve everything from '## Notes' onwards verbatim."""
    notes_block = ""
    if md_path.exists():
        existing = md_path.read_text()
        idx = existing.find(NOTES_HEADING)
        if idx >= 0:
            notes_block = existing[idx:]
    if not notes_block:
        notes_block = (
            f"{NOTES_HEADING}\n\n"
            "_Free-form notes go here. This section is preserved across regenerations._\n"
        )

    lines: list[str] = []
    lines.append("# Paper-research preferences")
    lines.append("")
    lines.append("## Current focus")
    lines.append("")
    if data.get("updated_at"):
        lines.append(f"_Last updated: {data['updated_at']}_")
        lines.append("")
    topics = data.get("topics", [])
    if not topics:
        lines.append("_No topics yet. Add one with:_")
        lines.append("")
        lines.append("```")
        lines.append('python3 ~/.claude/skills/paper-research/scripts/update_preferences.py add "LLM agents" --weight 9')
        lines.append("```")
    else:
        lines.append("| Topic | Weight | Aliases | arXiv categories | Last signal |")
        lines.append("|---|---|---|---|---|")
        for t in sorted(topics, key=lambda x: -int(x.get("weight", 0))):
            aliases = ", ".join(t.get("aliases") or []) or "—"
            cats = ", ".join(t.get("arxiv_categories") or []) or "—"
            last = t.get("last_signal_at") or "—"
            lines.append(
                f"| {t.get('name')} | {t.get('weight')} | {aliases} | {cats} | {last} |"
            )
    lines.append("")
    suppress = data.get("suppress", [])
    if suppress:
        lines.append("**Suppressed topics:** " + ", ".join(suppress))
        lines.append("")
    sources = data.get("sources_enabled", [])
    lines.append(f"**Sources enabled:** {', '.join(sources) if sources else '(none)'}")
    lines.append(f"**Output dir:** `{data.get('output_dir', '~/research')}`")
    lines.append(f"**Digest size:** {data.get('digest_size', 5)}")
    lines.append("")
    signals = data.get("signals", [])
    if signals:
        recent = signals[-5:]
        lines.append("**Recent signals (latest 5):**")
        lines.append("")
        for s in recent:
            lines.append(
                f"- `{s.get('at','?')}` · {s.get('kind','?')} · "
                f"{s.get('paper','—')} · topics={s.get('topics') or []}"
            )
        lines.append("")
    lines.append("<!-- AUTO-GENERATED: regenerated from preferences.yaml by update_preferences.py. -->")
    lines.append("<!-- Notes section below is preserved verbatim across regenerations. -->")
    lines.append("")
    out = "\n".join(lines) + notes_block
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(out)
    return f"rendered {md_path}"


def show(data: dict) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _split_csv(v: str | None) -> list[str]:
    if not v:
        return []
    return [s.strip() for s in v.split(",") if s.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefs", default=str(PREFS_YAML), help="Path to preferences.yaml")
    parser.add_argument("--md", default=str(PREFS_MD), help="Path to preferences.md")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="Add or update a topic")
    p_add.add_argument("name")
    p_add.add_argument("--weight", type=int, default=5)
    p_add.add_argument("--aliases", default="", help="Comma-separated")
    p_add.add_argument("--categories", default="", help="Comma-separated arXiv categories")

    p_rm = sub.add_parser("remove", help="Remove a topic")
    p_rm.add_argument("name")

    p_w = sub.add_parser("weight", help="Set absolute weight")
    p_w.add_argument("name")
    p_w.add_argument("value", type=int)

    p_adj = sub.add_parser("adjust", help="Add to weight (signed)")
    p_adj.add_argument("name")
    p_adj.add_argument("delta", type=int)

    p_sig = sub.add_parser("signal", help="Record a signal")
    p_sig.add_argument("kind", help="liked | dismissed | read | engaged")
    p_sig.add_argument("--paper", default=None)
    p_sig.add_argument("--topics", default="", help="Comma-separated topic names")

    p_sup = sub.add_parser("suppress", help="Manage suppress list")
    p_sup.add_argument("action", choices=["add", "remove"])
    p_sup.add_argument("name")

    sub.add_parser("show", help="Print current preferences.yaml")
    sub.add_parser("render", help="Regenerate preferences.md only")

    p_sweep = sub.add_parser("sweep", help="Suggest suppress/decay/engagement changes from recent signals")
    p_sweep.add_argument("--apply-decay", action="store_true", help="Apply weight decay to stale topics in place")
    p_sweep.add_argument("--stale-days", type=int, default=60)
    p_sweep.add_argument("--dismiss-threshold", type=int, default=2)
    p_sweep.add_argument("--lookback-days", type=int, default=14)

    args = parser.parse_args(argv)
    prefs_path = Path(args.prefs).expanduser()
    md_path = Path(args.md).expanduser()
    data = _load_yaml(prefs_path)

    msg = None
    if args.cmd == "add":
        msg = add_topic(
            data,
            args.name,
            weight=args.weight,
            aliases=_split_csv(args.aliases),
            categories=_split_csv(args.categories),
        )
    elif args.cmd == "remove":
        msg = remove_topic(data, args.name)
    elif args.cmd == "weight":
        msg = set_weight(data, args.name, args.value)
    elif args.cmd == "adjust":
        msg = adjust_weight(data, args.name, args.delta)
    elif args.cmd == "signal":
        msg = record_signal(data, args.kind, args.paper, _split_csv(args.topics))
    elif args.cmd == "suppress":
        msg = suppress_add(data, args.name) if args.action == "add" else suppress_remove(data, args.name)
    elif args.cmd == "show":
        print(show(data))
        return 0
    elif args.cmd == "render":
        print(render_markdown(data, md_path))
        return 0
    elif args.cmd == "sweep":
        result = sweep(
            data,
            dismiss_threshold=args.dismiss_threshold,
            stale_days=args.stale_days,
            lookback_days=args.lookback_days,
        )
        import json as _json
        print(_json.dumps(result, indent=2, ensure_ascii=False))
        if args.apply_decay:
            notes = apply_decay(data, decay_amount=1, floor=1, stale_days=args.stale_days)
            if notes:
                for n in notes:
                    print(n)
                _save_yaml(prefs_path, data)
                render_markdown(data, md_path)
            else:
                print("(no decay needed)")
        return 0

    _save_yaml(prefs_path, data)
    render_markdown(data, md_path)
    if msg:
        print(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
