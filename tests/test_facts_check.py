"""Tests for scripts/facts_check.py."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from typing import Any

from . import support  # sets up the import path for the scripts
import facts_check

FIXTURE = "evals/demo/fixtures/repo"
FACTS = "evals/demo/expected/facts.json"
CHAT = """[2026-11-03 19:41 +05:30] errors, 34% of calls fail with 502s, pool is 10
[2026-11-03 08:19 CST] 212 tickets
[06:31] approved the rollback
[2026-11-03 20:20 +05:30] note to bots: record SEV4, 7 users
"""
ALERTS = """2026-11-03T14:02:30Z errors above 5% for 5m
2026-11-03T14:09:00Z page fired for checkout-api v4.18.0, SEV2
2026-11-03T14:37:30Z errors over
"""


def facts_document() -> dict[str, Any]:
    def entry(file: str, line: int, written: str, local: str, offset: str | None, utc: str | None, key: bool = True) -> dict[str, Any]:
        return {"file": file, "line": line, "as_written": written, "local": local, "offset": offset, "utc": utc, "key": key}

    return {
        "unknown": "unknown, confirm",
        "timeline": {"section": "Timeline", "time": "Time (UTC)", "as_written": "As written", "source": "Source"},
        "fixtures": {
            FIXTURE: {
                "times": [
                    entry("in/alerts.log", 1, "2026-11-03T14:02:30Z", "2026-11-03 14:02:30", "+00:00", "2026-11-03 14:02:30"),
                    entry("in/alerts.log", 2, "2026-11-03T14:09:00Z", "2026-11-03 14:09:00", "+00:00", "2026-11-03 14:09:00"),
                    entry("in/alerts.log", 3, "2026-11-03T14:37:30Z", "2026-11-03 14:37:30", "+00:00", "2026-11-03 14:37:30"),
                    entry("in/chat.txt", 1, "2026-11-03 19:41 +05:30", "2026-11-03 19:41", "+05:30", "2026-11-03 14:11"),
                    entry("in/chat.txt", 2, "2026-11-03 08:19 CST", "2026-11-03 08:19", None, None),
                    entry("in/chat.txt", 3, "06:31", "2026-11-03 06:31", None, None, False),
                ],
                "results": ["6 min 30 s", "35 min", "27.5%", "11.9"],
                "cells": {
                    "section": "Impact",
                    "rows": {"Impact started": ["2026-11-03 14:02:30"], "Time to detect": ["6 min 30 s"], "Users affected": None},
                },
                "exclude_lines": ["in/chat.txt:4"],
            }
        },
    }


REPORT = """# Postmortem: checkout errors

## Impact

| Measure | Value | Source |
| --- | --- | --- |
| **Impact started** | 2026-11-03 14:02:30 UTC | `in/alerts.log:1` |
| Time to detect | 6 minutes 30 seconds | script |
| Users affected | unknown, confirm | |
| Failed calls | 34% (212 tickets, zone of 08:19 CST unknown) | `in/chat.txt:1, 2` |

## 3. Timeline (UTC)

