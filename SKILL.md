---
name: paper-research
description: Research papers across four modes — daily digest of recent publications, topical literature review with citation-graph expansion, summary of a single paper URL, and preference management. Tracks evolving user research interests in skill-local YAML state. Use when the user asks for paper recaps, "what's new in X", a deep dive on a topic, to summarize a specific paper/arXiv link, or to manage research topic preferences.
argument-hint: [digest | review <topic> | summary <url> | prefs <add|remove|weight|adjust|signal|suppress|sweep|show|render>]
---

# paper-research

Four-mode skill. Scripts do deterministic I/O (fetch, dedup, score, PDF download, extract). You read the structured outputs and write the prose using the templates in `templates/`.

Skill root: `~/.claude/skills/paper-research/`.

## Mode dispatch

Read `$ARGUMENTS[0]`:

| First arg | Mode | Section |
|---|---|---|
| `digest` | Daily digest | §1 |
| `review <topic>` | Literature review | §2 |
| `summary <url-or-id>` | Single paper summary | §3 |
| `prefs <action> ...` | Preferences management | §4 |

If no args: infer from natural language — URL → summary, "today's papers" / "what's new" → digest, "deep dive on X" / "literature review on X" → review.

## Hard rules (all modes)

1. Write prose from understanding; never paste abstract sentences as final summary text.
2. Every six-question paper card row must be answered concretely. Where the source doesn't support an answer, name the gap explicitly — never blank.
3. Quote specific benchmarks, datasets, and comparators. No "improves performance" platitudes.
4. Mark papers as seen ONLY after the report file is written. If a workflow bails, the papers should re-surface next run.
5. Surface source failures (arXiv 429, PDF download fail, S2 rate-limit) in the report's "Source record" section.
6. Route preferences changes through `update_preferences.py`. Never edit `state/preferences.md` directly — the `## Notes` section is the user's space.

## Preferences contract (load first, every mode)

Before any fetch or read:
1. Read `state/preferences.yaml`. If `topics: []` empty → stop and tell the user to run `prefs add` first.
2. Scripts auto-load preferences; you don't pass them on the CLI.
3. After the interaction, decide whether to record a signal (see §4 "Recording signals").

---

## §1 Daily digest

Curated report of at most `digest_size` (default 5) recent papers.

1. Fetch:
   ```
   python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py --mode digest --max-items 5 --days 2 --download-pdfs
   ```
   Writes `cache/candidates/YYYY-MM-DD.json` + downloads top-N PDFs.

2. Read the manifest. Verify `counters.candidates > 0`. Note any `source_failures` for the report.

3. For each candidate, read `abstract`. For top 2-3 by score, also extract PDF sections:
   ```
   python3 ~/.claude/skills/paper-research/scripts/extract_pdf.py <local_pdf_path> --json /tmp/<id>.json
   ```
   Use `--first-n 3` as fallback when extraction warnings flag missing sections.

4. Fill `templates/daily_digest.md` (paper cards use `templates/per_paper_card.md` shape). Write to `~/research/daily/YYYY-MM-DD-digest.md`.

5. Mark seen:
   ```
   python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py --mark-seen cache/candidates/YYYY-MM-DD.json --reported-in ~/research/daily/YYYY-MM-DD-digest.md
   ```

6. Report back: digest path, paper count, one-line strongest pick, source failures if any.

`trend_signals[]` in candidate entries are HuggingFace daily-papers metadata (upvotes, github repo). Use them to inform priority — never to override topical relevance.

## §2 Literature review

Comprehensive topical deep dive — taxonomy, comparison, recommended reading order, plus a topic brief for downstream agents.

1. Generate 2-4 distinct arXiv search queries for the topic before invoking the script. E.g., for "speculative decoding":
   - `abs:"speculative decoding"`
   - `(abs:draft AND abs:verification) OR abs:"lookahead decoding"`
   - `ti:speculative AND cat:cs.CL`

2. Prepare manifest:
   ```
   python3 ~/.claude/skills/paper-research/scripts/prepare_review.py "<topic>" \
     --queries '<q1>|<q2>|<q3>' --max-papers 15 --days 730 \
     --enrich-top 10 --recs-from 3 --download-pdfs
   ```
   Omit `--queries` to use the script's auto-derivation. Writes `cache/reviews/<slug>-YYYY-MM-DD.json`. Check `counters.enriched_s2` and `counters.added_via_recs` — Semantic Scholar may degrade silently under rate-limit.

3. Read the manifest. For each kept paper, decide read depth (abstract+tldr or full PDF).

4. Fan out reading work in parallel (for `--max-papers >= 8`):
   - Batch papers into groups of 3-4.
   - Spawn one `Explore` agent per paper in each batch. Pass the local PDF path and topic phrase; ask for: thesis, method delta vs prior work, evidence quality, one reusable pattern, one skeptical concern. <200 words per reply.
   - Fallback: extract each PDF via `extract_pdf.py` and read sequentially.

5. Fill `templates/literature_review.md`:
   - Taxonomy: group papers into 2-5 sub-approaches, not a flat list.
   - Comparison table: year, approach class, evaluation, code, citation count, delta vs prior.
   - Disagreements / open problems: name explicit conflicts and unsolved questions.
   - Recommended reading order: 3 papers with one-sentence reason each (foundational / SOTA / best critique).
   - Per-paper notes: one `per_paper_card.md` block per paper.

   Write to `~/research/reviews/<slug>-YYYY-MM-DD.md`.

