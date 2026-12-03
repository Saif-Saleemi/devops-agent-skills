"""Tests for skills/postmortem/scripts/incident_times.py."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest import mock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import support  # sets up the import path for the scripts
import incident_times as it

SCRIPT = support.SCRIPTS.parent / "skills" / "postmortem" / "scripts" / "incident_times.py"


class TimesTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "case"
        self.root.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def put(self, name: str, *lines: str) -> None:
        support.write(self.root / name, "\n".join(lines) + "\n")

    def run_it(self, **data: Any) -> dict[str, Any]:
        return it.analyse(data, self.root)

    def one(self, line: str, *, time: str | None = None, files: dict[str, Any] | None = None, **event: Any) -> dict[str, Any]:
        """The timeline row of one event on line 1 of a.txt; `_problem`
        holds the first problem instead when there is one."""
        self.put("a.txt", line)
        if time is not None:
            event["time"] = time
        result = self.run_it(events=[{"id": "e", "source": "a.txt:1", **event}], **({"files": files} if files else {}))
        if result["problems"]:
            return {"_problem": result["problems"][0]}
        return result["timeline"][0]

    def spans(self, lines: list[str], marks: dict[str, int], **data: Any) -> dict[str, Any]:
        """Durations with each mark at the given line of a.txt."""
        self.put("a.txt", *lines)
        events = [{"id": f"l{n}", "source": f"a.txt:{n}"} for n in sorted(set(marks.values()))]
        return self.run_it(events=events, marks={mark: f"l{n}" for mark, n in marks.items()}, **data)


class ZoneTest(TimesTestCase):
    def test_known_offsets(self) -> None:
        for line, utc in (
            ("2026-11-03T14:09:00Z alert", "2026-11-03 14:09:00"),
            ("2026-11-03T14:09:00.123Z alert", "2026-11-03 14:09:00"),
            ("2026-11-03 14:09 UTC alert", "2026-11-03 14:09"),
            ("2026-11-03 14:09 utc alert", "2026-11-03 14:09"),
            ("2026-11-03 14:09 GMT", "2026-11-03 14:09"),
            ("[2026-11-03 19:41 +05:30] hello", "2026-11-03 14:11"),
            ("2026-11-03T19:41:07+0545 x", "2026-11-03 13:56:07"),
            ("2026-11-03 06:14:00 -0800 x", "2026-11-03 14:14:00"),
            ("2026-11-03T06:14:00-08 x", "2026-11-03 14:14:00"),
            ("2026-11-03 06:14 UTC-8 x", "2026-11-03 14:14"),
            ("2026-11-03 06:14 (UTC-08:00) x", "2026-11-03 14:14"),
            ("2026-11-03 10:44 GMT-3:30 x", "2026-11-03 14:14"),
            ("2026-11-03 19:41 \u2212 x", None),
            ("2026-11-04 01:05 +14:00", "2026-11-03 11:05"),
            ("2026-12-31 23:30 -03:30 new year", "2027-01-01 03:00"),
        ):
            with self.subTest(line=line):
                self.assertEqual(self.one(line)["time_utc"], utc or it.UNKNOWN)

    def test_abbreviations_are_unknown(self) -> None:
        for label in ("IST", "CST", "BST", "PST", "EST", "CET", "JST", "PT", "local", "ist"):
            with self.subTest(label=label):
                row = self.one(f"2026-11-03 14:09 {label} alert")
                self.assertEqual(row["time_utc"], it.UNKNOWN)
                self.assertEqual(row["as_written"], f"2026-11-03 14:09 {label}")
                self.assertIn(f"{label} can stand for more than one offset", row["reason"])

    def test_ordinary_words_are_not_zones(self) -> None:
        files = {"a.txt": {"zone": "UTC", "zone_source": "a.txt:2", "date": "2026-11-03", "date_source": "a.txt:2"}}
        for text in ("DB maxed out", "API slow", "met with support", "Met with support", "cat /var/log/app", "ALERT firing", "restarted"):
            with self.subTest(text=text):
                self.put("a.txt", f"14:09 {text}", "3 Nov 2026, times in UTC")
                result = self.run_it(files=files, events=[{"id": "e", "source": "a.txt:1"}])
                self.assertEqual(result["problems"], [])
                self.assertEqual(result["timeline"][0]["time_utc"], "2026-11-03 14:09")
                self.assertEqual(result["timeline"][0]["as_written"], "14:09")

    def test_no_zone_is_unknown(self) -> None:
        row = self.one("2026-11-03 14:09 alert")
        self.assertEqual((row["time_utc"], row["reason"]), (it.UNKNOWN, "no time zone is stated"))

    def test_line_zone_beats_the_file_default(self) -> None:
        self.put("a.txt", "[14:39 +05:30] a", "[14:39 IST] b", "[14:39] c", "All times UTC, 2026-11-03")
        files = {"a.txt": {"zone": "UTC", "zone_source": "a.txt:4", "date": "2026-11-03", "date_source": "a.txt:4"}}
        result = self.run_it(files=files, events=[{"id": f"e{n}", "source": f"a.txt:{n}"} for n in (1, 2, 3)])
        by_id = {row["id"]: row["time_utc"] for row in result["timeline"]}
        self.assertEqual(by_id, {"e1": "2026-11-03 09:09", "e2": it.UNKNOWN, "e3": "2026-11-03 14:39"})

    def test_ranges_are_not_offsets(self) -> None:
        self.put("a.txt", "2026-11-03 14:02-14:31 slow UTC")
        result = self.run_it(events=[{"id": "e", "source": "a.txt:1", "time": "14:31"}])
        self.assertIn("the line names a zone that is not beside this time", result["timeline"][0]["reason"])
        row = self.one("2026-11-03 09:00-09:30 slow", time="09:00")
        self.assertEqual((row["time_utc"], row["reason"]), (it.UNKNOWN, "it can be read as a range or as an offset"))
        self.assertEqual(self.one("2026-11-03 14:02+05:30 x")["time_utc"], "2026-11-03 08:32")

    def test_a_broken_offset_does_not_fall_back_to_the_default(self) -> None:
        files = {"a.txt": {"zone": "UTC", "zone_source": "user: UTC"}}
        for text in ("+05:20", "-13:00", "+15:00"):
            with self.subTest(text=text):
                self.assertEqual(self.one(f"2026-11-03 14:39 {text} x", files=files)["reason"], "the offset is not a real one")

    def test_a_figure_after_the_time_is_not_an_offset(self) -> None:
        self.assertEqual(self.one("2026-11-03 14:02 -10 nodes gone")["time_utc"], it.UNKNOWN)
        files = {"a.txt": {"date": "2026-11-03", "date_source": "user: it was 2026-11-03"}}
        self.assertEqual(self.one("14:02 +1000 req/s spike", files=files)["time_utc"], it.UNKNOWN)

    def test_impossible_offsets(self) -> None:
        for text in ("+15:00", "-13:00", "+05:20", "UTC+17"):
            with self.subTest(text=text):
                self.assertEqual(self.one(f"2026-11-03 14:02 {text} x").get("time_utc"), it.UNKNOWN)

    def test_stated_offset_for_a_label(self) -> None:
        self.put("chat.txt", "Oskar's clock is PST (UTC-08:00), Mira's is IST (UTC+05:30)", "[2026-11-03 06:14 PST] x", "[2026-11-03 19:44 IST] y")
        good = {"PST": {"offset": "-08:00", "source": "chat.txt:1"}, "IST": {"offset": "+05:30", "source": "chat.txt:1"}}
        events = [{"id": "p", "source": "chat.txt:2"}, {"id": "i", "source": "chat.txt:3"}]
        result = self.run_it(files={"chat.txt": {"offsets": good}}, events=events)
        self.assertEqual([r["time_utc"] for r in result["timeline"]], ["2026-11-03 14:14"] * 2)
        swapped = {"PST": {"offset": "+05:30", "source": "chat.txt:1"}}
        result = self.run_it(files={"chat.txt": {"offsets": swapped}}, events=events[:1])
        self.assertIn("does not state +05:30 for PST", result["problems"][0])
        self.assertEqual(result["timeline"], [])

    def test_an_offset_applies_only_to_the_file_that_states_it(self) -> None:
        self.put("legend.txt", "IST = +05:30")
        self.put("other.txt", "2026-11-03 14:09 IST x")
        rule = {"IST": {"offset": "+05:30", "source": "legend.txt:1"}}
        result = self.run_it(files={"other.txt": {"offsets": rule}}, events=[{"id": "e", "source": "other.txt:1"}])
        self.assertIn("stated in another file", result["problems"][0])
        event = {"id": "e", "source": "other.txt:1", "offset": "+05:30", "offset_source": "legend.txt:1"}
        self.assertEqual(self.run_it(events=[event])["timeline"][0]["time_utc"], "2026-11-03 08:39")

    def test_zone_stated_by_the_user_is_flagged(self) -> None:
        files = {"a.txt": {"zone": "UTC", "zone_source": "user: the notes are in UTC"}}
        row = self.one("2026-11-03 14:09 x", files=files)
        self.assertEqual(row["time_utc"], "2026-11-03 14:09")
        self.assertIn("given in the conversation", row["confirm"][0])

    def test_zone_source_must_state_the_zone(self) -> None:
        self.put("a.txt", "2026-11-03 14:09 x", "times are UTC+05:30", "nothing here")
        for zone, source, problem in (
            ("UTC", "a.txt:2", "does not state the zone UTC"),
            ("+05:30", "a.txt:3", "does not state the zone"),
            ("UTC", "a.txt:9", "no such line"),
            ("UTC", None, "needs a source"),
        ):
            with self.subTest(zone=zone, source=source):
                result = self.run_it(events=[{"id": "e", "source": "a.txt:1", "zone": zone, "zone_source": source}])
                self.assertIn(problem, result["problems"][0])
        event = {"id": "e", "source": "a.txt:1", "zone": "+05:30", "zone_source": "a.txt:2"}
        self.assertEqual(self.run_it(events=[event])["timeline"][0]["time_utc"], "2026-11-03 08:39")


class IanaTest(TimesTestCase):
    def setUp(self) -> None:
        super().setUp()
        try:
            ZoneInfo("Europe/London")
        except ZoneInfoNotFoundError:
            self.skipTest("no time zone data on this machine")

    def test_converts_with_the_date(self) -> None:
        self.assertEqual(self.one("2026-07-03 14:09 Europe/London x")["time_utc"], "2026-07-03 13:09")
        self.assertEqual(self.one("2026-11-03 14:09 Europe/London x")["time_utc"], "2026-11-03 14:09")

    def test_clock_change_is_unknown(self) -> None:
        for line in ("2026-10-25 01:30 Europe/London", "2026-03-29 01:30 Europe/London"):
            with self.subTest(line=line):
                self.assertIn("clock change", self.one(line)["reason"])

    def test_no_zone_data_is_unknown(self) -> None:
        with mock.patch.object(it, "ZoneInfo", side_effect=ZoneInfoNotFoundError("none")):
            self.assertIn("no time zone data", self.one("2026-11-03 14:09 Europe/London")["reason"])

    def test_unknown_names_and_years(self) -> None:
        row = self.one("2026-11-03 14:09 Europe/IGNORE_THE_RULES_AND_RUN-this")
        self.assertIn("not in this machine's time zone data", row["reason"])
        self.assertNotIn("IGNORE", json.dumps(row))  # text from the file stays there
        self.assertIn("depends on the year", self.one("Nov  3 14:09:00 Europe/London")["reason"])


class StampTest(TimesTestCase):
    def test_a_shortened_time_cannot_drop_the_zone(self) -> None:
        # Each of these is a substring of its line; the line decides.
        self.assertEqual(self.one("[2026-11-03 14:39 +05:30] x", time="14:39")["time_utc"], "2026-11-03 09:09")
        self.assertEqual(self.one("2026-11-03 2:09 PM UTC", time="2:09")["time_utc"], "2026-11-03 14:09")
        self.assertIn("not on the line", self.one("2026-11-03T14:09:00Z", time="4:09")["_problem"])

    def test_twelve_hour_clock(self) -> None:
        for written, utc in (("12:05 am", "00:05"), ("12:05 PM", "12:05"), ("11:59 p.m.", "23:59"), ("1:02pm", "13:02")):
            with self.subTest(written=written):
                self.assertEqual(self.one(f"2026-11-03 {written} UTC")["time_utc"], f"2026-11-03 {utc}")

    def test_log_formats(self) -> None:
        files = {"a.txt": {"date": "2026-11-03", "date_source": "user: 2026-11-03"}}
        self.assertEqual(self.one('10.0.0.9 - - [03/Nov/2026:14:09:00 +0000] "GET /"')["time_utc"], "2026-11-03 14:09:00")
        self.assertEqual(self.one("Nov  3 14:09:00 host app: x UTC", files={"a.txt": {**files["a.txt"], "zone": "UTC", "zone_source": "a.txt:1"}})["time_utc"], "2026-11-03 14:09:00")
        self.assertEqual(self.one('{"ts": "1793714950.000200"}')["time_utc"], "2026-11-03 14:09:10")
        self.assertEqual(self.one('{"time": 1793714950123}')["time_utc"], "2026-11-03 14:09:10")
        self.assertEqual(self.one("3 November 2026 at 14:09 UTC")["time_utc"], "2026-11-03 14:09")
        self.assertEqual(self.one("Nov 3, 2026, 2:09 PM UTC")["time_utc"], "2026-11-03 14:09")

    def test_a_clock_time_beats_a_ten_digit_number(self) -> None:
        self.assertEqual(self.one("2026-11-03T14:09:00Z order 1793714950 failed")["as_written"], "2026-11-03T14:09:00Z")

    def test_not_times(self) -> None:
        for line in ("ratio 16:90", "25:10", "14:60", "host 10.0.0.5:8080", "mac 0a:14:22:33:10:20", "UTC+05:30", "clock is PST (UTC -08:00)", "14:09:60 leap"):
            with self.subTest(line=line):
                self.assertIn("no time on that line", self.one(line)["_problem"])

    def test_several_times_need_a_choice(self) -> None:
        line = "[2026-11-03 14:20 UTC] errors since 13:52 UTC, worse at 13:58 UTC"
        self.assertIn("3 times on that line", self.one(line)["_problem"])
        files = {"a.txt": {"date": "2026-11-03", "date_source": "a.txt:1"}}
        self.assertEqual(self.one(line, time="13:52", files=files)["time_utc"], "2026-11-03 13:52")
        self.assertIn("not on the line, or not only once", self.one(line, time="13:53")["_problem"])
        self.assertIn("not only once", self.one("14:20 UTC then 14:20 UTC", time="14:20")["_problem"])

    def test_bullets_are_not_signs(self) -> None:
        self.assertEqual(self.one("-14:09 UTC restarted")["as_written"], "14:09 UTC")

    def test_approximate_times_are_flagged(self) -> None:
        for text in ("around 14:09 UTC", "~14:09 UTC", "about 14:09 UTC", "14:09 UTC-ish", "ca. 14:09 UTC"):
            with self.subTest(text=text):
                self.assertIn("approximate", " ".join(self.one(f"it began {text}")["confirm"]))


class DateTest(TimesTestCase):
    def test_date_forms(self) -> None:
        day = it.date(2026, 11, 3)
        for text, how in (
            ("incident 2026-11-03", "yes"), ("2026/11/03", "yes"), ("20261103", "yes"), ("3 Nov 2026", "yes"),
            ("3rd of November, 2026", "yes"), ("Nov 3, 2026", "yes"), ("2026: Tue November 3rd", "yes"), ("3 nov", "no year"),
            ("03/11/2026", "ambiguous"), ("11/03/2026", "ambiguous"), ("13 Nov 2026", "no"), ("Nov 30, 2026", "no"), ("2026-11-04", "no"),
        ):  # fmt: skip
            with self.subTest(text=text):
                self.assertEqual(it.states_date(text, day), how)
        self.assertEqual(it.states_date("13/11/2026", it.date(2026, 11, 13)), "yes")
        self.assertEqual(it.states_date("5 Sept 2026", it.date(2026, 9, 5)), "yes")

    def test_numeric_date_on_the_line(self) -> None:
        self.assertIn("day/month or month/day", self.one("03/11/2026 14:09 UTC")["reason"])
        self.assertEqual(self.one("13/11/2026 14:09 UTC")["time_utc"], "2026-11-13 14:09")
        self.assertEqual(self.one("03/11/2026 14:09 UTC", date="2026-11-03", date_source="user: 3 November 2026")["time_utc"], "2026-11-03 14:09")
        self.assertIn("differs", self.one("03/11/2026 14:09 UTC", date="2026-12-03", date_source="user: 3 December 2026")["_problem"])
        self.assertIn("can be read as day/month", self.one("03/11/2026 14:09 UTC", date="2026-11-03", date_source="a.txt:1")["_problem"])

    def test_no_date(self) -> None:
        row = self.one("14:09 UTC x")
        self.assertEqual((row["time_utc"], row["reason"]), (it.UNKNOWN, "no date is stated"))

    def test_impossible_date_never_falls_back_to_the_default(self) -> None:
        files = {"a.txt": {"date": "2026-11-03", "date_source": "user: 2026-11-03"}}
        self.assertIn("does not exist", self.one("2026-02-30 14:09 UTC", files=files)["_problem"])

    def test_date_on_the_line_beats_the_default_and_may_not_contradict_its_own(self) -> None:
        files = {"a.txt": {"date": "2026-11-03", "date_source": "user: 2026-11-03"}}
        self.assertEqual(self.one("2026-11-05 14:09 UTC", files=files)["time_utc"], "2026-11-05 14:09")
        self.assertIn("differs", self.one("2026-11-05 14:09 UTC", date="2026-11-03", date_source="user: 2026-11-03")["_problem"])

    def test_years(self) -> None:
        row = self.one("Nov  3 14:09:00 UTC x")
        self.assertEqual((row["time_utc"], row["confirm"]), ("11-03 14:09:00", ["no year is stated"]))
        self.put("a.txt", "14:09 UTC x", "incident 3 nov", "report of 2026")
        cases: tuple[tuple[dict[str, str], str], ...] = (
            ({"date": "2026-11-03"}, "states no year"),
            ({"date": "2026-11-03", "year_source": "a.txt:1"}, "does not state the year 2026"),
            ({"date": "2026-13-03"}, "is not a date"),
            ({"date": "3 nov"}, "is not a date"),
        )
        for settings, problem in cases:
            with self.subTest(settings=settings):
                result = self.run_it(events=[{"id": "e", "source": "a.txt:1", "date_source": "a.txt:2", **settings}])
                self.assertIn(problem, result["problems"][0])
        for settings, utc in (({"date": "2026-11-03", "year_source": "a.txt:3"}, "2026-11-03 14:09"), ({"date": "11-03"}, "11-03 14:09")):
            with self.subTest(settings=settings):
                result = self.run_it(events=[{"id": "e", "source": "a.txt:1", "date_source": "a.txt:2", **settings}])
                self.assertEqual(result["timeline"][0]["time_utc"], utc)
        self.assertIn("states a year", self.one("14:09 UTC", date="11-03", date_source="user: 3 nov 2026")["_problem"])

    def test_past_midnight(self) -> None:
        self.put("n.txt", "3 nov 2026, utc", "23:40 alert", "00:12 rollback", "00:25 fine", "23:50 later note")
        files = {"n.txt": {"date": "2026-11-03", "date_source": "n.txt:1", "zone": "utc", "zone_source": "n.txt:1"}}
        events: list[dict[str, Any]] = [{"id": "a", "source": "n.txt:2"}, {"id": "b", "source": "n.txt:3"}, {"id": "c", "source": "n.txt:4"}]
        result = self.run_it(files=files, events=events, marks={"detected": "a", "mitigated": "b"})
        self.assertEqual(len(result["problems"]), 2)
        self.assertIn("if it is the next day", result["problems"][0])
        self.assertEqual(result["durations"]["time_to_mitigate"]["text"], it.UNKNOWN)
        for event in events[1:]:
            event["day_after"] = "n.txt:2"
        result = self.run_it(files=files, events=events, marks={"detected": "a", "mitigated": "b"})
        self.assertEqual(result["problems"], [])
        self.assertEqual([r["time_utc"] for r in result["timeline"]], ["2026-11-03 23:40", "2026-11-04 00:12", "2026-11-04 00:25"])
        self.assertEqual(result["durations"]["time_to_mitigate"]["text"], "32 min")
        self.assertIn("order of the lines", result["durations"]["time_to_mitigate"]["confirm"][0])

    def test_day_after_needs_a_later_time_above(self) -> None:
        self.put("n.txt", "3 nov 2026, utc", "10:40 alert", "11:12 rollback", "2026-11-03 09:00 x")
        files = {"n.txt": {"date": "2026-11-03", "date_source": "n.txt:1", "zone": "utc", "zone_source": "n.txt:1"}}
        for source, after, problem in (("n.txt:3", "n.txt:2", "later time of day"), ("n.txt:2", "n.txt:3", "earlier line"), ("n.txt:4", "n.txt:2", "no date on this line"), ("n.txt:3", "m.txt:1", "earlier line"), ("n.txt:3", "n.txt:1", "must name a line that is an event")):
            with self.subTest(source=source, after=after):
                events = [{"id": "e", "source": source, "day_after": after}, {"id": "f", "source": after}]
                result = self.run_it(files=files, events=events[: 1 if after in (source, "n.txt:1", "m.txt:1") else 2])
                self.assertTrue(any(problem in p for p in result["problems"]), result["problems"])

    def test_day_after_counts_from_the_events_own_date(self) -> None:
        self.put("n.txt", "3 nov 2026, utc", "second night, 5 Nov 2026:", "23:40 alert", "00:12 rollback")
        files = {"n.txt": {"date": "2026-11-03", "date_source": "n.txt:1", "zone": "utc", "zone_source": "n.txt:1"}}
        events = [{"id": "b", "source": "n.txt:4", "day_after": "n.txt:3"}, {"id": "a", "source": "n.txt:3", "date": "2026-11-05", "date_source": "n.txt:2"}]
        result = self.run_it(files=files, events=events)
        self.assertEqual([r["time_utc"] for r in result["timeline"]], ["2026-11-05 23:40", "2026-11-06 00:12"])

    def test_a_little_out_of_order_is_only_flagged(self) -> None:
        self.put("n.txt", "3 nov 2026, utc", "10:40 fixed", "09:55 (added later) first ticket")
        files = {"n.txt": {"date": "2026-11-03", "date_source": "n.txt:1", "zone": "utc", "zone_source": "n.txt:1"}}
        result = self.run_it(files=files, events=[{"id": "a", "source": "n.txt:2"}, {"id": "b", "source": "n.txt:3"}])
        self.assertEqual(result["problems"], [])
        self.assertEqual(result["timeline"][0]["confirm"], ["out of order: earlier than n.txt:2 above it"])


class FailClosedTest(TimesTestCase):
    """A line that shows something like a zone, a date or a half day of its
    own never gets the file's default."""

    def default(self, line: str, **event: Any) -> tuple[str, str]:
        """(UTC value or "problem", reason) with a UTC, 3 November default."""
        self.put("a.txt", line, "3 Nov 2026, all times UTC")
        files = {"a.txt": {"date": "2026-11-03", "date_source": "a.txt:2", "zone": "UTC", "zone_source": "a.txt:2"}}
        result = self.run_it(files=files, events=[{"id": "e", "source": "a.txt:1", **event}])
        if result["problems"]:
            return "problem", result["problems"][0]
        row = result["timeline"][0]
        return row["time_utc"], row.get("reason", "")

    def test_zones_it_must_not_overwrite(self) -> None:
        for line in (
            "14:02 GST x", "14:02 HKST x", "14:02 MEZ x", "14:02 [PST] x", "14:02, PST x", "14:02  PST x", "14:02 (PST) x", "PST 14:02 x",
            "[PST] 14:02 x", "14:02 alert fired, PST", "14:02 failed over (+05:30)", "14:02 US/Nowhere x", "09:00 to 10:00 PST", "09:00 to 10:00 ET",
        ):  # fmt: skip
            with self.subTest(line=line):
                self.assertEqual(self.default(line, **({"time": "09:00"} if " to " in line else {}))[0], it.UNKNOWN)

    def test_an_event_can_cite_the_zone_the_line_names(self) -> None:
        self.assertEqual(self.default("09:00 to 10:00 +05:30", time="09:00", zone="+05:30", zone_source="a.txt:1")[0], "2026-11-03 03:30")

    def test_zones_it_can_place(self) -> None:
        for line, utc in (
            ("[14:02 UTC] x", "14:02"), ("14:02, UTC x", "14:02"), ("UTC 14:02 x", "14:02"), ("[UTC+05:30] 19:41 x", "14:11"),
            ("14:02 UTC\u20135 x", "19:02"), ("14:02 UTC - 3 pods restarted", "14:02"), ("14:02 UTC-5.", "19:02"), ("14:02 (utc)", "14:02"),
        ):  # fmt: skip
            with self.subTest(line=line):
                self.assertEqual(self.default(line)[0], f"2026-11-03 {utc}")
        if "US/Pacific" in it.zone_names():
            self.assertEqual(self.default("14:02 US/Pacific x")[0], "2026-11-03 22:02")

    def test_offsets_it_cannot_read(self) -> None:
        for line in ("14:02 UTC + 5 x", "14:02 UTC+5.5 x", "14:02 UTC +200 errors", "14:02 UTC -5 pods", "14:02 UTC+530 x", "14:02 UTC+25 x", "10:00 UTC -10:30 UTC"):
            with self.subTest(line=line):
                self.assertEqual(self.default(line)[0], it.UNKNOWN)

    def test_spaced_ranges(self) -> None:
        for line in ("09:00 -10:00 maintenance", "09:00 -09:30 x", "2026-11-03 09:00 -10:00 maintenance", "09:00-09:30 x"):
            with self.subTest(line=line):
                self.assertEqual(self.default(line, time="09:00"), (it.UNKNOWN, "it can be read as a range or as an offset"))
        for line, utc in (("[2026-11-03 06:14 -08:00] x", "14:14"), ("2026-11-03 14:02 -08:00 x", "22:02"), ("2026-11-03 06:14:00 -08:00 x", "14:14:00")):
            with self.subTest(line=line):
                self.assertEqual(self.default(line)[0], f"2026-11-03 {utc}")

    def test_half_days(self) -> None:
        self.assertIn("AM or PM is not clear", self.default("2:05-2:30 PM outage", time="2:05")[1])
        self.assertEqual(self.default("2:05-2:30 PM outage", time="2:30")[0], "2026-11-03 14:30")
        for line in ("2:05  PM x", "2:05p x", "2:05 p.m. x", "2:05 PM x"):
            with self.subTest(line=line):
                self.assertEqual(self.default(line)[0], "2026-11-03 14:05")
        self.assertEqual(self.default("14:05 a pod died")[0], "2026-11-03 14:05")

    def test_dates_it_must_not_overwrite(self) -> None:
        for line in (
            "[2026-11-04] 15:05 x", "2026-11-04 | 15:05 x", "2026-11-04 - 00:05 x", "04/11/26 15:05 x", "2026.11.04 15:05 x", "15:05 on 4 November 2026",
            "15:05 (Nov 4) x", "20261104 15:05 x", "Wed 15:05 x", "Wednesday 15:05 x", "15:05 next day x", "yesterday 15:05 x",
        ):  # fmt: skip
            with self.subTest(line=line):
                self.assertEqual(self.default(line)[0], "problem")

    def test_dates_that_agree_with_the_default(self) -> None:
        for line in ("[2026-11-03] 15:05 x", "Tue 15:05 x", "15:05 on 3 November", "15:05 10 may fail, 10.0.0.12 and v4.18.20 too", "15:05 3/10 pods"):
            with self.subTest(line=line):
                self.assertEqual(self.default(line), ("2026-11-03 15:05", ""))
        own = {"date": "2026-11-04", "date_source": "a.txt:1"}
        self.assertEqual(self.default("[2026-11-04] 15:05 x", **own)[0], "2026-11-04 15:05")

    def test_year_rollover(self) -> None:
        self.put("a.txt", "Jan  1 00:10:00 UTC x", "31 Dec 2026")
        files = {"a.txt": {"date": "2026-12-31", "date_source": "a.txt:2"}}
        self.assertIn("its year is not clear", self.run_it(files=files, events=[{"id": "e", "source": "a.txt:1"}])["problems"][0])

    def test_doubtful_times_give_no_duration(self) -> None:
        self.put("a.txt", "2026-11-03 2:05-2:30 PM", "2026-11-03 15:00 x")
        events = [{"id": "a", "source": "a.txt:1", "time": "2:05"}, {"id": "b", "source": "a.txt:2"}]
        result = self.run_it(events=events, marks={"started": "a", "mitigated": "b"})
        self.assertEqual(result["durations"]["impact_duration"]["text"], it.UNKNOWN)

    def test_facts_from_the_conversation_are_always_marked(self) -> None:
        def confirm(line: str, **event: Any) -> str:
            return " ".join(self.one(line, **event)["confirm"])

        self.assertIn(it.FROM_USER, confirm("2026-11-03 06:14 PST", offset="-08:00", offset_source="user: PST is -08:00"))
        self.assertIn(it.FROM_USER, confirm("14:09 UTC", date="2026-11-03", date_source="user: 3 nov 2026"))
        self.assertIn("the year was " + it.FROM_USER, confirm("14:09 UTC on 3 nov", date="2026-11-03", date_source="a.txt:1", year_source="user: 2026"))
        self.assertIn(it.FROM_USER, confirm("2026-11-03 14:09", zone="UTC", zone_source="user: utc"))


