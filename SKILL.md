---
name: paper-research
description: Research papers across four modes — daily digest of recent publications, topical literature review with citation-graph expansion, summary of a single paper URL, and preference management. Tracks evolving user research interests in skill-local YAML state. Use when the user asks for paper recaps, "what's new in X", a deep dive on a topic, to summarize a specific paper/arXiv link, or to manage research topic preferences.
argument-hint: [digest | review <topic> | summary <url> | prefs <add|remove|weight|adjust|signal|suppress|sweep|show|render>]
---

# paper-research

A research-and-writing skill with three modes (one deferred). The skill's scripts handle deterministic I/O (fetch, dedup, score, PDF download, text extraction, preference mutation). **You** read the structured outputs and write the prose. Scripts never author summaries; you never write API loops.

All paths below assume the skill is installed at `~/.claude/skills/paper-research/`.

---

## Mode dispatch

Parse `$ARGUMENTS[0]`:

| First arg | Mode |
|---|---|
| `digest` | Mode 1 — daily digest |
| `review <topic>` | Mode 2 — literature review |
| `summary <url-or-id>` | Mode 3 — single paper summary |
| `prefs <add\|remove\|weight\|adjust\|signal\|suppress\|sweep\|show\|render> ...` | Mode 4 — preferences management |
| _no args_ | Infer from natural language: URL detected → summary; "today's papers" / "what's new" → digest; "deep dive on X" / "literature review on X" → review. |

---

## Preferences contract (always load first)

Before any fetch or summary work:

1. Read `state/preferences.yaml`. If `topics: []` is empty, **stop and tell the user** to run `prefs add` first. Do not silently proceed.
2. Pass the full topic list (with weights and aliases) to `fetch_candidates.py` — the script already loads from disk.
3. After the interaction completes, decide whether the user gave an explicit preference signal worth recording (see "Updating preferences from conversation" below).

---

## Mode 1 — daily digest

**Goal:** produce a curated daily report of at most `digest_size` (default 5) recent papers matching the user's topics.

### Workflow

1. **Fetch candidates** (deterministic):
   ```
   python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py \
     --mode digest \
     --max-items 5 \
     --days 2 \
     --download-pdfs
   ```
   This writes `~/.claude/skills/paper-research/cache/candidates/YYYY-MM-DD.json` and downloads top-N PDFs into `cache/pdfs/`.

2. **Read the manifest JSON.** Verify `counters.candidates > 0`. If `source_failures` is non-empty, surface those in the digest's "Source record" section — do not hide them. Candidates may have `trend_signals[]` populated from HuggingFace daily papers (upvotes, github repo, ai_summary) — use these to inform the priority ranking but do not let them override topical relevance.

3. **For each candidate**, read `abstract` from the manifest. For the top 2-3 by score, also extract PDF sections:
   ```
   python3 ~/.claude/skills/paper-research/scripts/extract_pdf.py <local_pdf_path> --json /tmp/<id>.json
   ```
   Read the JSON; look at `abstract`, the first sections (intro, method), and `figures_captions` for evidence claims. If extraction warnings include "no sections detected", fall back to `--first-n 3` for raw text.

4. **Write the digest** by filling `templates/daily_digest.md`. For each paper card, use `templates/per_paper_card.md` shape. Every six-question row must be answered with concrete content from the paper — **never** paste abstract sentences as final prose, and never leave a row blank. If you cannot answer a row from the abstract or PDF, write what is missing (e.g., "Evidence quality: paper does not report a comparison baseline — gap").

5. **Output path:** `~/research/daily/YYYY-MM-DD-digest.md`. Create `~/research/daily/` if missing.

6. **Mark seen** (post-step):
   ```
   python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py \
     --mark-seen ~/.claude/skills/paper-research/cache/candidates/YYYY-MM-DD.json \
     --reported-in ~/research/daily/YYYY-MM-DD-digest.md
   ```
   **Only after** the digest file is written. If you bail mid-way, do not mark seen — those papers should re-surface tomorrow.

7. **Report back** to the user: digest path, paper count, any source failures, and one-line "today's strongest pick" sentence.

### After the user reacts

