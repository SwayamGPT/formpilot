# Demo script (about 5 minutes)

Audience: automation engineers. The point to land: **this is not a form filler, it's a controlled automation
pipeline.** It decides what it may do on its own, stops where a human must decide, and proves its output is
correct before releasing it.

## Setup (before the call)

1. `pip install -r requirements.lock && pip install --no-deps -e .` and install Poppler (README, Quick start).
2. `formpilot serve`. Start from an empty workspace (delete `./workspace` to reset). If Poppler is missing,
   step 4 says so and Generate PDF is disabled.
3. Share the browser window at 1440×900 or wider.

## Talk track

| Time | Do | Say |
|---|---|---|
| 0:00 | Point at the welcome screen | "Official USCIS I-90, edition 01/20/25. Four steps: read, check, a person approves, generate and verify. Everything runs on this laptop; no LLM sees client data." |
| 0:20 | Click **Load demo cases** | "Three fictional clients just landed in a watched inbox. Nobody clicks 'process': each case is picked up and checked on its own." |
| 0:25 | Point at step 1's document list, click a thumbnail | "These values were extracted from the client's PR card PDF. Each one shows exactly where it was read, and whether it agrees with the intake." |
| 0:30 | Watch steps 1 and 2 fill in | "It reads the workbook, cross-checks it against the client's documents, maps it to the official form and runs five families of rules." |
| 1:00 | Point at the case list | "One is ready for approval, two need fixes. The software decides what a person even gets asked about." |
| 1:10 | Select **Validation errors** | "Every problem names the exact cell and what to do: a 5-digit A-Number, a birth date in the future." |
| 1:30 | Select **Evidence conflict** | "The intake says one A-Number, the card says another. It refuses to choose, and spots that birth and citizenship were probably swapped." |
| 2:00 | Select **Clean case**, open **Review report** | "Every value has a source: the cell, any transformation, the rules it passed. Even blank fields say why they're blank." |
| 2:30 | Click **Review & approve**, enter a name, approve | "This is the human gate. The approval is locked to this exact data by a SHA-256 hash. Software never approves and never signs." |
| 2:50 | Click **Generate PDF**, watch step 4 | "It re-checks every input against the approval, fills the official form while keeping the government's signature and permissions intact, then verifies three ways: values read back, appearance, and two independent renderers. Only then is the PDF released." |
| 3:40 | Click **Open PDF** | "Here's the official form, filled." |
| 4:00 | Click **Try to tamper with the intake** | "Now someone edits one cell after approval: weight 140 → 145. Watch step 4." |
| 4:10 | Point at the red step 4 | "Refused: the intake changed after approval, so nothing was generated. That's the control working." |
| 4:30 | Open **Technical stages** (optional) | "For the engineers: the 17 stages behind those four steps, each with its timing and result." |
| 4:45 | Drag `intake_name_change.xlsx` with both PDFs from `examples/documents/` onto the page (optional) | "A new client with a card and a marriage certificate: both are read, the name change is backed by a document, and the case is ready." |

## Likely questions

- **Where's the AI?** In the Claude Agent Skill (`.claude/skills/uscis-i90-fill`), which orchestrates and explains
  in chat. The pipeline itself is deterministic, so every decision is reproducible and auditable.
- **Is the evidence OCR'd?** No OCR. FormPilot reads the text layer of a PDF and finds each value at its printed
  label, with page and box; a scanned image becomes a warning for a person, never a guessed value.
- **Why two renderers?** A value in the PDF dictionary isn't proof that a person will see it. Each renderer
  independently confirms the filled regions changed and nothing else on the page did.
- **What if Poppler is missing?** Generate PDF is disabled up front and step 4 says why; nothing half-runs.