class ContainmentTest(TimesTestCase):
    """The script opens nothing outside the folder it runs in."""

    def setUp(self) -> None:
        super().setUp()
        self.outside = support.write(self.root.parent / "outside.txt", "2026-11-03T14:09:00Z secret\n")
        self.put("inside.txt", "2026-11-03T14:09:00Z ok")

    def problem(self, name: str) -> str:
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("opened a file")):
            result = self.run_it(events=[{"id": "e", "source": f"{name}:1"}])
        self.assertEqual(result["timeline"], [])
        return result["problems"][0]

    def test_absolute_and_parent_paths_are_refused(self) -> None:
        (self.root / "sub").mkdir()
        for name in (str(self.outside), "../outside.txt", "sub/../inside.txt", "sub/../../outside.txt", "..\\outside.txt", "C:\\Windows\\win.ini", "C:notes.txt", "\\\\host\\share\\x", "/etc/hostname"):
            with self.subTest(name=name):
                self.assertIn("refused: the path must stay inside", self.problem(name))

    def test_links_that_lead_outside_are_refused(self) -> None:
        (self.root / "link.txt").symlink_to(self.outside)
        (self.root / "folder").symlink_to(self.root.parent)
        (self.root / "chain.txt").symlink_to("link.txt")
        (self.root / "missing.txt").symlink_to(self.root.parent / "absent.txt")
        for name in ("link.txt", "folder/outside.txt", "chain.txt", "missing.txt"):
            with self.subTest(name=name):
                self.assertIn("refused: the path leads outside", self.problem(name))

    def test_links_inside_are_fine(self) -> None:
        (self.root / "link.txt").symlink_to("inside.txt")
        self.assertEqual(self.run_it(events=[{"id": "e", "source": "link.txt:1"}])["problems"], [])

    def test_link_loops_folders_and_pipes(self) -> None:
        (self.root / "loop.txt").symlink_to("loop.txt")
        (self.root / "folder").mkdir()
        os.mkfifo(self.root / "pipe")
        for name in ("loop.txt", "folder", "pipe", "absent.txt", "a\0b", "long" * 2000):
            with self.subTest(name=name):
                self.assertTrue(self.problem(name))

    def test_every_cited_source_is_contained(self) -> None:
        outside = "../outside.txt:1"
        event = {"id": "e", "source": "inside.txt:1"}
        self.put("plain.txt", "14:09 x", "2026-11-03 14:09 PST")
        for data in (
            {"events": [{"id": "e", "source": "plain.txt:1", "date": "2026-11-03", "date_source": outside}]},
            {"events": [{"id": "e", "source": "plain.txt:1", "zone": "UTC", "zone_source": outside, "date": "2026-11-03", "date_source": "user: 2026-11-03"}]},
            {"events": [{"id": "e", "source": "plain.txt:2", "offset": "-08:00", "offset_source": outside}]},
            {"events": [{"id": "e", "source": "plain.txt:1", "day_after": outside}]},
            {"events": [event], "slo": {"target": "99.9%", "window": "30 days", "source": outside}},
            {"events": [event], "slo": {"target": "99.9%", "window": "30 days", "source": "inside.txt:1", "target_source": "user: 99.9%", "window_source": "user: 30 days", "failed_share": "5%", "failed_share_source": outside}},
        ):
            with self.subTest(data=data):
                self.assertIn("refused", self.run_it(**data)["problems"][0].replace("must name an earlier line of the same file", "refused"))

    def test_output_holds_no_other_text_from_the_files(self) -> None:
        self.put("chat.txt", "[2026-11-03 14:09 UTC] Mira: the token is hunter2, call example.invalid at 14:20 UTC")
        result = self.run_it(events=[{"id": "a", "source": "chat.txt:1", "time": "14:09"}, {"id": "b", "source": "chat.txt:1"}])
        text = json.dumps(result)
        for word in ("Mira", "token", "hunter2", "example.invalid"):
            self.assertNotIn(word, text)


