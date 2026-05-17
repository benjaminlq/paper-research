#!/usr/bin/env python3
"""PyMuPDF wrapper: extract sectioned text from an academic paper PDF.

CLI:
  extract_pdf.py <pdf_path> [--json <out.json>] [--first-n N]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

try:
    import fitz  # PyMuPDF
except ImportError as e:
    raise SystemExit(
        "PyMuPDF is required. Install with: pip install pymupdf\n"
        f"(import error: {e})"
    )


# Known section labels — case-insensitive, optionally preceded by a numeric prefix.
KNOWN_HEADINGS = [
    "abstract",
    "introduction",
    "background",
    "related work",
    "preliminaries",
    "problem statement",
    "method",
    "methods",
    "methodology",
    "approach",
    "model",
    "architecture",
    "training",
    "experiments",
    "experimental setup",
    "evaluation",
    "results",
    "analysis",
    "ablation",
    "ablations",
    "ablation study",
    "discussion",
    "limitations",
    "conclusion",
    "conclusions",
    "future work",
    "acknowledgments",
    "acknowledgements",
    "references",
    "bibliography",
    "appendix",
]

# Match either "1 Introduction", "1. Introduction", "1.1 Method", "Introduction"
HEADING_RE = re.compile(
    r"^\s*(?:(\d+(?:\.\d+)*)\.?\s+)?([A-Z][A-Za-z][A-Za-z0-9 \-:,/&]{1,80})\s*$"
)


def _is_heading(text: str, font_size: float, body_size: float) -> bool:
    text = text.strip()
    if not text or len(text) > 90:
        return False
    lower = text.lower()
    # Strip numeric prefix for known-heading matching
    bare = re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", lower).strip()
    if bare in KNOWN_HEADINGS:
        return True
    if any(bare.startswith(k + " ") or bare == k for k in KNOWN_HEADINGS):
        return True
    # Heuristic: numeric prefix + capitalized words + larger font
    m = HEADING_RE.match(text)
    if m and font_size and body_size and font_size >= body_size + 0.7:
        return True
    return False


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    if n % 2 == 1:
        return s[n // 2]
    return 0.5 * (s[n // 2 - 1] + s[n // 2])


def _collect_blocks(doc: "fitz.Document") -> list[dict]:
    """Flatten PDF into ordered blocks with font-size info."""
    blocks: list[dict] = []
    for page_idx, page in enumerate(doc):
        pdict = page.get_text("dict")
        for b in pdict.get("blocks", []):
            if b.get("type", 0) != 0:
                continue  # image block
            lines = b.get("lines", [])
            text_parts = []
            sizes: list[float] = []
            for ln in lines:
                spans = ln.get("spans", [])
                line_text = "".join(s.get("text", "") for s in spans)
                for s in spans:
                    if s.get("size"):
                        sizes.append(float(s["size"]))
                if line_text.strip():
                    text_parts.append(line_text)
            text = "\n".join(text_parts).strip()
            if not text:
                continue
            blocks.append({
                "page": page_idx + 1,
                "text": text,
                "font_size": _median(sizes),
                "bbox": list(b.get("bbox", [])),
            })
    return blocks


def _extract_abstract(blocks: list[dict]) -> str:
    """Take everything between an 'abstract' heading and the next heading (or up to 30 lines)."""
    for i, b in enumerate(blocks):
        first_line = b["text"].splitlines()[0].strip().lower()
        if first_line.startswith("abstract"):
            # If the block contains both 'Abstract' and body text, return body of this block
            rest = b["text"].split("\n", 1)
            if len(rest) == 2 and len(rest[1].strip()) > 50:
                return rest[1].strip()
            # Otherwise collect following blocks until next heading or 4 blocks
            collected: list[str] = []
            for nb in blocks[i + 1 : i + 6]:
                first = nb["text"].splitlines()[0].strip().lower()
                if any(first.startswith(k) for k in ("introduction", "1 introduction", "1. introduction", "keywords")):
                    break
                collected.append(nb["text"])
            return "\n\n".join(collected).strip()
    return ""


def _extract_references(blocks: list[dict]) -> list[str]:
    refs: list[str] = []
    in_refs = False
    for b in blocks:
        first = b["text"].splitlines()[0].strip().lower()
        bare = re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", first)
        if bare in ("references", "bibliography"):
            in_refs = True
            continue
        if in_refs:
            # Stop if we hit an appendix-style heading
            if bare in ("appendix", "supplementary material", "supplementary"):
                break
            # Split references roughly by leading [N] or N.
            text = b["text"]
            chunks = re.split(r"\n(?=\[?\d+[\.\]])", text)
            for c in chunks:
                c = c.strip()
                if c:
                    refs.append(c)
    return refs


def _extract_figures(blocks: list[dict]) -> list[str]:
    caps: list[str] = []
    for b in blocks:
        for line in b["text"].splitlines():
            ls = line.strip()
            if re.match(r"^(Figure|Fig\.?|Table)\s+\d+", ls, flags=re.IGNORECASE):
                caps.append(ls)
    return caps


def extract_sections(pdf_path: Path) -> dict:
    """Return {abstract, sections[{heading, text}], references[], figures_captions[], page_count, warnings[]}."""
    warnings: list[str] = []
    doc = fitz.open(str(pdf_path))
    blocks = _collect_blocks(doc)
    page_count = doc.page_count
    doc.close()

    if not blocks:
        warnings.append("no text blocks extracted")
        return {
            "abstract": "",
            "sections": [],
            "references": [],
            "figures_captions": [],
            "page_count": page_count,
            "warnings": warnings,
        }

    body_size = _median([b["font_size"] for b in blocks if b["font_size"]])

    sections: list[dict] = []
    current: dict | None = None
    for b in blocks:
        first_line = b["text"].splitlines()[0]
        if _is_heading(first_line, b["font_size"], body_size):
            if current and current["text"].strip():
                sections.append(current)
            current = {"heading": first_line.strip(), "text": "", "page": b["page"]}
            # If the block contains heading + body in one block, include the body
            remainder = b["text"].split("\n", 1)
            if len(remainder) == 2:
                current["text"] = remainder[1].strip()
        else:
            if current is None:
                current = {"heading": "(prefix)", "text": "", "page": b["page"]}
            current["text"] += ("\n\n" if current["text"] else "") + b["text"]
    if current and current["text"].strip():
        sections.append(current)

    abstract = _extract_abstract(blocks)
    refs = _extract_references(blocks)
    figs = _extract_figures(blocks)

    if not abstract:
        warnings.append("abstract not detected")
    if not sections:
        warnings.append("no sections detected — use first_n_pages_text as fallback")

    return {
        "abstract": abstract,
        "sections": sections,
        "references": refs,
        "figures_captions": figs,
        "page_count": page_count,
        "body_font_size": body_size,
        "warnings": warnings,
    }


def first_n_pages_text(pdf_path: Path, n: int = 3) -> str:
    doc = fitz.open(str(pdf_path))
    parts: list[str] = []
    for i, page in enumerate(doc):
        if i >= n:
            break
        parts.append(page.get_text("text"))
    doc.close()
    return "\n\n".join(parts).strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf_path")
    parser.add_argument("--json", dest="json_out", default=None, help="Write JSON to this path")
    parser.add_argument("--first-n", type=int, default=0, help="Print first N pages of raw text and exit")
    args = parser.parse_args(argv)

    pdf = Path(args.pdf_path).expanduser()
    if not pdf.exists():
        raise SystemExit(f"PDF not found: {pdf}")

    if args.first_n:
        print(first_n_pages_text(pdf, args.first_n))
        return 0

    result = extract_sections(pdf)
    if args.json_out:
        out = Path(args.json_out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(f"wrote {out}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
