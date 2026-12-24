#!/usr/bin/env python3
"""Journal Impact Factor lookup tool.

Sources (in priority order):
1. Local CSV cache (curated dataset, bundled; official 2025 JIFs from JCR 2026 where known)
2. OpenAlex API fallback (its published 2-year mean citedness, an approximate IF)

Run `journal_if --help` for usage and `journal_if schema` for the full machine-readable
command contract. Stdout is stable JSON when not attached to a TTY.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import time
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.parse import quote
from urllib.request import Request, urlopen

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CLI_VERSION = "1.1.2"
SCHEMA_VERSION = "1.2.0"

# Exit codes
EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_VALIDATION = 2
EXIT_NOT_FOUND = 3

# Rate limiting for OpenAlex (polite default: 10 req/sec)
_OPENALEX_GAP = 0.11

_last_openalex_time = 0.0

CACHE_DIR = Path(
    os.environ.get("JOURNALIF_CACHE_DIR", "").strip() or Path(__file__).parent / "cache"
).expanduser()
DATA_DIR = Path(__file__).parent / "data"
BUNDLED_CSV = DATA_DIR / "journals_if.csv"

# Upstream CSV — a curated dataset maintained in the repo
UPSTREAM_BASE = "https://raw.githubusercontent.com/Agents365-ai/journal-if/main/skills/journal-if/data"
UPSTREAM_FILES = ["journals_if.csv"]

# Provenance of each CSV row, from its `status` column
STATUS_NOTES = {
    "reload": "Official 2025 JIF, JCR 2026 reload (2026-10-14)",
    "provisional": "Provisional 2025 JIF, JCR 2026 pending updates (2026-09-04); confirm in JCR",
    "easyscholar": "JCR JIF via easyScholar (2026-12-24); 2025 data year inferred, confirm in JCR",
    "legacy": "Older JIF, not updated for JCR 2026; check JCR for the 2025 value",
}

# Common names that neither the title nor the JCR abbreviation covers (normalized)
ALIASES = {
    "nejm": "new england journal of medicine",
    "pnas": "proceedings of the national academy of sciences",
    "proceedings of the national academy of sciences of the united states of america": "proceedings of the national academy of sciences",
    "proc natl acad sci u s a": "proceedings of the national academy of sciences",
    "proc natl acad sci usa": "proceedings of the national academy of sciences",
    "jco": "journal of clinical oncology",
    "jci": "journal of clinical investigation",
    "jem": "journal of experimental medicine",
    "jbc": "journal of biological chemistry",
}

# Network failures and malformed responses; URLError and TimeoutError are OSErrors
_FETCH_ERRORS = (OSError, HTTPException, ValueError)

_quiet = False


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


def update_cache() -> list[dict]:
    """Re-download the upstream CSV files. Returns one error entry per failure."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    errors = []
    for fname in UPSTREAM_FILES:
        url = f"{UPSTREAM_BASE}/{fname}"
        if not _quiet:
            print(f"  Downloading {fname}...", file=sys.stderr)
        try:
            _fetch(url, timeout=30, dest=CACHE_DIR / fname)
        except _FETCH_ERRORS as e:
            errors.append({"source": url, "error": str(e)})
    return errors


