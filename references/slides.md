# Optional branch: editable academic briefing from a parsed paper

## Work order

1. Map the requested audience, language, structure and scope from the actual task. Build an outline around the paper's question, method, evidence and limitations; don't assume a section, result, causal claim, unit, or study type from a filename. Use multiple slides rather than compressing evidence. Address whether each statement is reported or interpretation. Put quantitative claims in their correct cohort, units, comparison and conditions, and separate author claims from yours. If the case only requests PDF parsing, do not use this branch.
2. Visually check source pages with the PDF renderer. Assemble a private JSON plan in `/app/work/deck-plan.json` (UTF-8). Claim `refs` address exact extracted source blocks, including table `source_lines` if needed. A substring match after whitespace normalization is only a mechanical check; it does not prove the claim. Review values, sign, uncertainty, denominator, and attribution. If a source exists only as raster or in an unreadable text layer, first recover and visually verify the region using the PDF workflow. Do not set verified manually without having read it. The automatic slide builder accepts the native-page records; if a genuine source region cannot be represented by those records, use the evaluator's declared slide tool with a verified physical page, bbox and exact visual/OCR transcription, or flag the limitation and omit the unsupported claim. Never substitute similar text from an unrelated block.
3. Render the actual PPTX and inspect every page for clipping, failed fonts, evidence footers, misleading labels, and overflow. Fix the plan and rerender. Never substitute slide mockups or an independently constructed PDF. Check speaker notes and that objects are editable. Output preview and data only if generated in this run; use an empty output subdirectory or delete clearly stale files before retrying. Keep an honest record of visual review and unresolved issues in the original case result. If the runtime has another declared Office renderer, use it to render the existing PPTX, verify pages, and record the exact command/engine. Do not overwrite the case's `result.json` with the script's `deck-status.json`.

## Dependencies and commands

Requires Python 3.10+, `python-pptx` 1.0.2 and `pypdf` 6.21.4 (outside the evaluator, `python -m pip install -r requirements.txt`; use installed compatible versions inside). Sources: `scanny/python-pptx` (MIT), `py-pdf/pypdf` (BSD-3-Clause). Local script can use LibreOffice `soffice` on PATH or use PowerPoint installed on Windows via the built-in Windows adapter in `scripts/deck.py`. LibreOffice renders in a temporary profile; pass `--renderer none` only to retain an editable deck without a preview or when rendering the same PPTX externally. Fonts are not embedded: select an installed font with the characters required (`fc-list` if provided or inspect actual Office render). With `pdftoppm` on PATH, the script can additionally produce PNGs from the same exported PDF using `--png`. No download, API credentials or external model calls are needed by the builder.

```sh
python3 /skills/weekly-skill/scripts/layout.py "$PDF" --out /app/work/paper
python3 /skills/weekly-skill/scripts/deck.py /app/work/deck-plan.json --out /app/output/slides --renderer auto
```

`--renderer` supports `auto`, `libreoffice`, `powerpoint`, `none`. A missing/invalid renderer yields exit 2 with a partial status and retains the editable deck, notes and map; invalid evidence or schema yields exit 1 and no new deck. Prefer processing in a new output directory. Successful machine validation is not a claim of completed visual review.

## Minimal plan example (hypothetical, not an official case)

```json
{
  "title": "Example paper briefing",
  "font": "DejaVu Sans",
  "sources": [{"id":"paper", "label":"study.pdf", "layout_dir":"/app/work/paper"}],
  "slides": [{"title":"Experimental design", "section":"Methods",
    "notes":"Explain the two conditions and clarify that this slide presents study design, not results.",
    "claims":[{"text":"The study compared two conditions.", "kind":"reported", "refs":[
      {"source":"paper", "page":2, "block":"p0002.b0007", "quote":"we compared two conditions"}
    ]}]
  }]
}
```

`layout_dir` is relative to the plan location or absolute. `refs` take 1-based physical page, block ID and a short exact quote. A `table_candidate` row is not a source block; use its underlying line IDs or separately verified evidence. `kind` is `reported` or `interpretation`; the latter is visibly marked. Multiple refs can cover a cross-page claim. Fields: 1–30 slides; each slide has 1–3 claims (1–2 with a table), heading, and substantive speaker notes. Optionally add a native `table` (`headers`, `rows`, `refs`), up to four columns and three data rows; link enough evidence for every row and do not infer unlabeled cells. Paginate a large table or choose fewer columns with reported units. The plan is a working intermediate, not a required case output.

The generated slide footer references e.g. `[1] p. 2`; the evidence map includes source labels and hashes, slide/claim IDs, quotes, physical pages, bboxes and notes coverage. The separate talk track is for rehearsal; the same notes and citation details are in the actual PPTX notes XML. Shapes, text and tables remain editable. A standalone source crop, if authored separately via a declared slide tool, must be identified as the one non-editable evidence image, not used as a substitute for all the slide objects.
