---
name: journal-if
description: Use when looking up journal impact factors (JCR IF), checking a journal's impact factor by name, comparing IF across journals, or answering questions about "影响因子" / "impact factor" / "IF". Triggers on "impact factor", "journal IF", "影响因子", "JCR", "IF score", "journal rank", "which journal has higher IF", "what is the IF of". Also use when the user mentions journal prestige, publication venue quality, or manuscript submission target evaluation. Fast offline lookup for 635 bundled journals; for other journals, quartiles or 中科院分区, prefer the easyscholar skill if it is installed.
license: CC-BY-NC-4.0
compatibility: Python 3.9+, standard library only. Network access is optional.
metadata:
  author: Agents365-ai
  version: "1.1.2"
  updated: "2026-12-24"
  homepage: https://github.com/Agents365-ai/journal-if
---

# Journal Impact Factor Lookup

Look up journal impact factors using a two-source cascade: bundled CSV cache (635 journals) → OpenAlex API (approximate 2-year IF for any journal).

**Critical rule:** Always use `journal_if.py` for lookups. Never guess impact factors — they change yearly and vary by edition.

**Report the data year and `note` with every number.** 634 of the 635 bundled journals have a 2025 JIF (JCR 2026). eLife is the exception: easyScholar returned no JIF for it on 2026-12-24, so its row is still the 2023 value; do not present that as current.

## Quick Reference

Run the commands from the directory that contains this file, or give the full path to `journal_if.py`.

| User wants... | Tier | Command |
| --------------- | ------ | --------- |
| Look up IF of a journal | read | `python3 journal_if.py lookup "Nature Medicine"` |
| Search titles and categories, highest IF first | read | `python3 journal_if.py search "cancer immunology"` |
| Process a list of journals | read | `python3 journal_if.py batch journals.txt` |
| Cache-only (no network) | read | `python3 journal_if.py --offline lookup "Cell"` |
| Inspect cache state | read | `python3 journal_if.py cache status` |
| Refresh upstream CSV | write | `python3 journal_if.py cache update` |
| Machine-readable CLI contract | read | `python3 journal_if.py schema` |
| Schema for one subcommand | read | `python3 journal_if.py schema lookup` |

### Output format

Stdout is a stable JSON envelope when the CLI is **not** attached to a terminal
(piped or captured by an agent), and a human-readable view when run on a TTY.
To force a format: `--format json|table|human|auto`. `--json` is a back-compat
alias for `--format json`.

Envelope shape:

- Success: `{ "ok": true, "data": {...}, "meta": { "schema_version", "cli_version", "latency_ms" } }`
- Partial success (batch): `{ "ok": "partial", "data": { "succeeded": [...], "failed": [...] }, "meta": {...} }`
- Error: `{ "ok": false, "error": { "code", "message", "retryable", ... }, "meta": {...} }`

### Exit codes

| Code | Meaning |
|------|---------|
| `0`  | success (including partial success) |
| `1`  | runtime / upstream error |
| `2`  | validation / bad input (missing file, bad flag, empty query) |
| `3`  | not found (no journal matched) |

### Error codes (inside `error.code`)

| Code | Retryable | Exit | Meaning |
| ------ | ----------- | ------ | --------- |
| `not_found` | no | 3 | Lookup completed but no source matched |
| `upstream_unavailable` | **yes** | 1 | OpenAlex API failed transiently; retry later or use `--offline` |
| `file_not_found` | no | 2 | Input file path does not exist |
| `validation_error` | no | 2 | Bad argument or flag combination |
| `runtime_error` | yes | 1 | Unexpected internal error |

## Data Sources

1. **Bundled CSV** — `data/journals_if.csv`, 635 journals, instant and offline. The `status` column gives the origin of each value, and the CLI prints it as `note`:

   | `status` | Journals | Meaning |
   | --- | --- | --- |
   | `reload` | 336 | Official 2025 JIF from the JCR 2026 reload of 2026-10-14. `june_jif` holds the value first published in June. |
   | `provisional` | 89 | 2025 JIF from the "Pending Data Updates" table of 2026-09-04, not in the October reload list. Confirm in JCR before citing. |
   | `easyscholar` | 209 | JCR JIF from the easyScholar API, queried 2026-12-24. The API gives no data year; 2025 is inferred because 31 of 31 control journals matched their `reload` value. Confirm in JCR before citing. |
   | `legacy` | 1 | 2023 JIF from the original dataset (eLife). |

2. **OpenAlex API** — free, open, covers almost all journals. The CLI returns OpenAlex's own `2yr_mean_citedness`. It can be far below the JIF, probably because it is not limited to citable items: on 2026-12-24 it gave 21.8 for Nature (JIF 56.1) and 3.7 for Gut (JIF 24.9). Use it as a rough signal only. Never call it the JCR impact factor, and never compare it with a JIF.