def _csv_rows(path: Path) -> list[dict]:
    """Parse a CSV of journal IF data. Columns: name, impact_factor, year,
    category, issn, and optionally abbrev, june_jif, status."""
    text = path.read_text(encoding="utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for r in reader:
        name = (r.get("name") or r.get("journal") or "").strip()
        if not name or name.startswith("#"):
            continue
        try:
            if_val = float(r.get("impact_factor", r.get("if", "")))
        except (ValueError, TypeError):
            if_val = None
        rows.append(
            {
                "name": name,
                "impact_factor": if_val,
                "year": r.get("year", "").strip() or None,
                "category": r.get("category", "").strip() or None,
                "issn": r.get("issn", "").strip() or None,
                "abbrev": (r.get("abbrev") or "").strip() or None,
                "june_jif": (r.get("june_jif") or "").strip() or None,
                "status": (r.get("status") or "").strip() or None,
                "note": STATUS_NOTES.get((r.get("status") or "").strip()),
            }
        )
    return rows


def load_cache() -> dict[str, dict]:
    """Load bundled + downloaded CSVs into a lookup dict keyed by normalized name.

    When both files hold a journal, the newer data year wins; ties go to the file
    written last, so `cache update` can deliver a correction within the same year.
    """
    index: dict[str, dict] = {}
    paths = [p for p in (BUNDLED_CSV, CACHE_DIR / "journals_if.csv") if p.exists()]
    for p in sorted(paths, key=lambda p: p.stat().st_mtime):
        for row in _csv_rows(p):
            key = _normalize(row["name"])
            if key not in index or (row["year"] or "") >= (index[key]["year"] or ""):
                index[key] = row
    return index


_cache: dict[str, dict] | None = None


def _get_cache() -> dict[str, dict]:
    global _cache
    if _cache is None:
        _cache = load_cache()
    return _cache


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _normalize(s: str) -> str:
    """Lowercase, '&' -> 'and', punctuation -> space, no leading 'the'."""
    s = re.sub(r"[\W_]+", " ", s.lower().replace("&", " and ")).strip()
    return re.sub(r"^the\s+", "", s)


_STOPWORDS = {"of", "the", "and", "in", "for", "a", "an", "on", "to"}


def _aliases(row: dict) -> set[str]:
    """Other exact names for a row: JCR abbreviation, and for titles such as
    'JNCI-JOURNAL OF THE NATIONAL CANCER INSTITUTE' the acronym and the full title."""
    out = set()
    if row.get("abbrev"):
        out.add(_normalize(row["abbrev"]))
    m = re.match(r"^([A-Z]{2,5})-(.+ .+)$", row["name"])
    if m:
        out.update(_normalize(g) for g in m.groups())
    return out


def _is_abbreviation(query_key: str, name_key: str) -> bool:
    """True if each query word starts the matching title word ('j biol chem')."""
    q = [w for w in query_key.split() if w not in _STOPWORDS]
    n = [w for w in name_key.split() if w not in _STOPWORDS]
    return (
        len(q) >= 2
        and len(q) == len(n)
        and all(full.startswith(short) for short, full in zip(q, n))
    )


def _fetch(url: str, timeout: int = 15, dest: Path | None = None) -> str:
    req = Request(
        url,
        headers={"User-Agent": f"journal-if/{CLI_VERSION} (+https://github.com/Agents365-ai/journal-if)"},
    )
    with urlopen(req, timeout=timeout) as resp:
        data = resp.read().decode("utf-8")
    if dest:
        dest.write_text(data, encoding="utf-8")
    return data


def _fetch_json(url: str, timeout: int = 15) -> Any:
    return json.loads(_fetch(url, timeout))


# ---------------------------------------------------------------------------
# OpenAlex fallback
# ---------------------------------------------------------------------------


def _pick_openalex(name: str, results: list[dict]) -> dict | None:
    """The result whose title is the query; else the only one with it as another title."""
    key = _normalize(name)
    for r in results:
        if _normalize(r.get("display_name") or "") == key:
            return r
    matches = []
    for r in results:
        others = [r.get("abbreviated_title") or "", *(r.get("alternate_titles") or [])]
        if key in map(_normalize, others) or _is_abbreviation(
            key, _normalize(r.get("display_name") or "")
        ):
            matches.append(r)
    return matches[0] if len(matches) == 1 else None


def _lookup_openalex(name: str) -> dict:
    """Read an approximate 2-year IF from the OpenAlex Source API.

    OpenAlex doesn't provide the JCR IF. It publishes `2yr_mean_citedness`: citations
    in the previous year to works from the two years before it, per work. It
    can be far below the JIF (Nature: 21.8 against 56.1 on 2026-12-24).

    If the matched journal is in the local cache, returns that row: a JIF is better.
    Raises NotFound when no title matches, UpstreamUnavailable on transient failure.
    """
    global _last_openalex_time
    elapsed = time.time() - _last_openalex_time
    if elapsed < _OPENALEX_GAP:
        time.sleep(_OPENALEX_GAP - elapsed)

    encoded = quote(name)
    url = f"https://api.openalex.org/sources?search={encoded}&per_page=10"
    try:
        _last_openalex_time = time.time()
        data = _fetch_json(url)
    except _FETCH_ERRORS as e:
        raise UpstreamUnavailable([{"source": "OpenAlex", "error": str(e)}]) from e

    results = data.get("results") or []
    best = _pick_openalex(name, results)
    if best is None:
        raise NotFound([r["display_name"] for r in results if r.get("display_name")])

    issns = {best.get("issn_l"), *(best.get("issn") or [])} - {None}
    row = _find_local(best.get("display_name") or "") or next(
        (r for r in _get_cache().values() if r["issn"] in issns), None
    )
    if row:
        return {**row, "source": "local cache (matched through OpenAlex)", "query": name}

    citedness = (best.get("summary_stats") or {}).get("2yr_mean_citedness")
    approx_if = round(citedness, 3) if citedness is not None else None

    return {
        "name": best.get("display_name", name),
        "impact_factor": approx_if,
        "year": str(time.gmtime().tm_year - 1),
        "query": name,
        "source": "OpenAlex (approximate 2-year IF — not official JCR)",
        "issn": best.get("issn_l"),
        "openalex_id": best.get("id"),
    }


class UpstreamUnavailable(Exception):
    def __init__(self, sources: list[dict]):
        self.sources = sources
        super().__init__("; ".join(f"{s['source']}: {s['error']}" for s in sources))


class NotFound(Exception):
    def __init__(self, suggestions: list[str]):
        self.suggestions = suggestions
        super().__init__("no journal matched")


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------


def _find_local(name: str) -> dict | None:
    """Find the cached row for a title, known alias, or abbreviation."""
    cache = _get_cache()
    key = _normalize(name)
    key = ALIASES.get(key, key)
    if key in cache:
        return {**cache[key], "source": "local cache"}

    # Only accept a match that covers the whole title. A looser substring match
    # answers "American Heart Journal" with the JIF of "Heart".
    matches = [r for r in cache.values() if key in _aliases(r)]
    if not matches:
        matches = [r for k, r in cache.items() if _is_abbreviation(key, k)]
    if len(matches) == 1:
        return {**matches[0], "source": "local cache (abbreviation)"}
    return None


def lookup_journal(name: str, allow_web: bool = True) -> dict:
    """Look up IF for a journal. Cascade: local cache -> OpenAlex.

    Raises NotFound when all sources gave a definitive miss, and
    UpstreamUnavailable when upstream failed transiently with no cache hit.
    """
    row = _find_local(name)
    if row:
        return {**row, "query": name}

    local = [r["name"] for r in fuzzy_search(name)[:5]]
    if not allow_web:
        raise NotFound(local)
    try:
        return _lookup_openalex(name)
    except NotFound as e:
        raise NotFound(list(dict.fromkeys(local + e.suggestions))[:5]) from None


def fuzzy_search(query: str) -> list[dict]:
    """Journals whose title contains every query word; used for suggestions."""
    cache = _get_cache()
    nq = _normalize(query)
    terms = nq.split()
    results = []
    for ck, cv in cache.items():
        if all(t in ck for t in terms):
            r = dict(cv)
            r["source"] = "local cache"
            results.append(r)

    # Exact prefix matches first, then by name length
    results.sort(
        key=lambda r: (not _normalize(r["name"]).startswith(nq), len(r["name"]))
    )
    return results


def search_journals(query: str) -> list[dict]:
    """Journals with every query word in the title or category: exact title, then by IF."""
    nq = _normalize(query)
    results = [
        {**row, "source": "local cache"}
        for key, row in _get_cache().items()
        if all(t in f"{key} {_normalize(row['category'] or '')}" for t in nq.split())
    ]
    results.sort(
        key=lambda r: (_normalize(r["name"]) != nq, -(r["impact_factor"] or 0))
    )
    return results


# ---------------------------------------------------------------------------
# Batch
# ---------------------------------------------------------------------------


def batch_lookup(filepath: str, allow_web: bool = True) -> dict:
    path = Path(filepath)
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    succeeded = []
    failed = []
    for line in lines:
        q = line.strip()
        if not q or q.startswith("#"):
            continue
        try:
            succeeded.append(lookup_journal(q, allow_web=allow_web))
        except UpstreamUnavailable as e:
            error = {
                "code": "upstream_unavailable",
                "message": f"Upstream failed for '{q}'",
                "retryable": True,
                "sources": e.sources,
            }
            failed.append({"query": q, "error": error})
        except NotFound as e:
            error = {
                "code": "not_found",
                "message": f"No IF data found for '{q}'",
                "retryable": False,
                "suggestions": e.suggestions,
            }
            failed.append({"query": q, "error": error})
    return {"succeeded": succeeded, "failed": failed}


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

SCHEMA: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "cli_version": CLI_VERSION,
    "global_flags": [
        {
            "name": "--format",
            "type": "string",
            "choices": ["json", "table", "human", "auto"],
            "default": "auto",
            "description": "Output format. 'auto' picks json when stdout is not a TTY.",
        },
        {"name": "--json", "type": "bool", "description": "Alias for --format json."},
        {
            "name": "--quiet",
            "type": "bool",
            "default": False,
            "description": "Suppress stderr progress.",
        },
        {
            "name": "--offline",
            "type": "bool",
            "default": False,
            "description": "Local cache only; skip OpenAlex.",
        },
    ],
    "exit_codes": {
        "0": "success (including partial success)",
        "1": "runtime / upstream error",
        "2": "validation / bad input",
        "3": "not found",
    },
    "error_codes": {
        "not_found": {
            "retryable": False,
            "exit_code": 3,
            "description": "No source matched the query",
        },
        "upstream_unavailable": {
            "retryable": True,
            "exit_code": 1,
            "description": "Upstream API failed transiently",
        },
        "file_not_found": {
            "retryable": False,
            "exit_code": 2,
            "description": "Input file does not exist",
        },
        "validation_error": {
            "retryable": False,
            "exit_code": 2,
            "description": "Bad argument or flag combination",
        },
        "runtime_error": {
            "retryable": True,
            "exit_code": 1,
            "description": "Unexpected internal error",
        },
    },
    "envelope": {
        "success": '{"ok": true, "data": ..., "meta": {...}}',
        "partial": '{"ok": "partial", "data": {"succeeded": [...], "failed": [...]}, "meta": {...}}',
        "error": '{"ok": false, "error": {"code": "...", "message": "...", "retryable": bool}, "meta": {...}}',
    },
    "commands": {
        "lookup": {
            "summary": "Look up impact factor for a journal",
            "mutates": "read",
            "params": [
                {
                    "name": "query",
                    "positional": True,
                    "nargs": "+",
                    "type": "string",
                    "required": True,
                    "description": "Journal name",
                },
            ],
        },
        "batch": {
            "summary": "Look up IF for a list of journals (one per line)",
            "mutates": "read",
            "params": [
                {
                    "name": "path",
                    "positional": True,
                    "type": "string",
                    "required": True,
                    "description": "Path to text file, one journal name per line",
                },
            ],
        },
        "search": {
            "summary": "Search titles and categories in the local cache, highest IF first",
            "mutates": "read",
            "params": [
                {
                    "name": "query",
                    "positional": True,
                    "nargs": "+",
                    "type": "string",
                    "required": True,
                    "description": "Search terms",
                },
                {"name": "--limit", "type": "integer", "default": 15},
                {"name": "--offset", "type": "integer", "default": 0},
            ],
        },
        "cache": {
            "summary": "Inspect or refresh the local cache",
            "mutates": "write",
            "params": [
                {
                    "name": "action",
                    "positional": True,
                    "type": "string",
                    "required": True,
                    "choices": ["status", "update"],
                    "description": "status: inspect cache; update: re-download upstream CSV",
                },
            ],
        },
        "schema": {
            "summary": "Print the command schema (JSON)",
            "mutates": "read",
            "params": [
                {
                    "name": "target",
                    "positional": True,
                    "type": "string",
                    "required": False,
                    "default": None,
                    "description": "Optional command name; omit to list all",
                },
            ],
        },
    },
}