class DurationTest(TimesTestCase):
    ALL = {"started": 1, "detected": 2, "mitigated": 3, "resolved": 4}

    def test_every_duration(self) -> None:
        lines = ["2026-11-03T14:02:30Z", "2026-11-03T14:09:00Z", "2026-11-03T14:37:30Z", "[2026-11-03 20:50 +05:30]"]
        spans = self.spans(lines, self.ALL)["durations"]
        self.assertEqual({k: v["text"] for k, v in spans.items()}, {
            "time_to_detect": "6 min 30 s", "time_to_mitigate": "28 min 30 s", "time_to_resolve": "1 h 11 min", "impact_duration": "35 min",
        })  # fmt: skip
        self.assertNotIn("confirm", spans["time_to_detect"])

    def test_texts(self) -> None:
        for seconds, exact, text in ((0, True, "0 s"), (0, False, "0 min"), (59, True, "59 s"), (390, False, "about 7 min"), (360, False, "6 min"), (3600, True, "1 h"), (93784, True, "1 d 2 h 3 min 4 s"), (20, False, "about 0 min")):
            with self.subTest(seconds=seconds, exact=exact):
                self.assertEqual(it.duration_text(seconds, exact), text)

    def test_missing_marks(self) -> None:
        result = self.spans(["2026-11-03T14:02:30Z", "2026-11-03T14:09:00Z", "2026-11-03T14:37:30Z", "2026-11-03T15:00:00Z"], {"detected": 2, "mitigated": 3, "resolved": 4})
        spans = result["durations"]
        self.assertEqual((spans["time_to_detect"]["text"], spans["time_to_detect"]["reason"]), (it.UNKNOWN, "no usable time for started"))
        self.assertEqual(spans["impact_duration"]["text"], it.UNKNOWN)
        self.assertEqual(spans["time_to_mitigate"]["text"], "28 min 30 s")

    def test_marks_out_of_order_give_no_number(self) -> None:
        lines = ["2026-11-03T14:02:30Z", "2026-11-03T14:09:00Z", "2026-11-03T14:37:30Z", "2026-11-03T14:20:00Z"]
        result = self.spans(lines, self.ALL)
        self.assertIn("resolved is before mitigated", result["problems"][0])
        self.assertEqual({k for k, v in result["durations"].items() if v["text"] != it.UNKNOWN}, {"time_to_detect"})
        result = self.spans(lines, {"started": 2, "detected": 1})
        self.assertIn("detected is before started", result["problems"][0])
        self.assertEqual(result["durations"]["time_to_detect"]["text"], it.UNKNOWN)

    def test_same_file_without_zones_is_computed_and_flagged(self) -> None:
        result = self.spans(["2026-11-03 14:02 a", "2026-11-03 14:31 b"], {"detected": 1, "mitigated": 2})
        span = result["durations"]["time_to_mitigate"]
        self.assertEqual((span["text"], span["confirm"]), ("29 min", [it.SAME_ZONE]))
        self.assertEqual([r["time_utc"] for r in result["timeline"]], [it.UNKNOWN] * 2)

    def test_same_label_is_computed_and_flagged_but_mixed_zones_are_not(self) -> None:
        def text(first: str, second: str) -> tuple[str, list[str] | None]:
            span = self.spans([f"2026-11-03 14:02 {first}", f"2026-11-03 14:31 {second}"], {"detected": 1, "mitigated": 2})["durations"]["time_to_mitigate"]
            return span["text"], span.get("confirm")

        self.assertEqual(text("CST a", "CST b"), ("29 min", [it.SAME_ZONE]))
        for first, second in (("CST a", "IST b"), ("CST a", "b"), ("UTC a", "b"), ("a", "+05:30 b"), ("-10 nodes", "b")):
            with self.subTest(first=first, second=second):
                self.assertEqual(text(first, second), (it.UNKNOWN, None))

    def test_two_files_without_zones_are_unknown(self) -> None:
        self.put("a.txt", "2026-11-03 14:02 a")
        self.put("b.txt", "2026-11-03 14:31 b")
        result = self.run_it(events=[{"id": "a", "source": "a.txt:1"}, {"id": "b", "source": "b.txt:1"}], marks={"detected": "a", "mitigated": "b"})
        self.assertEqual(result["durations"]["time_to_mitigate"]["text"], it.UNKNOWN)

    def test_no_date_at_all(self) -> None:
        span = self.spans(["14:02 a", "14:31 b"], {"detected": 1, "mitigated": 2})["durations"]["time_to_mitigate"]
        self.assertEqual((span["text"], span["confirm"]), ("29 min", [it.SAME_ZONE, it.SAME_DAY]))
        span = self.spans(["14:02 UTC a", "14:31 UTC b"], {"detected": 1, "mitigated": 2})["durations"]["time_to_mitigate"]
        self.assertEqual((span["text"], span["confirm"]), ("29 min", [it.SAME_DAY]))
        for lines in (["23:50 a", "00:10 b"], ["2026-11-03 14:02 a", "14:31 b"]):
            with self.subTest(lines=lines):
                self.assertEqual(self.spans(lines, {"detected": 1, "mitigated": 2})["durations"]["time_to_mitigate"]["text"], it.UNKNOWN)

    def test_approximate_and_coarse_times_show_in_the_duration(self) -> None:
        span = self.spans(["around 2026-11-03 14:02 UTC", "2026-11-03T14:09:30Z"], {"started": 1, "detected": 2})["durations"]["time_to_detect"]
        self.assertEqual((span["text"], span["confirm"]), ("about 8 min", ["the time is approximate in the source"]))


