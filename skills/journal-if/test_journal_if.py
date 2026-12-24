#!/usr/bin/env python3
"""Offline regression tests. Run: python3 test_journal_if.py"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import journal_if as j


def source(name, issn="9999-9999", **extra):
    return {
        "display_name": name,
        "issn_l": issn,
        "issn": [issn],
        "id": "https://openalex.org/S1",
        "summary_stats": {"2yr_mean_citedness": 1.5},
        **extra,
    }


def run(*argv):
    out = io.StringIO()
    with mock.patch.object(sys, "argv", ["journal_if", *argv]):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = j.main()
    return code, out.getvalue()


def run_json(*argv):
    code, out = run("--json", *argv)
    return code, json.loads(out)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(j, "CACHE_DIR", self.tmp))
        self.enterContext(mock.patch.object(j, "_cache", None))
        self.enterContext(mock.patch.object(j, "_OPENALEX_GAP", 0))
        self.fetch = self.enterContext(mock.patch.object(j, "_fetch_json"))
        self.fetch.side_effect = AssertionError("unexpected network call")

    def openalex(self, *results):
        self.fetch.side_effect = None
        self.fetch.return_value = {"results": list(results)}

    if not hasattr(unittest.TestCase, "enterContext"):  # Python < 3.11

        def enterContext(self, cm):
            value = cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)
            return value


class Lookup(Base):
    def test_common_names_use_the_local_jif(self):
        for query, jif in [
            ("NEJM", 85.0),
            ("PNAS", 9.5),
            ("Proceedings of the National Academy of Sciences of the United States of America", 9.5),
            ("Lancet Oncology", 33.7),
            ("Nat Rev Immunol", 62.2),
        ]:
            self.assertEqual(j.lookup_journal(query)["impact_factor"], jif, query)

    def test_alias_targets_exist(self):
        self.assertLessEqual(set(j.ALIASES.values()), set(j.load_cache()))

    def test_openalex_match_returns_the_local_jif(self):
        self.openalex(source("Gut (London)", "0017-5749", alternate_titles=["Gut Lond"]))
        result = j.lookup_journal("Gut Lond")
        self.assertEqual((result["name"], result["impact_factor"]), ("Gut", 24.9))

    def test_openalex_rejects_a_different_title(self):
        self.openalex(source("Pediatric Blood & Cancer"), source("Blood Cancer Journal"))
        code, env = run_json("lookup", "Blood Cancer")
        self.assertEqual((code, env["error"]["code"]), (3, "not_found"))
        self.assertIn("Blood Cancer Journal", env["error"]["suggestions"])

    def test_openalex_accepts_title_and_abbreviation(self):
        self.openalex(source("Zzz Journal", abbreviated_title="Zzz J"), source("Other"))
        for query in ("The Zzz Journal", "ZZZ J."):
            self.assertEqual(j.lookup_journal(query)["name"], "Zzz Journal")

    def test_empty_query(self):
        for command in ("lookup", "search"):
            self.assertEqual(run_json(command, " - ")[0], 2)


class Batch(Base):
    def batch(self, text, *flags):
        path = self.tmp / "list.txt"
        path.write_bytes(text)
        return run_json(*flags, "batch", str(path))

    def test_offline_makes_no_network_call(self):
        _, env = self.batch(b"Cell\nZzz Journal\n", "--offline")
        self.assertEqual(len(env["data"]["succeeded"]), 1)
        self.assertEqual(env["data"]["failed"][0]["error"]["code"], "not_found")
        self.fetch.assert_not_called()

    def test_network_errors_do_not_lose_the_batch(self):
        for exc in (ConnectionResetError("reset"), ValueError("bad json")):
            self.fetch.side_effect = exc
            _, env = self.batch(b"Zzz Journal\nCell\n")
            self.assertEqual(env["data"]["succeeded"][0]["name"], "Cell")
            self.assertEqual(
                env["data"]["failed"][0]["error"]["code"], "upstream_unavailable"
            )

    def test_not_utf8(self):
        self.assertEqual(self.batch(b"\xff\xfe")[0], 2)


class Commands(Base):
    def test_search_covers_category_and_sorts_by_if(self):
        _, env = run_json("search", "immunology")
        values = [r["impact_factor"] for r in env["data"]]
        self.assertIn("Immunity", [r["name"] for r in env["data"]])
        self.assertEqual(values, sorted(values, reverse=True))

    def test_schema_without_target(self):
        code, env = run_json("schema")
        self.assertEqual(code, 0)
        self.assertIn("lookup", env["data"]["commands"])

    def test_latency_is_in_top_level_meta(self):
        for argv in (["lookup", "Cell"], ["--offline", "lookup", "Zzz"], ["schema"]):
            self.assertIn("latency_ms", run_json(*argv)[1]["meta"])

    def test_table_marks_openalex_values(self):
        self.openalex(source("Zzz Journal"))
        self.assertIn("not a JIF", run("--format", "table", "lookup", "Zzz Journal")[1])
        self.assertIn("JIF, reload", run("--format", "table", "lookup", "Gut")[1])


class Data(Base):
    def test_no_repeated_journals(self):
        rows = j._csv_rows(j.BUNDLED_CSV)
        names = [j._normalize(r["name"]) for r in rows]
        issns = [r["issn"] for r in rows if r["issn"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(issns), len(set(issns)))

    def test_same_year_correction_from_newer_file(self):
        header = "name,impact_factor,year,category,issn,abbrev,june_jif,status\n"
        path = self.tmp / "journals_if.csv"
        path.write_text(header + "Gut,99.9,2025,,,,,reload\n")
        bundled = j.BUNDLED_CSV.stat().st_mtime
        for offset, expected in ((10, 99.9), (-10, 24.9)):
            os.utime(path, (bundled + offset, bundled + offset))
            self.assertEqual(j.load_cache()["gut"]["impact_factor"], expected)


if __name__ == "__main__":
    unittest.main()