# ---------------------------------------------------------------------------
# Envelope helpers
# ---------------------------------------------------------------------------


def _meta(**extra) -> dict:
    m: dict = {"schema_version": SCHEMA_VERSION, "cli_version": CLI_VERSION}
    m.update(extra)
    return m


def envelope_ok(data: Any, **extra) -> dict:
    env: dict = {"ok": True, "data": data}
    env.update(extra)
    env["meta"] = _meta(**env.get("meta", {}))
    return env


def envelope_error(code: str, message: str, retryable: bool = False, **fields) -> dict:
    err = {"code": code, "message": message, "retryable": retryable}
    err.update(fields)
    return {"ok": False, "error": err, "meta": _meta()}


def envelope_partial(succeeded: list, failed: list) -> dict:
    return {
        "ok": "partial" if failed else True,
        "data": {"succeeded": succeeded, "failed": failed},
        "meta": _meta(),
    }


def exit_code_for(env: dict) -> int:
    if env["ok"] in (True, "partial"):
        return EXIT_OK
    err = env.get("error") or {}
    code = err.get("code", "")
    if code == "not_found":
        return EXIT_NOT_FOUND
    if code in ("validation_error", "file_not_found"):
        return EXIT_VALIDATION
    return EXIT_RUNTIME


# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------