### JCR 2026 release

Source: [JCR 2026 data updates](https://journalcitationreports.zendesk.com/hc/en-gb/articles/47808147130129-2026), read 2026-12-24.

- **2026-06-17:** JCR 2026 released. It provides **2025** data, so the current number is "2025 JIF (JCR 2026)". 2026 data comes with JCR 2027.
- **2026-08-01:** deadline for correction requests for the reload.
- **2026-10-14:** reload. 336 journals changed. Use the reload value, not the June value: Nature Reviews Immunology went from 47.1 to 62.2, Hepatology from 18 to 21.3, European Heart Journal from 45.3 to 43.5.
- The page lists only journals whose metrics changed. It is not a full JIF table, so a journal missing from it is not evidence of anything. For other journals use the `easyscholar` skill if it is installed, [easyScholar](https://www.easyscholar.cc), or JCR itself (subscription).
- 26 journals with a pending JIF below 0.1 were left out of the CSV.

### When to use which

| Scenario | Source |
| ---------- | -------- |
| Quick check of a major journal | Bundled CSV (instant); check `year` |
| Journal not in the CSV | easyScholar first; the automatic OpenAlex fallback is only a rough signal |
| Formal submission / grant | Only a `reload` value comes directly from Clarivate's final list. Confirm every other value in JCR. OpenAlex IF ≠ official JCR IF. |
| Batch processing many journals | CSV for cached ones, OpenAlex for misses |
| Offline / air-gapped | `--offline` flag (bundled CSV only) |

## Workflow

### Step 1: Detect Intent

| Intent | Action |
| -------- | -------- |
| "What's the IF of Nature?" | `lookup "Nature"` |
| "Compare IF of Cell and Science" | Run `lookup` twice, compare results |
| "Which immunology journals have IF > 20?" | `search "immunology" --limit 100` then filter. Say that the list is incomplete: 394 of the 635 journals have no category and match by title only |
| "Process this list of journals" | `batch journals.txt` |
| "Is this a high-impact journal?" | `lookup` then interpret IF in field context |

### Step 2: Execute

Run the appropriate `journal_if.py` command. The script handles:

1. **Local CSV lookup** (instant, 635 journals)
2. **OpenAlex API fallback** (automatic, rough 2-year citation rate)
3. **Abbreviation matching** — "J Biol Chem", "NEW ENGL J MED", "JNCI", "NEJM", "PNAS". A partial title does not match, in the CSV or in OpenAlex; a `not_found` error lists `suggestions` when similar titles exist
4. **JIF first**: if OpenAlex identifies a journal that is in the CSV, the CLI returns the CSV value

### Step 3: Present Results

- Show the journal name, impact factor, and data year
- Pass on the `note`: official reload, provisional, or older value
- Note the source (CSV cache vs OpenAlex approximate)
- For search results: show a table with IF, year, and category

## Understanding Impact Factor

Examples are 2025 JIFs. The tier labels are rough.

| IF Range | Typical Tier | Example |
| ---------- | ------------- | --------- |
| > 30 | Elite (top 0.1%) | Nature (56.1), Science (47.3), Cell (45.1) |
| 20–30 | Exceptional (top 1%) | Cancer Discovery (29.2), Gut (24.9), Hepatology (21.3) |
| 10–20 | Excellent (top 5%) | Nature Communications (18.1), Science Advances (13.9) |
| 5–10 | Strong (top 15%) | EMBO Journal (8.7), Cell Reports (7.7) |
| 2–5 | Solid | Scientific Reports (4.9), PLOS ONE (2.8) |
| < 2 | Niche / new | Many field-specific and new journals |

**Caveats:**

- IF varies dramatically by field — a top mathematics journal may have IF < 5 while a mid-tier oncology journal has IF > 10.
- Always compare IF within the same field.
- The IF data year matters; values shift annually.
- An OpenAlex value and a JIF are not on the same scale. Do not rank one against the other.

## Batch Processing

Create a text file with one journal name per line:

```
Nature Medicine
Journal of Biological Chemistry
Proceedings of the National Academy of Sciences
```

Then run:

```bash
python3 journal_if.py batch journals.txt
```

Add `--offline` to use the bundled CSV only. In table output, the `Source` column separates a JIF from an OpenAlex value.

## Troubleshooting

| Issue | Solution |
| ------- | --------- |
| `not_found` | Use one of the `suggestions`, or `search` for partial titles |
| OpenAlex returns 0 or None IF | The journal may be too new (needs 2+ years of data) |
| OpenAlex IF differs from JCR | Expected, often by a lot. Do not cite it as a JIF. |
| `cache update` fails | Check the network; the bundled CSV is unaffected. Downloads go to `cache/`, or to `JOURNALIF_CACHE_DIR` if it is set |
| Wrong journal matched | Compare `name` with `query` in the result; use the full title |
