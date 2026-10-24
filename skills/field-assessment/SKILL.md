---
name: field-assessment
description: Create or update a field-survey document tracking research fields — evolution paragraph, newest-first paper list, and per-field assessment using research-taste criteria. Use when the user asks to create a field survey, add a field to one, or update an existing survey with the latest research.
---

# Field Assessment Skill

Generate and maintain a continual field survey where each section = evolution
paragraph + paper list + assessment.

## Workflow

1. **Determine the mode.**
   - The user names the fields to assess and (optionally) a target location.
   - **Target exists:** read it fully and apply the evolution rules below,
     preserving the document's structure and voice — the rules govern *what
     changes*, not its identity.
   - **New survey:** research each requested field's current state (use the
     `papers` MCP server when available, otherwise arXiv listing/search) and
     build the document from the template below.
2. **Do not save automatically.** Present the generated or updated document
   in the reply and wait. Only write it out when the user explicitly
   asks — and only to the exact location they give. Never invent a default
   location or name.

## Document template

```markdown
# Field Survey — Latest Papers (continually updated)

*Application angle noted where it exists — that's where your own research sits.*

---

## <Field Name>

### How the field is evolving

<evolution paragraph — per the "How to evolve each section over time" rules>

### Papers (newest first)

- **<Short Name>** (venue, Mon Year) — [arXiv id](https://arxiv.org/abs/<id>) — <one-line verdict + depth mark>

### Assessment (<date>, re-judge on major shifts)

<strong points> / <weak points> / standing verdict — see judging criteria
```

Multi-field surveys repeat the `## <Field Name>` block separated by `---`.

## How to evolve each section over time

Rules per update:

1. **Paper intake.** New papers at the **top** of the list, strict newest-first. Each entry keeps a one-line verdict (what it contributes and what it costs), plus a depth mark: `[abs]` (read at abstract level — trend mapping only) or `[full]` (read fully: appendices, limitations, baselines, ablations). Any paper we would *build on* must be `[full]` before it is trusted — the bodies are buried in the appendix, not in the abstract.
2. **Evolution paragraph.** Rewrite when the picture shifts materially, not per paper. It must always name: the active currents, the open problems/linchpins, and the application angle (where the field intersects your own research agenda). When a current stops producing papers (~2 quarters), mark it *declining* instead of silently keeping it.
3. **Forecasting.** Every new paper judged potentially top-3-in-quarter gets a predicted-impact line: *matters in 2 yrs / fills a named gap / dead in 1 yr*. When updating, re-check old forecasts and record the hit rate — a recorded wrong forecast is the point. A survey with no falsifiable predictions is a reading list, not judgement.
4. **Assessment.** Re-judge after every major shift (new current appears, a linchpin claimed solved, a field-level benchmark published), answering the judging questions against the *current* content — never carry the old verdict over verbatim.
5. **Saturation watch.** When the newest 5 papers in a section are all point solutions (known technique → known setting, no new framing), flag the field as saturating and shift attention to its named gaps and to the neighboring sections — subfields saturate right after they peak.
6. **Gap hygiene.** A claimed gap must carry an *importance argument*, not just an emptiness observation. Empty ≠ valuable: incumbents may have left it empty because existing engineering solutions suffice. Each gap states: why the incumbents' answer is insufficient for real applications.

## How to judge each field when content changes

**Per paper:**
- Difficult? Produces new knowledge, or is it "a simple matter of engineering"?
- Changes conventional thinking (new framing), or a point solution ("hit problem A, applied X; hit problem B, applied Y" hodge-podge)?
- Crisp intellectual nugget — the contribution summable in one sentence?
- Does the content support the conclusion: tuned baselines, ablations, honest limitations? Set trust accordingly.
- Forecast recorded (see evolution rule 3).

**Per field:**
- **Importance:** would solving the field's open problem matter practically? Apply to gaps too (evolution rule 6).
- **Race test:** is the fashionable center a race against labs with more compute? If yes, enter only at the edges, and only with a secret weapon (hardware access, data, theory the incumbents lack).
- **Linchpins:** what does everyone assume is already solved? Named linchpins are the best problem source; a linchpin claimed solved is a major-shift trigger (evolution rule 4).
- **Assumption drift:** which old assumptions did the field's premise invalidate? This is the legitimate reason to revive an old problem — state it explicitly.
- **Upstream vs also-ran:** are we early on this trend or reacting to announcements? Prefer upstream placements.
- **Verdict rule:** prefer the field/corner that passes upstream-trend + secret-weapon + linchpin tests over the one with the most papers. Judge per paper in mixed-quality fields.