def _json_dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)


def _format_human_result(data: dict) -> str:
    lines = [
        f"  Journal:       {data.get('name', data.get('query', 'N/A'))}",
        f"  Impact Factor: {data.get('impact_factor', 'N/A')}",
    ]
    if data.get("year"):
        lines.append(f"  IF Year:       {data['year']}")
    if data.get("category"):
        lines.append(f"  Category:      {data['category']}")
    if data.get("issn"):
        lines.append(f"  ISSN:          {data['issn']}")
    if data.get("june_jif"):
        lines.append(f"  June 2026 JIF: {data['june_jif']} (before the reload)")
    if data.get("note"):
        lines.append(f"  Note:          {data['note']}")
    if data.get("source"):
        lines.append(f"  Source:        {data['source']}")
    return "\n".join(lines)


def _format_table(rows: list[dict]) -> str:
    if not rows:
        return "No results."
    headers = ["Journal", "IF", "Year", "Source", "Category"]
    body = [
        (
            r.get("name", r.get("query", "")),
            str(r.get("impact_factor", "N/A")),
            str(r.get("year", "")),
            "OpenAlex, not a JIF"
            if r.get("openalex_id")
            else f"JIF, {r.get('status') or 'unknown'}",
            r.get("category") or "",
        )
        for r in rows
    ]
    widths = [
        max(len(h), max((len(str(r[i])) for r in body), default=0))
        for i, h in enumerate(headers)
    ]
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    hdr = "|" + "|".join(f" {h:<{widths[i]}} " for i, h in enumerate(headers)) + "|"
    lines = [sep, hdr, sep]
    for row in body:
        lines.append(
            "|" + "|".join(f" {str(row[i]):<{widths[i]}} " for i in range(len(headers))) + "|"
        )
    lines.append(sep)
    return "\n".join(lines)