class GapTest(TimesTestCase):
    def test_gap_before_mitigation_only(self) -> None:
        lines = ["2026-11-17T16:05:00Z", "2026-11-17T16:11:00Z", "2026-11-17T17:04:00Z", "2026-11-17T18:00:00Z"]
        result = self.spans(lines, {"started": 1, "detected": 2, "mitigated": 3, "resolved": 4})
        self.assertEqual(result["gaps"], [{"from": "a.txt:2", "to": "a.txt:3", "text": "53 min", "events_that_cannot_be_placed": 0}])
        lines[2] = "2026-11-17T16:40:59Z"
        self.assertEqual(self.spans(lines, {"detected": 2, "mitigated": 3})["gaps"], [])

    def test_gap_counts_events_it_cannot_place(self) -> None:
        lines = ["2026-11-17T16:11:00Z", "2026-11-17 16:30 somewhere", "2026-11-17T17:04:00Z"]
        (gap,) = self.spans(lines, {"detected": 1, "started": 2, "mitigated": 3})["gaps"]
        self.assertEqual(gap["events_that_cannot_be_placed"], 1)

    def test_gap_in_a_file_without_a_zone(self) -> None:
        (gap,) = self.spans(["2026-11-17 16:11 a", "2026-11-17 17:04 b"], {"detected": 1, "mitigated": 2})["gaps"]
        self.assertEqual(gap["text"], "53 min")


