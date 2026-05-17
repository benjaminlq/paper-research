# paper-research skill

A Claude Code skill for personal paper research:

- **Daily digest** — curated summary of recent arXiv papers matching your topics, with HuggingFace daily-papers trending signals as popularity boost.
- **Literature review** — deep dive on a topic with citation-graph expansion via Semantic Scholar recommendations, parallel paper reads, taxonomy/comparison/open-problems synthesis, and a condensed topic brief for downstream agents.
- **On-the-fly summary** — point it at an arXiv URL or ID; get a structured summary with Semantic Scholar enrichment (TL;DR, citation counts, related papers).
- **Preference tracking** — topics, weights, and aliases in skill-local YAML, with passive inference (auto-bump on `read`/`liked`, capped per week) and `sweep` command for suppress/decay suggestions.

Trigger from any Claude Code session:

```
/paper-research digest
/paper-research review "speculative decoding"
/paper-research summary https://arxiv.org/abs/2405.12345
/paper-research prefs add "LLM agents" --weight 9
/paper-research prefs sweep
```

See `SKILL.md` for full mode semantics. This README is one-time setup only.

---

## One-time setup

### 1. Install Python dependencies

```
pip install pymupdf pyyaml
```

PyMuPDF is used to extract sectioned text from paper PDFs. PyYAML reads the skill's state files. Both are widely available on Linux/macOS.

### 2. Confirm the output directory exists

By default, digests and summaries land in `~/research/`:

```
mkdir -p ~/research/daily ~/research/papers
```

Change the output location by editing `state/config.yaml` → `output_dir`.

### 3. Add at least one research topic

The skill refuses to run a digest with zero topics. Add your first:

```
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py add "LLM agents" \
  --weight 9 \
  --aliases "agentic AI,multi-agent,tool use" \
  --categories "cs.CL,cs.AI,cs.LG"
```

Verify:

```
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py show
cat ~/.claude/skills/paper-research/state/preferences.md
```

### 4. (Optional) Schedule the daily digest

The skill does not self-schedule. Three options, in decreasing recommendation:

**A — `/schedule` skill (durable remote agent):**
```
/schedule create "7 9 * * *" "/paper-research digest"
```

**B — `CronCreate` (in-session, expires in 7 days):**
```
CronCreate cron="7 9 * * *" prompt="/paper-research digest" durable=true
```

**C — System cron (no Claude session; refreshes candidates only):**
```
7 9 * * * python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py --mode digest --max-items 5 --download-pdfs >> /tmp/paper-research-cron.log 2>&1
```

---

## File map

```
~/.claude/skills/paper-research/
├── SKILL.md                   workflows and hard rules (Claude reads this)
├── README.md                  this file (one-time setup)
├── scripts/
│   ├── fetch_candidates.py        arXiv fetch + HF trend attach + dedup + score + manifest
│   ├── prepare_review.py          multi-query fetch + S2 enrich + recommendations expansion
│   ├── summarize_paper.py         URL/ID → PDF → extracted JSON + S2 enrichment + recs
│   ├── extract_pdf.py             PyMuPDF section-aware extractor
│   ├── sources_huggingface.py     HuggingFace daily papers fetcher + trend scoring
│   ├── sources_semantic_scholar.py  S2 enrich + recommendations (graceful 429 handling)
│   ├── update_preferences.py      mutate preferences.yaml + passive inference + sweep
│   └── seen_store.py              dedup helpers (importable + CLI)
├── templates/
│   ├── daily_digest.md            daily report shape
│   ├── literature_review.md       topical deep-dive shape
│   ├── paper_summary.md           single-paper shape
│   ├── per_paper_card.md          reusable six-question card
│   └── topic_brief.md             condensed brief for downstream agents
├── state/
│   ├── config.yaml                output_dir, sources_enabled, digest_size, score caps
│   ├── preferences.yaml           topics, weights, aliases, suppress list, signals log
│   ├── preferences.md             human view (auto-regenerated; "Notes" preserved)
│   ├── sources.yaml               arXiv query bundles + HF/S2 endpoints
│   ├── seen.jsonl                 append-only dedup log
│   └── topic_briefs/              condensed briefs per topic for grep-reach by agents
└── cache/                         regenerable: candidates JSON, reviews JSON, PDFs, extracted JSON
```

---

## Manual end-to-end smoke test

```
# 1. Verify deps and prefs
python3 -c "import yaml, fitz; print('deps ok')"
python3 ~/.claude/skills/paper-research/scripts/update_preferences.py show

# 2. Summarize a real paper
python3 ~/.claude/skills/paper-research/scripts/summarize_paper.py \
  https://arxiv.org/abs/1706.03762
ls ~/.claude/skills/paper-research/cache/extracted/

# 3. Fetch digest candidates
python3 ~/.claude/skills/paper-research/scripts/fetch_candidates.py \
  --mode digest --max-items 3 --days 7 --download-pdfs
ls ~/.claude/skills/paper-research/cache/candidates/

# 4. Inspect dedup state
python3 ~/.claude/skills/paper-research/scripts/seen_store.py list
```

If all four succeed, the skill plumbing works. Trigger `/paper-research digest` in Claude Code to get a written digest.

---

## What's not yet implemented

- **OpenAlex** and **Papers With Code** as additional sources (arXiv + HF + Semantic Scholar already cover most ground).
- **Built-in `/schedule` invocation** for daily digest — currently documented as a manual command (see "Optional: schedule the daily digest" above).
- **Scheduled `prefs sweep`** — run manually for now; could be added as a weekly autonomous routine.

## Optional: Semantic Scholar API key

S2 enrichment / recommendations work without a key, but the shared-IP rate limit (~100 requests / 5 minutes) makes large reviews flaky. To lift the limit, set:

```
export SEMANTIC_SCHOLAR_API_KEY=<your-key>   # request at https://www.semanticscholar.org/product/api
```

Or use `S2_API_KEY` — both names are honored.

---

## Troubleshooting

- **`fetch_candidates.py` exits with "preferences.yaml has no topics"** → run `prefs add` first.
- **arXiv requests fail with 429** → the script honors `arxiv_request_delay_seconds` (default 3s). Raise it in `state/config.yaml` if it persists.
- **PDF download succeeds but extraction warns "no sections detected"** → the paper likely uses non-standard headings. Use `extract_pdf.py <pdf> --first-n 3` to get raw page text instead.
- **`preferences.md` Notes section disappeared** → restore from git history. The regen function preserves everything from `## Notes` onward, but only if that heading is present.