If they say things like:
- "I really liked the speculative-decoding one" → `prefs signal liked --paper arxiv:<id> --topics "speculative decoding"`
- "Skip the diffusion stuff next time" → `prefs suppress add "diffusion"` and `prefs signal dismissed --topics "diffusion"`
- "Bump RAG up" → `prefs adjust "RAG" 2`

---

## Mode 3 — on-the-fly paper summary

**Goal:** given a URL or arXiv ID, produce a structured summary suitable for the user and for handing off to another agent.

### Workflow

1. **Resolve and extract:**
   ```
   python3 ~/.claude/skills/paper-research/scripts/summarize_paper.py <url-or-id>
   ```
   Writes `~/.claude/skills/paper-research/cache/extracted/<slug>.json` and downloads the PDF to `cache/pdfs/<slug>.pdf`.

2. **Read the JSON.** Use `resolved.title/authors/published/categories/url/pdf_url`, `abstract`, and `extracted.sections[]`. If `extracted.warnings` flags missing sections, also read `fallback_first_pages_text`. If `s2_enrichment` is populated, include `tldr`, `citation_count`, `influential_citation_count`, and `venue` in the summary's metadata block. If `s2_recommendations` is non-empty, list 3-5 related papers under "Related work pointers" in the summary.

3. **For deeper read** (recommended for any paper > ~5 pages): open the local PDF directly via the Read tool to skim figures and conclusion if section extraction was weak.

4. **Fill `templates/paper_summary.md`.** Every "Structured read" row must be answered. The "Notes for downstream agents" block is mandatory — two sentences max, written so another Claude agent picking up a related task can use it cold.

5. **Output path:** `~/research/papers/<slug>.md`. Slug = arXiv ID when available, else URL-derived.

6. **Append to seen.jsonl:**
   ```
   python3 -c "
   import json, sys
   from pathlib import Path
   sys.path.insert(0, '/home/quan2902/.claude/skills/paper-research/scripts')
   from seen_store import append_seen, SEEN_PATH := Path.home()/'.claude/skills/paper-research/state/seen.jsonl'
   # ...
   "
   ```
   Or simpler: call `fetch_candidates.py --mark-seen` with a single-entry manifest you write to `/tmp/`. The cleanest path is to write a tiny manifest dict (with just this one candidate) and reuse `--mark-seen`.

   In MVP, the easiest is to just shell:
   ```
   python3 -c "
   import sys, json
   sys.path.insert(0, '/home/quan2902/.claude/skills/paper-research/scripts')
   from seen_store import append_seen, DEFAULT_PATH
   data = json.load(open('<extracted-json-path>'))
   r = data['resolved']
   append_seen(DEFAULT_PATH, [{
       'id_key': r['id_key'], 'title_key': r['title'].lower(),
       'source': r['source'], 'title': r['title'],
       'url': r['url'], 'published': r['published']
   }], '<output-md-path>', 'summary')
   "
   ```

7. **If the paper matches an existing preference topic** (check title/abstract against topic names and aliases), record a `signal: read`:
   ```
   python3 ~/.claude/skills/paper-research/scripts/update_preferences.py signal read \
     --paper <id_key> --topics "topic1,topic2"
   ```

---

## Mode 4 — preferences management

Direct passthrough to `update_preferences.py`. Use exactly the user's intent:

```
# Add topic
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py add "LLM agents" --weight 9 --aliases "agentic AI,multi-agent,tool use" --categories "cs.CL,cs.AI,cs.LG"

# Remove
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py remove "diffusion"

# Set absolute weight
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py weight "RAG" 8

# Adjust by delta
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py adjust "RAG" -1

# Record a signal
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py signal liked --paper arxiv:2405.12345 --topics "LLM agents"

# Suppress list
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py suppress add "diffusion image generation"

# Show current
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py show

# Sweep: get suggestions from signal patterns (and optionally apply weight decay to stale topics)
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py sweep
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py sweep --apply-decay --stale-days 60
```

After any mutation, `preferences.md` is regenerated automatically. **The user's `## Notes` section is preserved verbatim** — never edit `preferences.md` directly by hand from the agent side; route all changes through `update_preferences.py`.