def resolve_format(args: argparse.Namespace) -> str:
    if getattr(args, "json", False):
        return "json"
    fmt = getattr(args, "format", "auto")
    if fmt and fmt != "auto":
        return fmt
    if not sys.stdout.isatty():
        return "json"
    return "human"


def emit(env: dict, fmt: str, command: str) -> None:
    if fmt == "json":
        print(_json_dump(env))
        return

    if not env["ok"]:
        err = env["error"]
        print(f"Error [{err['code']}]: {err['message']}", file=sys.stderr)
        if err.get("suggestions"):
            print(f"Similar titles: {'; '.join(err['suggestions'])}", file=sys.stderr)
        return

    if env["ok"] == "partial":
        succeeded = env["data"]["succeeded"]
        failed = env["data"]["failed"]
        if succeeded:
            print(_format_table(succeeded))
        print(f"\n{len(failed)} failed:", file=sys.stderr)
        for f in failed:
            print(f"  - {f['query']}: {f['error']['message']}", file=sys.stderr)
        return

    data = env["data"]

    if command == "lookup":
        print(_format_table([data]) if fmt == "table" else _format_human_result(data))
        return

    if command == "search":
        print(_format_table(data))
        return

    if command == "batch":
        print(_format_table(data.get("succeeded", [])))
        return

    if command == "cache":
        if isinstance(data, dict):
            for k, v in data.items():
                print(f"  {k}: {v}")
        return

    if command == "schema":
        print(_json_dump(data))
        return

    print(_json_dump(data))


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------