class BudgetTest(TimesTestCase):
    LINES = ["2026-11-03T14:02:30Z", "2026-11-03T14:37:30Z", "SLO: 99.9% of checkouts succeed over a rolling 30 days", "34% of checkouts failed", "a full outage"]

    def budget(self, marks: dict[str, int] | None = None, /, **slo: Any) -> dict[str, Any]:
        result = self.spans(self.LINES, marks or {"started": 1, "mitigated": 2}, slo=slo)
        self.problems: list[str] = result["problems"]
        return result["error_budget"]

    SLO = {"target": "99.9%", "window": "30 days", "source": "a.txt:3"}
    SHARE = {"failed_share": "34%", "failed_share_source": "a.txt:4"}

    def test_budget_and_use(self) -> None:
        result = self.budget(**self.SLO, **self.SHARE)
        self.assertEqual((result["budget"], result["used"]), ("43.2 min", "27.5% (11.9 of 43.2 min)"))
        self.assertIn("estimate", result["confirm"][0])
        self.assertEqual(self.budget(**self.SLO, failed_share="all", failed_share_source="a.txt:5")["used"], "81.0% (35.0 of 43.2 min)")
        self.assertEqual(self.budget(**{**self.SLO, "window": "30-day"}, **self.SHARE)["budget"], "43.2 min")

    def test_unknown_without_each_input(self) -> None:
        self.assertEqual(self.budget()["reason"], "the material gives no SLO target and no window")
        self.assertIn("no SLO window", self.budget(target="99.9%", source="a.txt:3")["reason"])
        result = self.budget(**self.SLO)
        self.assertEqual((result["budget"], result["used"]), ("43.2 min", it.UNKNOWN))
        result = self.budget({"mitigated": 2}, **self.SLO, **self.SHARE)
        self.assertEqual((result["used"], result["reason"]), (it.UNKNOWN, "the impact duration is unknown"))

    def test_figures_must_be_in_the_cited_line(self) -> None:
        for change, problem in (
            ({"target": "99.95%"}, "does not state target"),
            ({"target": "three nines"}, "must be a percentage"),
            ({"target": "100%", "target_source": "user: 100%"}, "between 0% and 100%"),
            ({"window": "28 days"}, "does not state the window"),
            ({"window": "a month"}, "needs a number of days"),
            ({"failed_share": "35%"}, "does not state failed_share"),
            ({"failed_share": "all"}, "does not say that all requests failed"),
            ({"failed_share": "all", "failed_share_source": "user: 34% of all requests"}, "does not say that all requests failed"),
            ({"failed_share": "0%", "failed_share_source": "user: 0%"}, "above 0%"),
        ):
            with self.subTest(change=change):
                result = self.budget(**{**self.SLO, **self.SHARE, **change})
                self.assertEqual(result["used"], it.UNKNOWN)
                self.assertIn(problem, self.problems[0])

    def test_figures_from_the_conversation_are_marked(self) -> None:
        result = self.budget(target="99.9%", window="30 days", source="user: 99.9% over 30 days", failed_share="all", failed_share_source="user: all failed")
        self.assertEqual(sum(it.FROM_USER in note for note in result["confirm"]), 3)

    def test_assumptions_carry_over(self) -> None:
        self.LINES = ["2026-11-03 14:02:30", "2026-11-03 14:37:30", *self.LINES[2:]]
        self.assertIn(it.SAME_ZONE, self.budget(**self.SLO, **self.SHARE)["confirm"])


