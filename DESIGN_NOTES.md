# Design notes

Short rationale for the non-obvious decisions in this codebase, and an honest
list of what's still a known limitation.

## Why the notification tool makes no LLM call

The first version generated the human-readable email with a second LLM call.
That's an extra ~$/token cost for output that's entirely determined by the
already-extracted structured data — there's nothing left to "generate," only
formatting. Moving it to a Python template (`tools/notification.py`) made the
tool free to run, deterministic (same input → same output, testable without
an API key), and impossible for the model to quietly hardcode something
(see next section).

## Why tax/PO instructions are built from data, not hardcoded

An earlier version's `action_required` list literally said "Apply taxes per
ship-to jurisdiction (Ontario HST 13%; Québec GST 5% + QST 9.975%)" and
defaulted payment terms to "Net 30" when missing. Both happened to match the
sample invoice and would silently mislead on any other one (different
province, different terms, no tax at all). `_tax_action_line` and
`_build_action_required` now read `taxes[]` and `payment_terms` from the
extracted data and say "NOT EXTRACTED — verify manually" when a field is
genuinely absent, instead of inventing a plausible-looking default.

## Why the extraction result isn't passed as a tool argument

Originally `send_cs_notification(invoice_json, ...)` took the full extracted
JSON as an argument, meaning the orchestrating agent had to *retype* the
entire multi-KB blob from tool 1's output into tool 2's call. Two problems:
it costs tokens for no reason (the data doesn't change in transit), and a
lightweight routing model can garble it — this was caught during testing:
switching the routing model to `gpt-5-nano` for cost reasons produced
`"invoice_json was not valid JSON"` because the model corrupted the string
while reproducing it.

Fix: `extract_invoice_data` caches its result in `tools.pdf_extraction.LAST_RESULT`.
`send_cs_notification` reads from there directly. The agent still sees the
full extraction result (to check for an `"error"` key and to report what
happened), but never has to reproduce it as a function-call argument.

## Validation is deterministic, not LLM-judged

`validators.py` has zero model calls. Totals reconciliation, required-field
checks, and PO cross-referencing are things a few lines of arithmetic check
reliably; asking a model to "check if this invoice looks right" is slower,
costs tokens, and is less trustworthy than `abs(a - b) <= tolerance`.

## Source provenance is verified, not just self-reported

The extraction prompt asks the model to tag key fields (`invoice_number`,
`total_due`, etc.) with the page/image label it found them in. That
self-report is then checked in `_verify_source_map`: the claimed value must
actually appear (exact match or numeric-normalized match) in the text of the
labeled source. If it doesn't, the label is suffixed
`(unverified — value not confirmed at this source)` rather than presented as
fact. This matters because in testing the model sometimes tagged every field
with the same label (e.g. the page-1 header image) even when a value clearly
came from a later text page — a plausible-sounding but wrong self-report is
worse than no provenance at all.

## Known limitations

- **Embedded images only.** `_ocr_images` reads images embedded as XObjects
  via `get_images(full=True)`. A fully scanned/rasterized invoice (no
  embedded images, no extractable text layer) would need a fallback that
  renders whole pages to an image (`page.get_pixmap()`) and OCRs those —
  not implemented, since the sample invoice doesn't need it.
- **Provenance is best-effort.** The verification step catches "value isn't
  actually in the claimed source" but can't catch "value is in a *different*
  page than claimed" if the same number happens to appear on both. It's a
  sanity check, not a guarantee.
- **PO cross-check is regex-based.** `PO_PATTERN` in `main.py` looks for
  `PO[\s:#-]*<alphanumeric>` in the email subject/body. It won't catch PO
  references phrased unusually.
- **One extraction pass, no repair loop.** If the structured-extraction call
  returns JSON missing a field, there's no retry-with-feedback — it's
  reported via `validation.warnings` for a human to check instead of the
  agent spending another model call trying to self-correct. This is a
  deliberate cost/reliability tradeoff given the assignment's usage limits.
