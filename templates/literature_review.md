# Literature review: {{TOPIC}}

_Prepared: {{DATE}}_
_Manifest: [{{MANIFEST_NAME}}]({{MANIFEST_PATH}})_

## Scope

**Topic:** {{TOPIC}}

**Queries explored:**
{{QUERIES_LIST}}

**Date window:** {{DAYS}} days
**Papers considered:** {{COUNT_FETCHED}} ({{COUNT_INCLUDED}} read deeply, {{COUNT_RECS}} via citation recommendations)

## Executive summary

_Two to four sentences. The shape of the field as of this review, the dominant approach(es), the open question(s)._

{{EXECUTIVE_SUMMARY}}

## Taxonomy of approaches

_Group papers into 2-5 sub-approaches or schools of thought. Name each, describe the core idea, list its papers._

### {{APPROACH_1_NAME}}

{{APPROACH_1_DESCRIPTION}}

- {{PAPER_REF_1A}} — {{ONE_LINE_1A}}
- {{PAPER_REF_1B}} — {{ONE_LINE_1B}}

### {{APPROACH_2_NAME}}

{{APPROACH_2_DESCRIPTION}}

- {{PAPER_REF_2A}} — {{ONE_LINE_2A}}

## Comparison table

| Paper | Year | Approach | Evaluation | Code | Citations | Delta vs prior |
|---|---|---|---|---|---|---|
| [{{ID_1}}]({{URL_1}}) | {{YEAR_1}} | {{APPROACH_1}} | {{EVAL_1}} | {{CODE_1}} | {{CITE_1}} | {{DELTA_1}} |

## Disagreements and open problems

_What do papers explicitly disagree on? What does the field agree is unsolved?_

- {{DISAGREEMENT_1}}
- {{OPEN_PROBLEM_1}}

## Recommended reading order

For someone new to this topic:

1. **Foundational:** [{{REC_1}}]({{REC_URL_1}}) — {{REC_REASON_1}}
2. **State of the art:** [{{REC_2}}]({{REC_URL_2}}) — {{REC_REASON_2}}
3. **Best critique / limitation analysis:** [{{REC_3}}]({{REC_URL_3}}) — {{REC_REASON_3}}

## Per-paper notes

<!-- One sub-section per paper in the review. Use per_paper_card.md shape — every six-question row answered. -->

{{PAPER_CARDS}}

## Hand-off notes for downstream agents

_If another agent picks up a task in this topic area, they should know:_

- {{HANDOFF_1}}
- {{HANDOFF_2}}
- {{HANDOFF_3}}

A condensed brief for grep-reach is written to `~/.claude/skills/paper-research/state/topic_briefs/{{SLUG}}.md`.

## Source record

- Manifest: [{{MANIFEST_NAME}}]({{MANIFEST_PATH}})
- arXiv candidates fetched: {{COUNT_FETCHED}}
- Skipped (seen): {{COUNT_SEEN}}
- Skipped (suppressed): {{COUNT_SUPPRESSED}}
- Enriched with Semantic Scholar: {{COUNT_S2_ENRICHED}}
- Added via S2 recommendations: {{COUNT_RECS}}
- Source failures: {{SOURCE_FAILURES_OR_NONE}}