def _validate_input_file(path: str) -> dict | None:
    p = Path(path)
    if not p.exists():
        return envelope_error(
            "file_not_found", f"file not found: {path}", retryable=False
        )
    if not p.is_file():
        return envelope_error(
            "validation_error", f"not a regular file: {path}", retryable=False
        )
    return None


def _empty_query() -> dict:
    return envelope_error("validation_error", "query has no letters or digits")


def handle_lookup(args) -> dict:
    query = " ".join(args.query)
    if not _normalize(query):
        return _empty_query()
    try:
        return envelope_ok(lookup_journal(query, allow_web=not args.offline))
    except UpstreamUnavailable as e:
        return envelope_error(
            "upstream_unavailable",
            f"Upstream APIs failed for '{query}'; retry later or use --offline for cache-only",
            retryable=True,
            query=query,
            sources=e.sources,
        )
    except NotFound as e:
        return envelope_error(
            "not_found",
            f"No impact factor data found for '{query}'",
            retryable=False,
            query=query,
            suggestions=e.suggestions,
        )


def handle_search(args) -> dict:
    query = " ".join(args.query)
    if not _normalize(query):
        return _empty_query()
    if args.limit < 0 or args.offset < 0:
        return envelope_error(
            "validation_error", "--limit and --offset must be >= 0", retryable=False
        )
    all_results = search_journals(query)
    total = len(all_results)
    start = args.offset
    end = start + args.limit
    page_items = all_results[start:end]
    return envelope_ok(
        page_items,
        page={
            "offset": start,
            "limit": args.limit,
            "returned": len(page_items),
            "total": total,
            "has_more": end < total,
            "next_offset": end if end < total else None,
        },
    )


def handle_batch(args) -> dict:
    err = _validate_input_file(args.path)
    if err:
        return err
    try:
        result = batch_lookup(args.path, allow_web=not args.offline)
    except UnicodeDecodeError:
        return envelope_error("validation_error", f"not a UTF-8 text file: {args.path}")
    return envelope_partial(result["succeeded"], result["failed"])


def handle_cache(args) -> dict:
    global _cache
    action = args.action

    if action == "status":
        bundled_exists = BUNDLED_CSV.exists()
        cached_files = (
            [f.name for f in CACHE_DIR.iterdir() if f.suffix == ".csv"]
            if CACHE_DIR.exists()
            else []
        )
        try:
            idx = load_cache()
            total = len(idx)
        except Exception:
            total = None
        return envelope_ok(
            {
                "cache_dir": str(CACHE_DIR),
                "bundled_csv": str(BUNDLED_CSV),
                "bundled_exists": bundled_exists,
                "cached_files": cached_files,
                "total_journals": total,
            }
        )

    if action == "update":
        errors = update_cache()
        if errors:
            return envelope_error(
                "upstream_unavailable",
                "Upstream CSV download failed; the bundled data is unchanged",
                retryable=True,
                sources=errors,
            )
        idx = load_cache()
        _cache = idx
        return envelope_ok(
            {
                "action": "update",
                "total_journals": len(idx),
            }
        )

    return envelope_error(
        "validation_error", f"unknown cache action: {action}", retryable=False
    )