### Sweep output and follow-up actions

`prefs sweep` returns JSON with three buckets:
- `suggest_suppress[]` — topics with ≥ 2 `dismissed` signals in 14 days. Offer to add to suppress list, then `prefs suppress add "<name>"` after confirmation.
- `suggest_decay[]` — topics with no signal in 60 days. Offer `--apply-decay` to drop their weight by 1 (floor 1) so they stop dominating digests.
- `high_engagement[]` — topics with ≥ 5 liked/read signals in 30 days. Confirm the weight is appropriate; offer to bump if it's still low.

Run sweep at the end of a digest week, or whenever the user says "tune my preferences" / "what topics am I actually reading?".

---

## Mode 2 — literature review

**Goal:** produce a comprehensive, opinionated review of a topic — taxonomy of approaches, comparison table, recommended reading order, open problems. Output is suitable for both the user and hand-off to another agent working on related code.

### Workflow

1. **Expand the topic into queries.** Before invoking the script, mentally generate 2-4 distinct arXiv search angles for the topic. Examples for "speculative decoding":
   - `abs:"speculative decoding"`
   - `(abs:draft AND abs:verification) OR abs:"lookahead decoding"`
   - `ti:"speculative" AND cat:cs.CL`
   Pass them via `--queries "q1|q2|q3"`. If you don't have a strong angle yet, omit `--queries` and let the script auto-derive three.

2. **Prepare the manifest** (deterministic):
   ```
   python3 ~/.claude/skills/paper-research/scripts/prepare_review.py "speculative decoding" \
     --queries 'abs:"speculative decoding"|(abs:draft AND abs:verification)|ti:speculative' \
     --max-papers 15 \
     --days 730 \
     --enrich-top 10 \
     --recs-from 3 \
     --download-pdfs
   ```
   This writes `~/.claude/skills/paper-research/cache/reviews/<slug>-YYYY-MM-DD.json` with:
   - The list of arXiv queries used
   - Top-N papers with `s2_enrichment` (tldr, citation count) where available
   - Papers added `via_recs_from:<id>` — these are citation-graph expansions

   Note: S2 enrichment / recommendations may degrade silently to empty under rate-limit. Check `counters.enriched_s2` and `counters.added_via_recs` in the manifest.

3. **Read the manifest.** Verify `counters.candidates > 0`. For each kept paper, decide whether to read the full PDF or rely on abstract + tldr.

4. **Fan out reading work in parallel** (preferred for max-papers ≥ 8):
   - Group the kept papers into batches of 3-4.
   - For each batch, spawn parallel `Explore` subagents — one per paper. Pass each agent the local PDF path and the topic phrase; ask for: thesis, method delta vs prior work, evidence quality, one reusable pattern, one skeptical concern. Sub-200-word reply per paper.
   - If `Explore` is unavailable or the user prefers a sequential read, instead extract each PDF directly via `extract_pdf.py` and read the sectioned JSON.

5. **Synthesize** by filling `templates/literature_review.md`:
   - Group papers into 2-5 sub-approaches in the taxonomy section (do not just list them flat).
   - Comparison table: include year, approach class, evaluation (benchmark + comparator), code link if known, citation count from `s2_enrichment`, one-line delta vs prior.
   - Disagreements / open problems: name explicit conflicts and unsolved questions — not platitudes.
   - Recommended reading order: 3 papers, each with a one-sentence reason (foundational / SOTA / best critique).
   - Per-paper notes: one `per_paper_card.md`-shaped block per paper.
   - Every six-question row in every card must be answered concretely. No blank fields.

6. **Output path:** `~/research/reviews/<slug>-YYYY-MM-DD.md`. Create `~/research/reviews/` if missing.

7. **Emit topic brief** (mandatory for review mode): fill `templates/topic_brief.md` with a condensed 3-sentence TL;DR, top 3 papers with one-line "why it matters", dominant approaches in one sentence each, and 3 hand-off cues for downstream agents. Write to `~/.claude/skills/paper-research/state/topic_briefs/<slug>.md`. This file is the surface that other Claude agents will grep when picking up tasks in this area — keep it tight and actionable.