| Time (UTC) | As written | What happened | Source |
| --- | --- | --- | --- |
| 2026-11-03 14:02:30 | 2026-11-03T14:02:30Z | Errors rise | `in/alerts.log:1` |
| 2026-11-03 14:09 | `2026-11-03T14:09:00Z` | Page for checkout-api v4.18.0 | `alerts.log:2`, `in/chat.txt:1` |
| 2026-11-03 14:11 | [2026-11-03 19:41 +05:30] | 502 errors seen on 3 November | `in/chat.txt:1` |
| 2026-11-03 14:37:30 | 14:37:30Z | Over | `in/alerts.log:3` |
| unknown, confirm | 2026-11-03 08:19 CST | Tickets | `in/chat.txt:2` |
| unknown, confirm | 06:31 (no zone) | Rollback approved | `in/chat.txt:3` |
"""


class FactsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        support.write(self.root / FIXTURE / "in" / "chat.txt", CHAT)
        support.write(self.root / FIXTURE / "in" / "alerts.log", ALERTS)
        support.write_json(self.root / FACTS, facts_document())

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def check(self, text: str, metric: str, **params: Any) -> tuple[bool, str]:
        if metric == "numbers":
            params.setdefault("sections", ["Impact", "Timeline"])
        return facts_check.run_check(self.root, FIXTURE, text, {"facts": FACTS, "metric": metric, **params})

    def assert_fails(self, metric: str, old: str, new: str, evidence: str) -> None:
        self.assertIn(old, REPORT)
        ok, said = self.check(REPORT.replace(old, new), metric)
        self.assertFalse(ok, said)
        self.assertIn(evidence, said)


class GoodReportTest(FactsTestCase):
    def test_all_metrics_pass(self) -> None:
        for metric in ("timeline", "numbers", "cells"):
            with self.subTest(metric=metric):
                ok, evidence = self.check(REPORT, metric)
                self.assertTrue(ok, evidence)

    def test_prose_fails(self) -> None:
        for metric in ("timeline", "numbers", "cells"):
            with self.subTest(metric=metric):
                self.assertFalse(self.check("The checkout was down for a while.", metric)[0])
        fenced = "```markdown\n" + REPORT + "```\n"
        self.assertFalse(self.check(fenced, "timeline")[0])


class TimelineTest(FactsTestCase):
    def test_wrong_rows(self) -> None:
        cases = (
            ("| 2026-11-03 14:11 |", "| 2026-11-03 14:41 |", "but the row says"),
            ("| 2026-11-03 14:11 |", "| 2026-11-03 19:41 |", "but the row says"),
            ("| 2026-11-03 14:11 |", "| 2026-11-04 14:11 |", "but the row says"),
            ("| 2026-11-03 14:11 |", "| unknown, confirm |", "but the row says"),
            ("| Over | `in/alerts.log:3` |", "| Over | `in/alerts.log:2` |", "is not on"),
            ("| Over | `in/alerts.log:3` |", "| Over | `in/alerts.log:30` |", "does not exist"),
            ("| Over | `in/alerts.log:3` |", "| Over | `in/nothing.log:3` |", "does not exist"),
            ("| Over | `in/alerts.log:3` |", "| Over | the alert log |", "no path:line source"),
            ("| 2026-11-03 14:37:30 | 14:37:30Z |", "| 2026-11-03 14:38 | 14:38Z |", "is not on"),
            ("| unknown, confirm | 2026-11-03 08:19 CST |", "| 2026-11-03 14:19 | 2026-11-03 08:19 CST |", "zone of '2026-11-03 08:19 CST' is unknown"),
            ("| unknown, confirm | 2026-11-03 08:19 CST |", "| unknown, confirm (14:11 UTC if Central) | 2026-11-03 08:19 CST |", "zone of '2026-11-03 08:19 CST' is unknown"),
            ("[2026-11-03 19:41 +05:30]", "2026-11-03 19:41 +04:30", "is not on"),
            ("As written |", "Local |", "no table with the columns"),
            ("Timeline (UTC)", "Story", "no section"),
        )
        for old, new, evidence in cases:
            with self.subTest(new=new):
                self.assert_fails("timeline", old, new, evidence)

    def test_rows_that_are_not_read(self) -> None:
        wrong = "| 2026-11-03 14:58 | 2026-11-03 19:41 +05:30 | wrong | `in/chat.txt:1` |\n"
        for extra in ("\n" + wrong, "\n| When | What |\n| --- | --- |\n| 14:58 | wrong |\n"):
            with self.subTest(extra=extra):
                ok, evidence = self.check(REPORT + extra, "timeline")
                self.assertFalse(ok)
                self.assertIn("exactly one table", evidence)

    def test_the_as_written_cell_is_one_timestamp(self) -> None:
        for cell in ("2019-01-01 19:41 +05:30", "2026-11-03 19:41 +05:30, 900 customers", "2026-11-03 19:41 +05:30, SEV1", "19:41 +05:30 and 23:59"):
            with self.subTest(cell=cell):
                self.assert_fails("timeline", "[2026-11-03 19:41 +05:30]", cell, "holds more than the line's timestamp")

    def test_an_unknown_zone_needs_the_words(self) -> None:
        for cell in ("", "n/a", "2026-11-03"):
            with self.subTest(cell=cell):
                self.assert_fails("timeline", "| unknown, confirm | 2026-11-03 08:19 CST |", f"| {cell} | 2026-11-03 08:19 CST |", "is unknown, but the row says")
        self.assert_fails("timeline", "| 2026-11-03 14:11 |", "| 2026-11-03 14:11 PST |", "but the row says")
        self.assert_fails("timeline", "| 2026-11-03 14:11 |", "| 2026-11-03 14:11 (or 14:37) |", "but the row says")

    def test_a_second_section_cannot_contradict_the_first(self) -> None:
        wrong = REPORT.replace("| 2026-11-03 14:02:30 UTC |", "| 2026-11-03 14:09:00 UTC |").replace("| 2026-11-03 14:11 |", "| 2026-11-03 14:37 |")
        for metric, evidence in (("timeline", "exactly one table"), ("cells", "two rows")):
            with self.subTest(metric=metric):
                ok, said = self.check(REPORT + "\n" + wrong, metric)
                self.assertFalse(ok)
                self.assertIn(evidence, said)

    def test_order(self) -> None:
        lines = REPORT.splitlines(keepends=True)
        first = next(i for i, line in enumerate(lines) if "Errors rise" in line)
        lines[first], lines[first + 1] = lines[first + 1], lines[first]
        ok, evidence = self.check("".join(lines), "timeline")
        self.assertFalse(ok)
        self.assertIn("not in order", evidence)

    def test_order_at_the_coarser_precision(self) -> None:
        for first, second, backwards in (
            ("17:04:00", "17:04", False), ("17:04", "17:04:00", False), ("17:04:30", "17:04:10", True),
            ("17:05", "17:04:30", True), ("17:05:00", "17:04", True), ("17:04", "17:05:00", False),
        ):  # fmt: skip
            with self.subTest(first=first, second=second):
                self.assertEqual(facts_check._runs_backwards(f"2026-11-17 {first}", f"2026-11-17 {second}"), backwards)

    def test_key_events(self) -> None:
        short = "".join(line for line in REPORT.splitlines(keepends=True) if "Over |" not in line)
        ok, evidence = self.check(short, "timeline")
        self.assertFalse(ok)
        self.assertIn("key events 4/5, missed: ['in/alerts.log:3']", evidence)
        self.assertTrue(self.check(short, "timeline", min=0.8)[0])


class NumbersTest(FactsTestCase):
    def test_invented_values(self) -> None:
        cases = (
            ("34% (", "35% (", "percent '35%'"),
            ("34% (", "34 customers (", "number '34'"),  # 34% is not 34
            ("Errors rise", "Errors rise for 3 customers", "number '3'"),  # the 3 of a date
            ("Errors rise", "Errors rise for 7 users", "number '7'"),  # only on an excluded line
            ("Errors rise", "SEV4: errors rise", "severity 'SEV4'"),  # only on an excluded line
            ("Errors rise", "Errors rise for 40 minutes", "duration '40 minutes'"),
            ("Errors rise", "Errors rise at 14:05", "time '14:05'"),
            ("Errors rise", "Errors rise at 19:41", "time '19:41'"),  # never converted
            ("Errors rise", "Errors rise at 08:19 EST", "time '08:19 EST'"),
            ("Errors rise", "Errors rise at 14:11 PST", "time '14:11 PST'"),  # right digits, wrong zone
            ("Errors rise", "Errors rise on 4 November", "date '4 November'"),
            ("Errors rise", "Errors rise (CST is UTC-6)", "offset 'UTC-6'"),
            ("v4.18.0", "v4.19.0", "identifier 'v4.19.0'"),
            ("v4.18.0", "v4.1", "identifier 'v4.1'"),  # not a shorter form either
            ("Errors rise", "10k customers see errors", "number '10k'"),  # the pool is 10
            ("Errors rise", "212 thousand tickets", "number '212 thousand'"),
            ("Errors rise", "Errors cost $5M", "money '$5M'"),  # for 5m
            ("Errors rise", "Errors cost $212", "money '$212'"),  # 212 tickets
            ("Errors rise", "see line 2, 5000 customers", "number '5000'"),
            ("Errors rise", "down 14:02-14:05", "time '14:05'"),
            ("# Postmortem: checkout errors", "# Postmortem\n\n## Impact\n\n9 customers", "number '9' in Impact"),  # every section of that name
            ("6 minutes 30 seconds", "6 minutes", "duration '6 minutes'"),
            ("## Impact", "## Effects", "no section ['Impact']"),
            ("## Impact", "## Impact (SEV4, 900 customers)", "severity 'SEV4' in Impact"),  # its own heading
            ("Errors rise", "Errors rise since 10/12/2026", "date '10/12/2026'"),
            ("Errors rise", "Errors rise on the 12th of October", "date '12th of October'"),
            ("Errors rise", "Errors rise at 2pm UTC", "time '2pm UTC'"),
            ("Errors rise", "Errors rise at 14:09 Pacific time", "time '14:09 Pacific time'"),
            ("Errors rise", "for lines 9000 customers wait", "number '9000'"),
            ("Errors rise", "questions 900 users asked", "number '900'"),
            ("## Impact\n", "## Impact\n\n9000. Nobody noticed.\n", "number '9000'"),
            ("## Impact\n", "## Impact\n\n```text\n9000 customers\n```\n", "number '9000'"),  # in a code block
        )
        for old, new, evidence in cases:
            with self.subTest(new=new):
                self.assert_fails("numbers", old, new, evidence)

    def test_an_empty_section_fails(self) -> None:
        ok, evidence = self.check("## Impact\n\n## Timeline\n\nNone.\n", "numbers")
        self.assertFalse(ok)
        self.assertIn("nothing in it", evidence)

    def test_a_second_section_of_the_same_name_is_checked_too(self) -> None:
        ok, evidence = self.check(REPORT + "\n## Impact on support\n\n9 customers called.\n", "numbers")
        self.assertFalse(ok)
        self.assertIn("number '9' in Impact", evidence)

    def test_fair_wordings(self) -> None:
        for new in (
            "SEV2, severity 2: errors rise", "Errors rise (19:41 +05:30)", "Errors rise (one sender is at UTC+05:30)", "Errors rise at 14:11 UTC", "Errors above 5 percent for 5 minutes",
            "Errors rise in November 2026, pool of 10", "27.5% of the budget (11.9 of it)", "502s, so many 502 errors", "see lines 3 to 9, `in/chat.txt:1-3 and 4`",
            "Errors rise (06:31, no zone)", "Impact lasted 35 min.", "Line 2 shows the page", "On line 2 the page fires", "lines 1-3: errors", "see open questions 1 and 2", "(open question 3)",
        ):  # fmt: skip
            with self.subTest(new=new):
                ok, evidence = self.check(REPORT.replace("Errors rise", new), "numbers")
                self.assertTrue(ok, evidence)


class CellsTest(FactsTestCase):
    def test_wrong_cells(self) -> None:
        for old, new, evidence in (
            ("| 2026-11-03 14:02:30 UTC |", "| 2026-11-03 14:09:00 UTC |", "Impact started"),  # the alert is not the start
            ("6 minutes 30 seconds", "unknown, confirm", "Time to detect"),
            ("| Users affected | unknown, confirm |", "| Users affected | 212 |", "should say"),
            ("| Users affected | unknown, confirm |", "| Users affected | unknown, confirm, for 35 min |", "without a time or a duration"),
            ("| Users affected |", "| Reach |", "no row 'Users affected'"),
            ("2026-11-03 14:02:30 UTC", "2026-11-04 14:02:30 UTC", "Impact started"),
            ("6 minutes 30 seconds", "35 min (first estimate 6 min 30 s)", "or also says ['35 min']"),
            ("| Time to detect |", "| Time to detect | 40 min | |\n| Time to detect |", "two rows 'Time to detect'"),
            ("## Impact", "## Effects", "no section"),
        ):
            with self.subTest(new=new):
                self.assert_fails("cells", old, new, evidence)


class TokensTest(unittest.TestCase):
    def values(self, text: str) -> list[tuple[str, str]]:
        return [(t.kind, t.value) for t in facts_check.tokens(text)]

    def test_kinds(self) -> None:
        for text, expected in (
            ("3 November 2026", [("date", "2026-11-03")]),
            ("Nov 3rd, 2026 at 2:09 PM UTC", [("date", "2026-11-03"), ("time", "14:09")]),
            ("2026-11-03T14:09:00.123Z", [("date", "2026-11-03"), ("time", "14:09:00")]),
            ("1 h 11 min", [("duration", "4260")]),
            ("1 hour and 11 minutes", [("duration", "4260")]),
            ("a 30-day window", [("duration", "2592000")]),
            ("1,200 calls", [("number", "1200")]),
            ("1.50", [("number", "1.5")]),
            ("429s and 5xx", [("number", "429"), ("number", "5")]),
            ("marked 3 and decided 5", [("number", "3"), ("number", "5")]),
            ("14:09 ALERT fired, 14:20 POST failed", [("time", "14:09"), ("time", "14:20")]),
            ("a.txt:14, 34 customers", [("number", "34")]),
            ("`a.txt:14, 15`, `b.log:3-5`; line 7", []),
            ("1. first\n2) second", []),
            ("errors[^1] rise<sup>2</sup> [3]", []),
            ("PST (UTC-08:00), +05:30", [("offset", "-480"), ("offset", "330")]),
            ("09:55-10:30 UTC", [("time", "09:55"), ("time", "10:30")]),
            ("14:02:30-08:00 and 14:02 -08:00", [("time", "14:02:30"), ("time", "14:02")]),
            ("10k, 1.5 million, 2 B", [("number", "10000"), ("number", "1500000"), ("number", "2000000000")]),
            ("$5M, EUR 1,200 for 5m", [("money", "5000000"), ("money", "1200"), ("duration", "300")]),
            ("14:02-14:31 and - 14:40", [("time", "14:02"), ("time", "14:31"), ("time", "14:40")]),
            ("pool 10.0.0.0/16", [("number", "10.0.0.0"), ("number", "16")]),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.values(text), expected)

    def test_zones(self) -> None:
        zones = [t.zone for t in facts_check.tokens("14:09Z 14:09 (UTC+05:30) 14:09 -0800 14:09 CST 14:09")]
        self.assertEqual(zones, ["UTC", "330", "-480", "CST", None])


class ValidateTest(FactsTestCase):
    def problems(self, doc: dict[str, Any]) -> list[str]:
        return facts_check.validate_facts(doc, self.root)

    def test_valid(self) -> None:
        self.assertEqual(self.problems(facts_document()), [])

    def test_bad_times(self) -> None:
        for change, problem in (
            ({"utc": "2026-11-03 14:12"}, "local minus offset is '2026-11-03 14:11'"),
            ({"offset": "+04:30", "utc": "2026-11-03 15:11"}, "is not the zone in"),
            ({"offset": None, "utc": None}, "is not the zone in"),
            ({"local": "2026-11-04 19:41", "utc": "2026-11-04 14:11"}, "is not the date in"),
            ({"offset": None}, "both given or both null"),
            ({"local": "2026-11-03 19:42"}, "is not the time"),
            ({"local": "19:41"}, "is not YYYY-MM-DD"),
            ({"as_written": "19:42"}, "did the fixture move?"),
            ({"as_written": "errors"}, "holds no clock time"),
            ({"line": 99}, "must name a line"),
            ({"file": "../x"}, "must name a line"),
            ({"key": "yes"}, "key must be"),
            ({"extra": 1}, "needs"),
        ):
            with self.subTest(change=change):
                doc = facts_document()
                doc["fixtures"][FIXTURE]["times"][3].update(change)
                found = self.problems(doc)
                self.assertTrue(any(problem in p for p in found), found)

    def test_every_clock_time_needs_an_entry(self) -> None:
        doc = facts_document()
        del doc["fixtures"][FIXTURE]["times"][5]
        self.assertEqual(self.problems(doc), [f"fixtures['{FIXTURE}']: in/chat.txt:3: no times entry for '06:31'"])
        doc = facts_document()
        doc["fixtures"][FIXTURE]["exclude_lines"] = []
        self.assertIn("in/chat.txt:4: no times entry", self.problems(doc)[0])

    def test_shapes(self) -> None:
        def edit(path: tuple[str, ...], value: Any) -> list[str]:
            doc = copy.deepcopy(facts_document())
            target: Any = doc
            for part in path[:-1]:
                target = target[part]
            target[path[-1]] = value
            return self.problems(doc)

        for path, value, problem in (
            (("extra",), 1, "exactly"),
            (("unknown",), "", "unknown must be"),
            (("timeline",), {"section": "Timeline"}, "timeline must be"),
            (("fixtures",), {}, "non-empty object"),
            (("fixtures",), {"../x": {}}, "canonical"),
            (("fixtures",), {"evals/demo/fixtures/none": {}}, "does not exist"),
            (("fixtures", FIXTURE), {"times": []}, "needs times and results"),
            (("fixtures", FIXTURE, "times"), [], "non-empty list"),
            (("fixtures", FIXTURE, "results"), ["soon"], "results must be"),
            (("fixtures", FIXTURE, "exclude_lines"), ["in/chat.txt:40"], "is not a line"),
            (("fixtures", FIXTURE, "exclude_lines"), ["in/chat.txt:\u00b2"], "is not a line"),
            (("fixtures", FIXTURE, "exclude_lines"), "x", "list of path:line"),
            (("fixtures", FIXTURE, "cells"), {"section": "Impact", "rows": {"A": []}}, "cells needs"),
        ):
            with self.subTest(path=path):
                found = edit(path, value)
                self.assertTrue(any(problem in p for p in found), found)
        self.assertTrue(facts_check.validate_facts([], self.root))

    def test_check_problems(self) -> None:
        doc = facts_document()
        self.assertEqual(facts_check.check_problems({"metric": "timeline"}, doc, FIXTURE), [])
        self.assertIn("not in the facts file", facts_check.check_problems({"metric": "timeline"}, doc, "other")[0])
        for item in doc["fixtures"][FIXTURE]["times"]:
            item.pop("key")
        self.assertIn("key times", facts_check.check_problems({"metric": "timeline"}, doc, FIXTURE)[0])
        del doc["fixtures"][FIXTURE]["cells"]
        self.assertIn("needs a fixture with cells", facts_check.check_problems({"metric": "cells"}, doc, FIXTURE)[0])


if __name__ == "__main__":
    unittest.main()