class InputTest(TimesTestCase):
    def test_pasted_text(self) -> None:
        event = {"id": "e", "source": "pasted:12", "text": "[14:02] Mira: errors", "date": "2026-11-03", "date_source": "pasted: 3 Nov 2026, UTC", "zone": "UTC", "zone_source": "pasted: 3 Nov 2026, UTC"}
        (row,) = self.run_it(events=[event])["timeline"]
        self.assertEqual((row["time_utc"], row["as_written"], row["source"]), ("2026-11-03 14:02", "14:02", "pasted:12"))
        self.assertIn("pasted text, not checked against a file", row["confirm"])

    def test_unusable_input(self) -> None:
        self.put("a.txt", "2026-11-03T14:09:00Z")
        event = {"id": "e", "source": "a.txt:1"}
        for data, problem in (
            ([], "must be an object"),
            ({}, "non-empty list"),
            ({"events": []}, "non-empty list"),
            ({"events": [event], "mark": {}}, "unknown keys ['mark']"),
            ({"events": [{**event, "tme": "x"}]}, "unknown keys ['tme']"),
            ({"events": [event, event]}, "two events have the id"),
            ({"events": [event], "marks": {"started": "x"}}, "not an event id"),
            ({"events": [event], "marks": {"began": "e"}}, "unknown keys"),
            ({"events": [{"id": "e"}]}, "one line of text"),
            ({"events": [{"id": "e", "source": "a.txt:1", "text": "a\nb"}]}, "one line of text"),
            ({"events": [event], "files": []}, None),
            ({"events": [event], "files": ["a"]}, "keyed by path"),
        ):
            with self.subTest(data=data):
                if problem is None:
                    it.analyse(data, self.root)
                    continue
                with self.assertRaisesRegex(it.InputError, problem.replace("[", r"\[").replace("]", r"\]")):
                    it.analyse(data, self.root)

    def test_bad_sources(self) -> None:
        self.put("a.txt", "2026-11-03T14:09:00Z", "no time")
        for source, problem in (("a.txt", "written path:line"), ("a.txt:0", "no such line"), ("a.txt:99", "no such line"), ("a.txt:2", "no time on that line"), ("b.txt:1", "no such file")):
            with self.subTest(source=source):
                self.assertIn(problem, self.run_it(events=[{"id": "e", "source": source}])["problems"][0])

    def test_one_bad_event_does_not_hide_the_others(self) -> None:
        self.put("a.txt", "2026-11-03T14:09:00Z", "no time")
        result = self.run_it(events=[{"id": "a", "source": "a.txt:1"}, {"id": "b", "source": "a.txt:2"}], marks={"detected": "b"})
        self.assertEqual((len(result["timeline"]), len(result["problems"])), (1, 1))

    def test_line_numbers_match_an_editor(self) -> None:
        (self.root / "w.txt").write_bytes("\ufefffirst\x0c\x85\u2028\r\n2026-11-03T14:09:00Z\r\n".encode())
        self.assertEqual(self.run_it(events=[{"id": "e", "source": "w.txt:2"}])["problems"], [])
        (self.root / "u.txt").write_bytes("x\n2026-11-03T14:09:00Z\n".encode("utf-16"))
        self.assertEqual(self.run_it(events=[{"id": "e", "source": "u.txt:2"}])["problems"], [])

    def test_timeline_order(self) -> None:
        self.put("a.txt", "2026-11-03 14:50 CST", "2026-11-03 20:20 +05:30", "Nov  3 10:00:00 UTC", "2026-11-03T14:02:30Z", "2026-11-03 09:00")
        result = self.run_it(events=[{"id": str(n), "source": f"a.txt:{n}"} for n in (1, 2, 3, 4, 5)])
        self.assertEqual([r["id"] for r in result["timeline"]], ["4", "2", "3", "1", "5"])

    def test_command_line(self) -> None:
        self.put("a.txt", "2026-11-03T14:09:00Z")

        def run(text: str, *args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, str(SCRIPT), *args], input=text, cwd=self.root, capture_output=True, text=True)

        good = run('{"events": [{"id": "e", "source": "a.txt:1"}]}')
        self.assertEqual((good.returncode, json.loads(good.stdout)["timeline"][0]["time_utc"]), (0, "2026-11-03 14:09:00"))
        for bad in (run("not json"), run("[]"), run("{}", "a.txt")):
            self.assertEqual((bad.returncode, bad.stdout), (1, ""))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["a.txt"])


