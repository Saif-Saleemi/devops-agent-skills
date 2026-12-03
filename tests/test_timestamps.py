"""Tests for skills/postmortem/scripts/timestamps.py: what one line says."""

from __future__ import annotations

import unittest
from datetime import date
from unittest import mock

from . import support  # sets up the import path for the scripts
import timestamps as ts

DAY = date(2026, 11, 3)


class ChooseStampTest(unittest.TestCase):
    def clock(self, line: str, wanted: str | None = None) -> str:
        stamp = ts.choose_stamp(ts.plain(line), wanted)
        return f"{stamp.seconds // 3600:02d}:{stamp.seconds % 3600 // 60:02d}"

    def refuse(self, line: str, wanted: str | None = None) -> str:
        with self.assertRaises(ts.CitationError) as caught:
            ts.choose_stamp(ts.plain(line), wanted)
        return str(caught.exception)

    def test_look_alike_spaces(self) -> None:
        for space in ("\u202f", "\u00a0", "\u2009", "\t"):
            with self.subTest(space=space):
                self.assertEqual(self.clock(f"2:09{space}PM alert fired"), "14:09")

    def test_whole_hours(self) -> None:
        for line, clock in (("2:09 p. m. x", "14:09"), ("2:09\u00a0p.\u00a0m. x", "14:09"), ("2pm customers see errors", "14:00"), ("at 11 a.m. we", "11:00"), ("12am", "00:00")):
            with self.subTest(line=line):
                self.assertEqual(self.clock(line), clock)

    def test_an_unreadable_time_is_not_skipped(self) -> None:
        for line in ("24:05 alert fired, acked 00:12", "0905 alert fired, acked 09:20", "14:05 pm alert, acked 14:20", "14:60 alert, acked 14:20"):
            with self.subTest(line=line):
                self.assertIn("a time that cannot be read", self.refuse(line))
        self.assertEqual(self.clock("24:05 alert fired, acked 00:12", "00:12"), "00:12")
        self.assertIn("no time on that line that can be read", self.refuse("24:05 alert fired"))

    def test_the_wanted_time_must_agree_in_every_part(self) -> None:
        line = "2026-11-03 2:05 AM UTC"
        self.assertEqual(self.clock(line, "2:05"), "02:05")
        self.assertEqual(self.clock(line, "2:05 AM"), "02:05")
        for wanted in ("2:05 PM", "2026-11-05 2:05 AM", "2:05 AM PST", "05", "12:05"):
            with self.subTest(wanted=wanted):
                self.assertIn("not on the line", self.refuse(line, wanted))

    def test_numbers_that_may_be_unix_times(self) -> None:
        self.assertIn("no time on that line", self.refuse("customer call from 2025550143: checkout is broken"))
        self.assertIn("no time on that line", self.refuse("order 1793714950 stuck"))
        self.assertTrue(ts.choose_stamp("order 1793714950 stuck", "1793714950").unix)
        message = '{"ts":"1793714950.000200","user":"U1","text":"rolling back, errors since 13:50"}'
        self.assertIn("2 times on that line", self.refuse(message))
        self.assertTrue(ts.choose_stamp(message, "1793714950.000200").unix)
        self.assertTrue(ts.choose_stamp('{"startsAt": 1793714950123}', None).unix)

    def test_placeholder_dates(self) -> None:
        for line in ("endsAt 0001-01-01T00:00:00Z", "endsAt 0001-01-01T00:00:00+05:30", "9999-12-31T23:59:59Z"):
            with self.subTest(line=line):
                self.assertIn("placeholder", self.refuse(line))

    def test_kubernetes_log_date(self) -> None:
        stamp = ts.choose_stamp("E1104 09:12:30.123456       1 controller.go:114] failed", None)
        self.assertEqual((stamp.day, stamp.has_year, stamp.text), (date(2000, 11, 4), False, "E1104 09:12:30.123456"))

    def test_at_most_one_zone_field_is_set(self) -> None:
        for line in ("14:02 UTC", "14:02 CST", "14:02 UTC -5", "14:02", "2:05 UTC to 2:30 PM UTC", "14:02 Europe/London"):
            for stamp in ts.scan(line)[0]:
                with self.subTest(line=line):
                    self.assertLessEqual(sum(x is not None for x in (stamp.offset, stamp.label, stamp.zone_doubt)), 1)


class HalfDayTest(unittest.TestCase):
    def doubts(self, line: str) -> list[bool]:
        return [stamp.clock_doubt is not None for stamp in ts.scan(ts.plain(line))[0]]

    def test_a_later_pm_does_not_touch_a_24_hour_time(self) -> None:
        for line in ("2026-11-04T09:12:30Z broken since the 2pm deploy", "Nov  4 09:12:30 host cron: next run 2am", "[09:12] alice: since 8am", "2026-11-04T9:12Z, 2pm"):
            with self.subTest(line=line):
                self.assertEqual(self.doubts(line), [False, False])

    def test_ranges_and_single_digit_hours(self) -> None:
        for line in ("2:05-2:30 PM", "11:30 to 1:15 PM", "2:05 UTC errors start, until 2:30 PM UTC", "10:05 \u2013 10:40 pm"):
            with self.subTest(line=line):
                self.assertEqual(self.doubts(line), [True, False])


