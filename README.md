# Journal IF — Journal Impact Factor Lookup Skill

[![License: CC BY-NC 4.0](https://img.shields.io/badge/License-CC%20BY--NC%204.0-lightgrey.svg)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/Agents365-ai/journal-if?style=flat&logo=github)](https://github.com/Agents365-ai/journal-if/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/Agents365-ai/journal-if?style=flat&logo=github)](https://github.com/Agents365-ai/journal-if/network/members)
[![Latest Release](https://img.shields.io/github/v/release/Agents365-ai/journal-if?logo=github)](https://github.com/Agents365-ai/journal-if/releases/latest)
[![Last Commit](https://img.shields.io/github/last-commit/Agents365-ai/journal-if?logo=github)](https://github.com/Agents365-ai/journal-if/commits/main)

[![SkillsMP](https://img.shields.io/badge/SkillsMP-listed-1f6feb)](https://skillsmp.com)
[![ClawHub](https://img.shields.io/badge/ClawHub-listed-ff6b35)](https://clawhub.ai)
[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-compatible-2ea44f)](https://agentskills.io)

[中文](README_CN.md)

A Claude Code skill for looking up journal impact factors (JCR IF). Bundled with 636 journals, 635 of them with a 2025 JIF (JCR 2026), plus an OpenAlex fallback that gives a rough citation rate for other journals.

<img src="https://raw.githubusercontent.com/Agents365-ai/journal-if/main/docs/workflow.drawio.png" width="600" alt="Workflow">

## Features

| Feature | Native Claude Code | Journal IF |
|---------|-------------------|------------|
| Impact factor lookup | Hallucination / stale data | Curated CSV; every value carries its data year and source |
| Batch processing | Not supported | One journal per line, partial-success envelope |
| Abbreviations | Not supported | `J Biol Chem`, `JNCI`, JCR abbreviated titles |
| Search | Not supported | Match on title words, paginated |
| Offline lookup | Not supported | Bundled CSV works with `--offline` flag |
| Agent-native output | — | Stable JSON envelope, distinct exit codes, retryable errors |

## Data Sources

1. **Bundled CSV** — 636 journals, offline and instant. Each result has a `note` with its origin:

   | Origin | Journals | Status |
   |---|---|---|
   | [JCR 2026 reload](https://journalcitationreports.zendesk.com/hc/en-gb/articles/47808147130129-2026), 2026-10-14 | 336 | Final 2025 JIF |
   | JCR 2026 pending updates, 2026-09-04 | 89 | Provisional 2025 JIF |
   | [easyScholar](https://www.easyscholar.cc), queried 2026-12-24 | 210 | 2025 JIF; the year is inferred, because 31 of 31 control journals matched the reload value |
   | Older dataset | 1 | 2023 JIF (eLife; no current JIF found) |

2. **OpenAlex API** — free fallback for all other journals. It returns OpenAlex's `2yr_mean_citedness`, which can be far below the JIF (Nature: 21.8 against 56.1). Use it as a rough signal, and never compare it with a JIF.

Confirm a value in JCR before you cite it in a formal document.

## Installation

The skill bundle lives at `skills/journal-if/`:

```bash
# Any agent (Claude Code, Cursor, Copilot, …)
npx skills add Agents365-ai/journal-if -g
```

Or install the skill bundle manually into any `SKILL.md`-aware platform:

| Platform | Install |
|---|---|
| **Claude Code** (global) | `git clone https://github.com/Agents365-ai/journal-if.git /tmp/ji && cp -r /tmp/ji/skills/journal-if ~/.claude/skills/ && rm -rf /tmp/ji` |
| **Claude Code** (project) | `git clone https://github.com/Agents365-ai/journal-if.git /tmp/ji && cp -r /tmp/ji/skills/journal-if .claude/skills/ && rm -rf /tmp/ji` |
| **OpenClaw** (global) | replace `~/.claude/skills/` with `~/.openclaw/skills/` in the recipe above |

Or just clone the repo and run the CLI directly — it is pure Python 3.9+
standard library with no third-party dependencies, and works on macOS, Linux,
and Windows:

```bash
git clone https://github.com/Agents365-ai/journal-if.git
cd journal-if/skills/journal-if
python3 journal_if.py lookup "Nature Medicine"
python3 journal_if.py schema              # full machine-readable CLI contract
```

## Usage

### Natural Language

Ask Claude directly:

- "What's the impact factor of Nature Medicine?"
- "Compare the IF of Cell and Science"
- "Which immunology journals have IF > 20?"
- "Look up IF for this list of journals"

### Command Line

```bash
# Single journal lookup
python3 journal_if.py lookup "Nature Medicine"

# Search by title words (paginated)
python3 journal_if.py search "immunology" --limit 10 --offset 0

# Batch lookup (one journal per line)
python3 journal_if.py batch journals.txt

# Cache-only mode (no network)
python3 journal_if.py --offline lookup "Cell"

# Cache management
python3 journal_if.py cache status                # inspect local cache
python3 journal_if.py cache update                # refresh upstream CSV

# Machine-readable CLI contract (for AI agents and automation)
python3 journal_if.py schema
python3 journal_if.py schema lookup
```

### Agent-native output contract

Stdout is a stable JSON envelope when not attached to a terminal (piped or
captured by an agent runtime), and a human table/indent view when run on a TTY.
Every response carries the same shape:

- Success: `{"ok": true, "data": ..., "meta": {"schema_version", "cli_version", "latency_ms"}}`
- Partial (batch): `{"ok": "partial", "data": {"succeeded": [...], "failed": [...]}}`
- Error: `{"ok": false, "error": {"code", "message", "retryable", ...}}`

The `error.code` field is stable. Notable codes:

| Code | Retryable | Exit | Meaning |
|------|-----------|------|---------|
| `not_found` | no | 3 | Lookup completed but no source matched |
| `upstream_unavailable` | **yes** | 1 | OpenAlex API failed transiently; retry later or use `--offline` |
| `file_not_found` / `validation_error` | no | 2 | Bad input |
| `runtime_error` | yes | 1 | Unexpected internal failure |

Branch on `error.code` + `error.retryable` rather than exit code alone — exit
`1` covers both transient and runtime errors. Force a format with
`--format json|table|human` (or the back-compat `--json`); flags may appear
before or after the subcommand.

### Understanding Impact Factor

| IF Range | Typical Tier | Example |
|----------|-------------|---------|
| > 30 | Elite (top 0.1%) | Nature (56.1), Science (47.3), Cell (45.1) |
| 20–30 | Exceptional (top 1%) | Cancer Discovery (29.2), Gut (24.9), Hepatology (21.3) |
| 10–20 | Excellent (top 5%) | Nature Communications (18.1), Science Advances (13.9) |
| 5–10 | Strong (top 15%) | EMBO Journal (8.7), Cell Reports (7.7) |
| 2–5 | Solid | Scientific Reports (4.9), PLOS ONE (2.8) |
| < 2 | Niche / new | Many field-specific and new journals |

**Caveat:** IF varies dramatically by field — always compare within the same
discipline. Examples are 2025 JIFs, and the tier labels are rough.

## Requirements

- Python 3.9+ (no third-party packages required)

## ❤️ Support

If this skill helps you, consider supporting the author:

<table>
  <tr>
    <td align="center">
      <img src="https://raw.githubusercontent.com/Agents365-ai/images_payment/main/qrcode/wechat-pay.png" width="180" alt="WeChat Pay">
      <br>
      <b>WeChat Pay</b>
    </td>
    <td align="center">
      <img src="https://raw.githubusercontent.com/Agents365-ai/images_payment/main/qrcode/alipay.png" width="180" alt="Alipay">
      <br>
      <b>Alipay</b>
    </td>
    <td align="center">
      <img src="https://raw.githubusercontent.com/Agents365-ai/images_payment/main/qrcode/buymeacoffee.png" width="180" alt="Buy Me a Coffee">
      <br>
      <b>Buy Me a Coffee</b>
    </td>
    <td align="center">
      <img src="https://raw.githubusercontent.com/Agents365-ai/images_payment/main/awarding/award.gif" width="180" alt="Give a Reward">
      <br>
      <b>Give a Reward</b>
    </td>
  </tr>
</table>

## 👤 Author

**Agents365-ai**

- GitHub: https://github.com/Agents365-ai
- Bilibili: https://space.bilibili.com/441831884

## 📄 License

CC BY-NC 4.0 — Free for non-commercial use. Commercial use requires permission.

The license covers the code and documentation. Journal Impact Factor values are data from Clarivate's Journal Citation Reports and are not licensed by this repository. This project is not affiliated with Clarivate, easyScholar or OpenAlex.