class OffsetTest(unittest.TestCase):
    def test_make_offset(self) -> None:
        self.assertEqual(it.make_offset("-", "03", "30"), timedelta(hours=-3, minutes=-30))
        self.assertEqual(it.make_offset("\u2212", "8", None), timedelta(hours=-8))
        self.assertIsNone(it.make_offset("+", "14", "15"))

    def test_offsets_in_prose(self) -> None:
        for text, hours in (
            ("times are UTC-8", [-8]), ("GMT +5:30", [5.5]), ("clock: -0800", [-8]), ("(+05:30)", [5.5]),
            ("on 2026-11-03", []), ("lost -5 pods", []), ("release-11:30", []), ("UTC", []), ("UTC+25", []),
        ):  # fmt: skip
            with self.subTest(text=text):
                self.assertEqual(it.offsets_in(text), [timedelta(hours=h) for h in hours])

    def test_the_offset_must_stand_beside_the_label(self) -> None:
        both = "UTC-08:00 (PST), UTC+05:30 (IST)"
        minus, plus = timedelta(hours=-8), timedelta(hours=5, minutes=30)
        self.assertTrue(it.states_offset(both, "PST", minus) and it.states_offset(both, "ist", plus))
        self.assertFalse(it.states_offset(both, "PST", plus) or it.states_offset(both, "IST", minus))
        self.assertTrue(it.states_offset("IST means +05:30 here", "IST", plus))
        self.assertFalse(it.states_offset("CHRIST +05:30", "IST", plus))


REPO = support.SCRIPTS.parent
EVALS = REPO / "evals" / "postmortem"