class ZoneTextTest(unittest.TestCase):
    def test_a_dash_after_utc_is_never_dropped(self) -> None:
        for line in ("06:14 UTC\u20118 x", "06:14 UTC\u20138 x"):
            with self.subTest(line=line):
                stamp = ts.choose_stamp(ts.plain(line), None)
                self.assertEqual(stamp.offset, ts.parse_offset("UTC-8"))
        for line in ("06:14 UTC\u20148 x", "06:14 UTC\u20128 x", "06:14 UTC\u20158 x", "06:14 UTC\uff0d8 x", "06:14 UTC\uff0b8 x", "06:14 UTC\ufffd8 x", "14:02 UTC/GMT -8", "14:02 GMT/BST"):
            with self.subTest(line=line):
                stamp = ts.choose_stamp(ts.plain(line), None)
                self.assertTrue(stamp.offset is None and stamp.zone_doubt)

    def test_a_header_with_an_offset_is_not_plain_utc(self) -> None:
        for text in ("all times UTC-8", "all times UTC\u20118", "all times UTC\u20138", "all times UTC\u20148", "all times UTC/PST"):
            with self.subTest(text=text):
                self.assertFalse(ts.states_zone(text, "UTC"))
        self.assertTrue(ts.states_zone("all times UTC - please read", "UTC"))

    def test_zones_anywhere_on_the_line(self) -> None:
        for line in ("06:14 Pacific time rollback", "06:14 London time", "14:02 alert, times in ET", "14:02 alert (Europe/London)", "clock is America/Los_Angeles", "my time 14:02"):
            with self.subTest(line=line):
                self.assertTrue(ts.names_another_zone(line, "UTC"))
        for line in ("14:02 response time was bad", "14:02 first time we saw it", "14:02 UTC is fine", "14:02 est. 20 users"):
            with self.subTest(line=line):
                self.assertFalse(ts.names_another_zone(line, "UTC"))

    def test_regions_and_pairs_beside_the_time(self) -> None:
        for line in ("6:14am Pacific", "6:14 AM Pacific Standard Time", "6:14am pt", "06:14 PST/PDT x", "6:14 PM Eastern", "06:14 Central time x"):
            with self.subTest(line=line):
                stamp = ts.choose_stamp(line, None)
                self.assertTrue(stamp.zone_doubt or stamp.label)

    def test_a_region_or_city_right_after_the_time(self) -> None:
        places = (
            "Pacific", "Eastern", "Central", "Mountain", "US Pacific", "U.S. Eastern", "the East Coast", "London", "london", "New York", "Kolkata", "Tokyo",
            "in Denver", "UK", "Mumbai", "San Francisco", "US East", "U.S. West", "Germany", "London-time", "London/Dublin",
            "NYC", "Philadelphia", "Hamburg", "New Delhi", "Melbourne", "Amsterdam", "Sao Paulo", "S\u00e3o Paulo", "France",
        )  # fmt: skip
        if ts.zone_names():
            places += ("Port-au-Prince", "Ho Chi Minh", "Lagos", "Reykjavik", "Brisbane", "Honolulu", "Mauritius", "Asunci\u00f3n", "Helsinki")
        for place in places:
            for line in (f"6:14 AM {place}", f"6:14 AM {place} rollback started", f"6:14am {place}: rollback", f"06:14, {place}, rollback", f"06:14 ({place}) rollback"):
                with self.subTest(line=line):
                    stamp = ts.choose_stamp(line, None)
                    self.assertIsNone(stamp.offset)
                    self.assertTrue(stamp.zone_doubt)

    def test_other_ways_to_set_a_place_beside_the_time(self) -> None:
        for line in (
            "09:12 hrs London rollback", "09:12hrs London", "09:12 hr London", "09:12 hours London", "09:12h London", "6:14 AM London- rollback", "09:12 London.",
            "**6:14 AM** Pacific rollback", "`09:12` London pods down", "09:12ish London", "6:14 AM-ish Pacific x", "6:14 AM     Pacific    rollback",
        ):  # fmt: skip
            with self.subTest(line=line):
                self.assertTrue(ts.choose_stamp(line, None).zone_doubt)

    def test_a_place_counts_for_every_time_on_the_line(self) -> None:
        for line, wanted in (("6:14 AM Pacific started, 6:20 AM rolled back", "6:20 AM"), ("09:00 to 10:00 London", "09:00")):
            with self.subTest(line=line):
                self.assertTrue(ts.choose_stamp(line, wanted).beside_zoned)

    def test_every_city_of_the_zone_data(self) -> None:
        if not ts.zone_names():
            self.skipTest("no time zone data")
        cities = {name.rsplit("/", 1)[1].replace("_", " ") for name in ts.zone_names() if name.startswith(ts.CITY_AREAS)}
        for city in sorted(city for city in cities if city.lower() not in ts.NOT_CITIES):
            for line in (f"09:12 {city}", f"09:12 {city} rollback started"):
                with self.subTest(line=line):
                    self.assertTrue(ts.choose_stamp(line, None).zone_doubt)

    def test_common_places_without_zone_data(self) -> None:
        self.addCleanup(ts._place_re.cache_clear)
        ts._place_re.cache_clear()
        with mock.patch.object(ts, "zone_names", return_value=frozenset()):
            for line in ("6:14 AM Pacific rollback", "09:12 London rollback", "09:12 New York rollback"):
                with self.subTest(line=line):
                    self.assertTrue(ts.choose_stamp(line, None).zone_doubt)

    def test_words_that_are_no_place_beside_the_time(self) -> None:
        for line in (
            "14:02 canary failed", "14:02 Center pods down", "14:02 london-web-1 down", "14:02 london.example.com down", "14:02 London's pods", "14:02 Londoners",
            "14:02 london/api down", "14:02 london-db down", "14:02 london@example.com", "14:02 london:8080 down", "14:02 london=down", "14:02 London\u2019s pods",
            "14:02 wake the on-call", "14:02 midway through", "14:02:01 denver app[12]: error", "14:02:01 denver kernel: x", "14:02 US customers see errors", "14:02 new pods", "14:02 rollback in London", "14:02 the rollback started",
        ):  # fmt: skip
            with self.subTest(line=line):
                stamp = ts.choose_stamp(line, None)
                self.assertEqual((stamp.offset, stamp.label, stamp.zone_doubt), (None, None, None))

    def test_a_zone_on_the_line_wins_over_a_place(self) -> None:
        for line in ("14:02Z London pods down", "14:02 UTC London pods down", "UTC 14:02 London pods down", "19:32 +05:30 London pods down"):
            with self.subTest(line=line):
                stamp = ts.choose_stamp(line, None)
                self.assertIsNotNone(stamp.offset)
                self.assertIsNone(stamp.zone_doubt)

    def test_labels_in_any_case(self) -> None:
        for line in ("14:02 Pst x", "14:02 pst x", "pst 14:02 x", "[ET] 14:02 x", "14:02 AoE"):
            with self.subTest(line=line):
                self.assertIsNotNone(ts.choose_stamp(line, None).label)