6. Emit topic brief (mandatory): fill `templates/topic_brief.md` (3-sentence TL;DR, top 3 papers, dominant approaches, 3 hand-off cues). Write to `state/topic_briefs/<slug>.md`. This is the surface other agents grep — keep it tight and actionable.

7. Mark all included papers as seen:
   ```
   python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py --mark-seen cache/reviews/<slug>-YYYY-MM-DD.json --reported-in ~/research/reviews/<slug>-YYYY-MM-DD.md
   ```

8. Report back: review path, brief path, paper count, approaches identified, source failures.

### Scope presets

| Situation | `--days` | `--max-papers` | `--enrich-top` | `--recs-from` |
|---|---|---|---|---|
| Fast-moving recent | 180 | 12 | 8 | 2 |
| Established area | 730 | 15 | 12 | 4 |
| Just exploring | 365 | 10 | 6 | 2 |
| Deep historical | 1825 | 20 | 15 | 5 |

## §3 Single paper summary

Given a URL or arXiv ID, produce a structured summary for the user and for hand-off to another agent.

1. Resolve and extract:
   ```
   python3 ~/.claude/skills/paper-research/scripts/summarize_paper.py <url-or-id>
   ```
   Writes `cache/extracted/<slug>.json`, downloads PDF to `cache/pdfs/`.

2. Read the JSON. Use `resolved`, `abstract`, `extracted.sections[]`. If `extracted.warnings` flags missing sections → read `fallback_first_pages_text`. If `s2_enrichment` is populated → include `tldr`, `citation_count`, `influential_citation_count`, `venue` in the metadata block. If `s2_recommendations` is non-empty → list 3-5 related papers under "Related work pointers".

3. For papers > 5 pages with weak section extraction: open the local PDF via the Read tool to skim figures and conclusion.

4. Fill `templates/paper_summary.md`. Every "Structured read" row must be answered. The "Notes for downstream agents" block is mandatory — two sentences max, written so another agent picking up a related task can use it cold.

5. Write to `~/research/papers/<slug>.md`. Slug = arXiv ID when available.

6. Mark seen:
   ```
   python3 ~/.claude/skills/paper-research/scripts/seen_store.py mark-summary cache/extracted/<slug>.json ~/research/papers/<slug>.md
   ```

7. If the paper matches an existing preference topic (check title+abstract against topic names + aliases), record `signal read`:
   ```
   python3 ~/.claude/skills/paper-research/scripts/update_preferences.py signal read --paper <id_key> --topics "topic1,topic2"
   ```

## §4 Preferences management

Direct passthrough to `update_preferences.py`:

```
prefs add "LLM agents" --weight 9 --aliases "agentic AI,tool use" --categories "cs.CL,cs.AI,cs.LG"
prefs remove "diffusion"
prefs weight "RAG" 8
prefs adjust "RAG" -1
prefs signal liked --paper arxiv:2405.12345 --topics "LLM agents"
prefs suppress add "diffusion image generation"
prefs show
prefs sweep
prefs sweep --apply-decay --stale-days 60
```

Each maps to: `python3 ~/.claude/skills/paper-research/scripts/update_preferences.py <subcommand> <args...>`.

`preferences.md` is regenerated automatically after every mutation; the `## Notes` section is preserved verbatim.

### Recording signals (when to call from conversation)

| Trigger | Signal |
|---|---|
| "I really liked the X paper" | `signal liked --paper <id> --topics "<matched>"` |
| "skip diffusion next time" | `signal dismissed --topics "diffusion"` then `suppress add "diffusion"` |
| User invokes `summary <url>` on a topic-matching paper | `signal read --paper <id> --topics "<matched>"` |
| "bump RAG up" | `adjust "RAG" 2` |

The script handles side effects: `liked`/`read` auto-bump weight (capped at 3 bumps/week per topic), `dismissed` decrements (floor 1). Call freely — caps prevent overshoot.

### Sweep output

`prefs sweep` returns JSON with three buckets:
- `suggest_suppress[]` — topics with ≥2 `dismissed` signals in 14 days. Offer to add to suppress list.
- `suggest_decay[]` — topics with no signal in 60 days. Offer `--apply-decay` to drop weight by 1 (floor 1).
- `high_engagement[]` — topics with ≥5 liked/read signals in 30 days. Confirm the weight is appropriate.

Run at the end of a digest week, or when the user says "tune my preferences" / "what topics am I actually reading?".

---

## Scheduling daily digest (optional)

The skill does not self-schedule. Three options:

- **`/schedule` skill** — durable remote agent, survives laptop sleep:
  ```
  /schedule create "7 9 * * *" "/paper-research digest"
  ```
- **`CronCreate`** — in-session only, auto-expires in 7 days:
  ```
  CronCreate cron="7 9 * * *" prompt="/paper-research digest" durable=true
  ```
- **System cron** — no Claude session; refreshes candidates only, leaving the digest writing for a later manual invocation:
  ```
  7 9 * * * python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py --mode digest --max-items 5 --download-pdfs >> /tmp/paper-research-cron.log 2>&1
  ```

## Output locations

`state/config.yaml`'s `output_dir` (default `~/research/`):
- `~/research/daily/YYYY-MM-DD-digest.md`
- `~/research/reviews/<slug>-YYYY-MM-DD.md`
- `~/research/papers/<slug>.md`

Topic briefs (cross-agent surface): `~/.claude/skills/paper-research/state/topic_briefs/<slug>.md`.