8. **Mark seen** for each paper that was included in the review:
   ```
   python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py \
     --mark-seen ~/.claude/skills/paper-research/cache/reviews/<slug>-YYYY-MM-DD.json \
     --reported-in ~/research/reviews/<slug>-YYYY-MM-DD.md
   ```

9. **Report back** to the user: review path, topic brief path, paper count, approaches identified, any source failures or S2 rate-limit gaps.

### Choosing scope

| Situation | `--days` | `--max-papers` | `--enrich-top` | `--recs-from` |
|---|---|---|---|---|
| Fast-moving recent topic | 180 | 12 | 8 | 2 |
| Established area | 730 | 15 | 12 | 4 |
| Just exploring | 365 | 10 | 6 | 2 |
| Deep historical | 1825 | 20 | 15 | 5 |

---

## Hard rules

These are non-negotiable. Borrowed from the friend's pattern, validated by experience.

1. **Don't paste abstract sentences as final prose.** Write each summary row from understanding. The abstract is input, not output.
2. **Every paper card must answer all six structured rows** (why now / mechanism / evidence / delta / reusable / skeptical). If you cannot, write the gap explicitly — never leave blank.
3. **Never invent claims unsupported by the abstract or PDF.** If the paper doesn't report a baseline, say so; do not infer one.
4. **Mark seen only after the report is written.** If the workflow bails, the candidate should re-surface next time.
5. **Concrete evidence over vibes.** Quote specific benchmark names, dataset sizes, and comparator methods rather than "improves performance".
6. **Don't clobber `preferences.md` directly.** Always go through `update_preferences.py`. The `## Notes` section is the user's space.
7. **Surface source failures.** If arXiv 429s or a PDF fails to download, name it in the report's "Source record" section. Silent gaps erode trust.

---

## Output locations

Read `state/config.yaml` `output_dir` (default `~/research/`). Create subdirs as needed:

- `~/research/daily/YYYY-MM-DD-digest.md`
- `~/research/papers/<slug>.md`

PDFs and extracted JSON live in `~/.claude/skills/paper-research/cache/` (regenerable).

---

## Scheduling daily digest (user-driven, optional)

The skill does not self-schedule. If the user wants automated daily runs, document the options:

**A. `/schedule` skill (recommended — durable remote agent, survives laptop sleep):**
```
/schedule create "7 9 * * *" "/paper-research digest"
```

**B. `CronCreate` (in-session only, auto-expires in 7 days, fires only when REPL is idle):**
```
CronCreate cron="7 9 * * *" prompt="/paper-research digest" durable=true
```

**C. System cron (no Claude session needed; refreshes candidates only, leaves you to write the digest manually later):**
```
7 9 * * * python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py --mode digest --max-items 5 --download-pdfs >> /tmp/paper-research-cron.log 2>&1
```

Pick A unless the user explicitly wants in-session only or fully external.

---

## Updating preferences from conversation

Call `update_preferences.py signal ...` when:
- **User gives an explicit signal:** "I really liked the X paper" / "skip the diffusion stuff next time" → record `liked` or `dismissed` with matching topics.
- **The user reads a paper that matches a topic** (Mode 3 summary): record `signal read` with the matched topic name(s). This is passive inference — see the rules below.

### Passive inference rules (auto-applied by `update_preferences.py signal ...`)

The script handles the side effects when you record a signal:

| Signal kind | Side effect |
|---|---|
| `liked` or `read` | +1 weight on each matched topic — but capped at +3 bumps per topic per 7-day window. After the cap, further bumps are no-ops (logged but not applied). |
| `dismissed` | -1 weight on each matched topic (floor 1). |

Your job is just to call `signal` with the right `kind` and `--topics` — the script enforces the caps so you can call it freely without overshooting weights.

### When NOT to infer

- The user opened a paper but didn't comment → no signal. "Read" is recorded only when summary mode runs.
- The paper has no topic-name overlap → no `--topics`, signal is recorded without side effects (useful audit trail for `sweep`).
- The user explicitly says "don't change my preferences" → only record signals if they later confirm.