class DaySignsTest(unittest.TestCase):
    def signs(self, line: str, day: date | None = DAY) -> str:
        return ts.day_signs(line, ts.choose_stamp(line, None), day)

    def test_other_days(self) -> None:
        for line in (
            "11/04 00:12 x", "[11/4 3:30 PM] x", "04.11. 00:12 x", "the 4th, 00:12 x", "5th 14:02 refund of the order placed on the 3rd", "14:02 on the 5th", "last night 14:02", "14:02 last night",
            "overnight, 02:00", "WED 14:02", "wednesday 15:30 fixed", "Weds 15:41 x", "14:02 the day after", "15:05 on 3 November 2025",
        ):  # fmt: skip
            with self.subTest(line=line):
                self.assertEqual(self.signs(line), "beside")

    def test_mentions_in_the_message(self) -> None:
        for line in ("14:02 looks like last night's deploy", "14:02 rolling back Friday's release", "since yesterday's change, errors at 14:02"):
            with self.subTest(line=line):
                self.assertEqual(self.signs(line), "elsewhere")

    def test_the_same_day_and_no_day(self) -> None:
        for line in ("11/3 14:02 x", "tue 14:02 x", "14:02 on the 3rd", "3/10 pods at 14:02", "14:02 the 2nd pod failed", "14:02 x", "v1.2 14:02 x"):
            with self.subTest(line=line):
                self.assertEqual(self.signs(line), "")
        self.assertEqual(self.signs("14:02 x", None), "")
        self.assertEqual(self.signs("Tue 14:02 x", None), "beside")

    def test_day_headings(self) -> None:
        for line in ("4 Nov 2026", "--- Wednesday, November 4th, 2026 ---", "## 2026-11-04", "[05/11/2026]", "--- Day changed Thu Nov 05 2026", "Thursday"):
            with self.subTest(line=line):
                self.assertTrue(ts.heading_shows_another_day(line, DAY))
        for line in ("4 Nov 2026 10:00 alert", "incident of 4 Nov 2026", "10:00 alert", "", "3 Nov 2026", "[11/3/2026]", "Tuesday", "---"):
            with self.subTest(line=line):
                self.assertFalse(ts.heading_shows_another_day(line, DAY))


if __name__ == "__main__":
    unittest.main()
