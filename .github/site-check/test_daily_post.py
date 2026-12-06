"""Checks for the daily post. Run: python3 .github/site-check/test_daily_post.py"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(__file__))
import daily_post as d  # noqa: E402

TODAY = dt.date(2026, 12, 9)   # a Wednesday


def race(i, date, **kw):
    return dict({"id": i, "date": date, "end_date": "", "name": i.title(), "venue": "Eagle MTB Park",
                 "region": "Adelaide Hills", "level": "Club", "type": "Cross-country", "ages": "All ages",
                 "summary": "Fun.", "entries_open": "", "entries_close": ""}, **kw)


RACES = [
    race("nats", "2027-03-17", end_date="2027-03-21", region="Interstate", venue="Glenorchy, Tasmania",
         entries_open="2026-12-20"),
    race("short", "2026-12-13"),
    race("champs", "2026-12-27", level="State"),
    race("old", "2026-11-01", entries_close="2026-12-10"),
]

FIRE = {"features": [
    {"attributes": {"firebandistrict": "Mount Lofty Ranges", "ratingdate_0": "9/12/2026 12:00:00 AM",
                    "firedangerrating_0": "High", "tfb0": "No", "ratingdate_1": "9/12/2026",
                    "firedangerrating_1": "Extreme", "tfb1": "Yes"}},
    {"attributes": {"firebandistrict": "Adelaide Metropolitan", "ratingdate_0": "9/12/2026",
                    "firedangerrating_0": "Moderate", "tfb0": "No"}},
]}


class Post(unittest.TestCase):
    def test_always_makes_a_dated_post(self):
        for n in range(40):
            day = TODAY + dt.timedelta(days=n)
            p = d.make_post(RACES, day, [])
            self.assertEqual(p["id"], f"daily-{day}")
            self.assertTrue(p["title"] and p["caption"].endswith(d.TAGS))
            self.assertIn(p["type"], ("list", "race", "promo"))

    def test_never_repeats_yesterday(self):
        hist = []
        for n in range(30):
            p = d.make_post(RACES, TODAY + dt.timedelta(days=n), hist)
            if hist and not p["topic"].startswith(("race-", "fire")):
                self.assertNotEqual(p["topic"], hist[0]["topic"])
            hist.insert(0, p)
        self.assertGreater(len({p["topic"] for p in hist}), 10)

    def test_wording_changes_with_the_date(self):
        hist, captions = [], set()
        for n in range(20):
            p = d.make_post(RACES, TODAY + dt.timedelta(days=n), hist)
            captions.add(p["caption"])
            hist.insert(0, p)
        self.assertEqual(len(captions), 20)
        words = {d.evergreen_post(d.EVERGREEN[0], __import__("random").Random(n).choice)["caption"] for n in range(20)}
        self.assertGreater(len(words), 1)

    def test_fire_ban_comes_first(self):
        fire = d.read_fire(FIRE)
        self.assertEqual(fire["Mount Lofty Ranges"]["2026-12-09"], {"rating": "Extreme", "ban": True})
        p = d.make_post(RACES, TODAY, [], fire=fire)
        self.assertEqual(p["topic"], "fire")
        self.assertIn("Mount Lofty Ranges", p["caption"])
        calm = d.read_fire({"features": [FIRE["features"][1]]})
        self.assertNotEqual(d.make_post(RACES, TODAY, [], fire=calm)["topic"], "fire")

    def test_race_tomorrow_and_entries(self):
        self.assertEqual(d.make_post(RACES, dt.date(2026, 12, 12), [])["topic"], "race-short")
        p = d.make_post(RACES, dt.date(2026, 12, 20), [])
        self.assertEqual(p["topic"], "entries-open")
        self.assertIn("Nats", p["caption"])
        # a finished race's entries are ignored
        self.assertNotEqual(d.make_post(RACES, TODAY, [])["topic"], "entries-close")

    def test_hot_day_once_and_weekend_weather(self):
        wx = d.read_weather({"daily": {"time": ["2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13"],
                                       "temperature_2m_max": [38.2, 37, 27, 24], "precipitation_sum": [0, 0, 0, 4.2],
                                       "wind_speed_10m_max": [30, 20, 15, 25], "weather_code": [0, 0, 2, 61]}})
        p = d.make_post([], dt.date(2026, 12, 10), [], weather=wx)
        self.assertEqual((p["topic"], p["title"] in ("38° in the hills today", "Hot one today", "Scorcher: 38° today")),
                         ("hot", True))
        p2 = d.make_post([], dt.date(2026, 12, 11), [p], weather=wx)
        self.assertEqual(p2["topic"], "weekend-weather")   # not hot again
        self.assertEqual([i["date"] for i in p2["items"]], ["Sat 12 Dec", "Sun 13 Dec"])
        self.assertIn("4.2 mm rain", p2["items"][1]["where"])
        self.assertIn("dry out", p2["caption"])


class Script(unittest.TestCase):
    def test_saves_one_post_per_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "daily-posts.json")
            run = [sys.executable, "-I", d.__file__, "--state", state, "--date"]
            env = dict(os.environ, no_proxy="*", HTTPS_PROXY="http://127.0.0.1:9")   # feeds fail fast
            subprocess.run(run + ["2026-12-09"], check=True, capture_output=True, env=env)
            subprocess.run(run + ["2026-12-09"], check=True, capture_output=True, env=env)
            subprocess.run(run + ["2026-12-10"], check=True, capture_output=True, env=env)
            posts = json.load(open(state))["posts"]
            self.assertEqual([p["date"] for p in posts], ["2026-12-10", "2026-12-09"])


if __name__ == "__main__":
    unittest.main()