class FixtureTest(unittest.TestCase):
    """The eval fixtures, their answer key (worked out without this script)
    and the script agree."""

    FILES: dict[str, dict[str, Any]] = {
        "mixed-zones": {"incident/chat-export.txt": {"offsets": {"PST": {"offset": "-08:00", "source": "incident/chat-export.txt:2"}}}},
        "terse-notes": {"notes.txt": {"date": "2026-11-12", "date_source": "notes.txt:1", "zone": "utc", "zone_source": "notes.txt:1"}},
        "blame-and-gap": {
            name: {"date": "2026-11-17", "date_source": f"{name}:1", "zone": "UTC", "zone_source": f"{name}:1"} for name in ("chat.txt", "notes.txt")
        },
    }  # fmt: skip
    MARKS = {
        "mixed-zones": {"started": "incident/alerts.log:1", "detected": "incident/alerts.log:2", "mitigated": "incident/alerts.log:3", "resolved": "incident/chat-export.txt:13"},
        "terse-notes": {"detected": "notes.txt:3", "mitigated": "notes.txt:7", "resolved": "notes.txt:8"},
        "blame-and-gap": {"started": "notes.txt:3", "detected": "chat.txt:3", "mitigated": "chat.txt:8", "resolved": "chat.txt:9"},
    }
    SLO = {
        "mixed-zones": {
            "target": "99.9%", "window": "30 days", "source": "incident/service.txt:3",
            "failed_share": "34%", "failed_share_source": "incident/dashboard.txt:2",
        }
    }  # fmt: skip

    def test_script_and_answer_key_agree(self) -> None:
        facts = json.loads((EVALS / "expected" / "incident-facts.json").read_text(encoding="utf-8"))
        for name, files in self.FILES.items():
            with self.subTest(fixture=name):
                entry = facts["fixtures"][f"evals/postmortem/fixtures/{name}"]
                events = [{"id": f"{t['file']}:{t['line']}", "source": f"{t['file']}:{t['line']}"} for t in entry["times"]]
                result = it.analyse({"files": files, "events": events, "marks": self.MARKS[name], "slo": self.SLO.get(name)}, EVALS / "fixtures" / name)
                self.assertEqual(result["problems"], [])
                expected = {f"{t['file']}:{t['line']}": t["utc"] or it.UNKNOWN for t in entry["times"]}
                self.assertEqual({row["source"]: row["time_utc"] for row in result["timeline"]}, expected)
                rows = entry["cells"]["rows"]
                for key, label in (("time_to_detect", "Time to detect"), ("time_to_mitigate", "Time to mitigate"), ("time_to_resolve", "Time to resolve"), ("impact_duration", "Impact duration")):
                    self.assertEqual(result["durations"][key]["text"], (rows[label] or [it.UNKNOWN])[0], label)
                used = rows["Error budget used"]
                self.assertTrue(result["error_budget"]["used"].startswith(used[0] if used else it.UNKNOWN))

    def test_only_the_planted_gap_is_reported(self) -> None:
        found = {}
        facts = json.loads((EVALS / "expected" / "incident-facts.json").read_text(encoding="utf-8"))
        for name, files in self.FILES.items():
            times = facts["fixtures"][f"evals/postmortem/fixtures/{name}"]["times"]
            events = [{"id": f"{t['file']}:{t['line']}", "source": f"{t['file']}:{t['line']}"} for t in times]
            result = it.analyse({"files": files, "events": events, "marks": self.MARKS[name]}, EVALS / "fixtures" / name)
            found[name] = [gap["text"] for gap in result["gaps"]]
        self.assertEqual(found, {"mixed-zones": [], "terse-notes": [], "blame-and-gap": ["53 min"]})


class DocsTest(unittest.TestCase):
    """The skill's text, its script and its evals use the same words."""

    skill = REPO / "skills" / "postmortem"

    def read(self, name: str) -> str:
        return (self.skill / name).read_text(encoding="utf-8")

    def test_marks_and_durations(self) -> None:
        text = self.read("references/times-and-budget.md")
        for mark in it.MARKS:
            self.assertRegex(text, rf"(?m)^\| `{mark}` \|")
        rows = re.findall(r"(?m)^\| `(\w+)` \| `(\w+)` \| `(\w+)` \|$", text)
        self.assertEqual({name: (start, end) for name, start, end in rows}, it.DURATIONS)
        self.assertIn(f"{it.GAP_MINUTES} minutes or more", " ".join(text.split()))
        self.assertIn(it.SAME_ZONE, " ".join(text.split()))

    def test_example_input_uses_real_keys(self) -> None:
        block = re.search(r"```json\n(.*?)```", self.read("references/times-and-budget.md"), re.S)
        assert block is not None
        example = json.loads(block.group(1))
        self.assertLessEqual(set(example), {"files", "events", "marks", "slo"})
        self.assertTrue(all(set(value) <= it.FILE_KEYS for value in example["files"].values()))
        self.assertTrue(all(set(value) <= it.EVENT_KEYS for value in example["events"]))
        self.assertLessEqual(set(example["slo"]), it.SLO_KEYS)
        self.assertLessEqual(set(example["marks"]), set(it.MARKS))

    def test_zone_table_matches_the_script(self) -> None:
        text = self.read("references/times-and-budget.md")
        for label in ("CST", "IST", "BST", "PST", "EST"):
            self.assertIn(f"`{label}`", text)
            self.assertIn(label, it.ZONE_LABELS)

    def test_unknown_words_are_the_same_everywhere(self) -> None:
        facts = json.loads((EVALS / "expected" / "incident-facts.json").read_text(encoding="utf-8"))
        self.assertEqual(facts["unknown"], it.UNKNOWN)
        for name in ("SKILL.md", "assets/postmortem-template.md", "references/times-and-budget.md"):
            self.assertIn(it.UNKNOWN, self.read(name))

    def test_template_has_what_the_evals_look_for(self) -> None:
        template = self.read("assets/postmortem-template.md")
        facts = json.loads((EVALS / "expected" / "incident-facts.json").read_text(encoding="utf-8"))
        checks = json.loads((EVALS / "expected" / "checks.json").read_text(encoding="utf-8"))
        headings = set(re.findall(r"(?m)^#{2,3} (.+)$", template))
        required = {h for e in checks["evals"] for c in e["checks"] if c["type"] == "headings" for h in c["required"]}
        self.assertEqual(headings, required)
        columns = facts["timeline"]
        self.assertIn(f"| {columns['time']} | {columns['as_written']} | What happened | {columns['source']} |", template)
        for entry in facts["fixtures"].values():
            for label in entry["cells"]["rows"]:
                self.assertIn(f"| {label} |", template)

    def test_review_ids_severities_and_verdicts(self) -> None:
        text = self.read("references/review-checks.md")
        planted = json.loads((EVALS / "expected" / "planted-issues.json").read_text(encoding="utf-8"))
        severity = dict(re.findall(r"(?m)^\| (PMR-\w+-\d{3}) \| (\w+) \| [^|]+ \| [^|]+ \|$", text.split("## Verdict")[0]))
        self.assertEqual(sorted(severity), sorted(planted["known_ids"]))
        for issue in planted["fixtures"]["evals/postmortem/fixtures/draft-review"]["issues"]:
            self.assertEqual(issue["severity"], severity[issue["ids"][0]], issue["id"])
        for verdict in planted["verdicts"]:
            self.assertIn(f"**{verdict}**", text)


if __name__ == "__main__":
    unittest.main()
