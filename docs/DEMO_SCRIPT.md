# Demo script (about 5 minutes)

Audience: automation engineers. The point to land: **this is not a form filler, it's a controlled automation
pipeline.** It decides what it may do on its own, stops where a human must decide, and proves its output is
correct before releasing it.

## Setup (before the call)

1. `pip install -r requirements.lock && pip install --no-deps -e .` and install Poppler (README, Quick start).
2. `formpilot serve` and check the top bar shows **PDFium** and **Poppler** in green. Start from an empty
   workspace (delete `./workspace` to reset).
3. Share the browser window at 1440×900 or wider.

## Talk track

| Time | Do | Say |
|---|---|---|
| 0:00 | Point at the top bar | "Official USCIS I-90, edition 01/20/25. Everything runs on this laptop; no data leaves it and no LLM sees client data." |
| 0:20 | Click **Run all demo cases** | "Five fictional clients just landed in a watched inbox. Nobody clicks 'process': the queue picks them up." |
| 0:30 | Watch the pipeline (Follow live is on) | "Each case goes through 9 automated stages: load, reconcile against evidence, map to 195 PDF fields, run five rule families, check coverage, decide the gate, seal the package with a SHA-256." |
| 1:00 | Point at the queue | "One READY, one needs REVIEW, three BLOCKED. The gate decides what a human even gets asked about." |
| 1:20 | Select **Evidence conflict** | "The intake says one A-Number and the scanned card says another. The system refuses to choose. It names both cells, and it even spots that birth and citizenship were probably swapped." |
| 1:50 | Select **Clean case**, scroll the report | "Every value has a provenance record: the source cell, the transformation, the rules it passed. Even blank fields say *why* they're blank." |
| 2:30 | Click **Approve…**, tick the box, approve | "This is the human gate. The approval is bound to this exact package hash. Software never approves and never signs." |
| 2:50 | Click **Generate PDF** | "Generation re-hashes every input against the approval, fills the official form with an Acrobat-style incremental save, keeping the government's signature and permissions intact, then verifies three ways: field values, appearance streams, and two independent renderers with pixel diffs. Only then is the bundle published, atomically." |
| 3:40 | Open the **Filled PDF** tab | "Here's the official form, filled." |
| 4:00 | Click **Tamper with intake** | "Now someone edits one cell after approval: weight 140 → 145. Watch." |
| 4:10 | Point at the red **Re-hash inputs** stage | "Refused: `APPROVAL_INVALIDATED: input_sha256 mismatch`. Nothing was generated. That's the control working." |
| 4:30 | Drag an `.xlsx` onto the queue (optional) | "Same thing for any new file: drop it in, and the pipeline takes it from there." |

## Likely questions

- **Where's the AI?** In the Claude Agent Skill (`.claude/skills/uscis-i90-fill`), which orchestrates and explains
  in chat. The pipeline itself is deterministic, so every decision is reproducible and auditable.
- **Is the evidence OCR'd?** No. Evidence is seeded metadata; extraction is a deliberate seam for later. The
  dashboard says so.
- **Why two renderers?** A value in the PDF dictionary isn't proof that a person will see it. Each renderer
  independently confirms the filled regions changed and nothing else on the page did.
- **What if Poppler is missing?** Generation is disabled up front with install steps; nothing half-runs.