def handle_schema(args) -> dict:
    target = args.target
    if target is None:
        return envelope_ok(SCHEMA)
    cmd = SCHEMA["commands"].get(target)
    if cmd is None:
        return envelope_error(
            "not_found",
            f"No such command: {target}",
            retryable=False,
            known_commands=sorted(SCHEMA["commands"].keys()),
        )
    return envelope_ok({"command": target, **cmd})


HANDLERS = {
    "lookup": handle_lookup,
    "batch": handle_batch,
    "search": handle_search,
    "cache": handle_cache,
    "schema": handle_schema,
}


# ---------------------------------------------------------------------------
# Argparse
# ---------------------------------------------------------------------------


def _add_param(sp: argparse.ArgumentParser, param: dict) -> None:
    name = param["name"]
    desc = param.get("description", "")
    if param.get("positional"):
        kwargs: dict = {"help": desc}
        if "nargs" in param:
            kwargs["nargs"] = param["nargs"]
        elif not param.get("required", True):
            kwargs["nargs"] = "?"
        if "choices" in param:
            kwargs["choices"] = param["choices"]
        sp.add_argument(name, **kwargs)
        return
    kwargs = {"help": desc}
    ptype = param.get("type", "string")
    if ptype == "bool":
        kwargs["action"] = "store_true"
    elif ptype == "integer":
        kwargs["type"] = int
        kwargs["default"] = param.get("default")
    else:
        kwargs["default"] = param.get("default")
    if "choices" in param:
        kwargs["choices"] = param["choices"]
    sp.add_argument(name, **kwargs)


def _make_common_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--format",
        choices=["json", "table", "human", "auto"],
        default=argparse.SUPPRESS,
        help="Output format",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Alias for --format json",
    )
    common.add_argument(
        "--quiet",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Suppress stderr progress",
    )
    common.add_argument(
        "--offline",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Local cache only; skip OpenAlex API calls",
    )
    return common


def build_parser() -> argparse.ArgumentParser:
    common = _make_common_parser()
    p = argparse.ArgumentParser(
        prog="journal_if",
        parents=[common],
        description="Journal Impact Factor lookup — local cache + OpenAlex fallback.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"journal_if {CLI_VERSION}")
    sub = p.add_subparsers(dest="command", metavar="<command>")

    for cmd_name, cmd_spec in SCHEMA["commands"].items():
        sp = sub.add_parser(
            cmd_name,
            parents=[common],
            help=cmd_spec["summary"],
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        for param in cmd_spec["params"]:
            _add_param(sp, param)
    return p


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> int:
    global _quiet
    parser = build_parser()
    args = parser.parse_args()

    if not hasattr(args, "format"):
        args.format = "auto"
    if not hasattr(args, "json"):
        args.json = False
    if not hasattr(args, "quiet"):
        args.quiet = False
    if not hasattr(args, "offline"):
        args.offline = False
    _quiet = bool(args.quiet)

    if not args.command:
        parser.print_help(sys.stderr)
        return EXIT_VALIDATION

    fmt = resolve_format(args)
    handler = HANDLERS.get(args.command)
    if handler is None:
        env = envelope_error(
            "validation_error", f"unknown command: {args.command}", retryable=False
        )
        emit(env, fmt, args.command)
        return EXIT_VALIDATION

    t0 = time.time()
    try:
        env = handler(args)
    except Exception as e:
        env = envelope_error("runtime_error", f"unexpected error: {e}", retryable=True)
    env["meta"]["latency_ms"] = int((time.time() - t0) * 1000)

    emit(env, fmt, args.command)
    return exit_code_for(env)


if __name__ == "__main__":
    sys.exit(main())
