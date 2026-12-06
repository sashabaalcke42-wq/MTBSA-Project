"""Makes a new Instagram/Facebook post every day for the stats dashboard's Posts tab.

Runs right after the daily site check. Every run makes one post for today
(Adelaide date), even when nothing on the site changed, so there is always
something fresh to share. It doesn't post anywhere by itself: the dashboard
shows it with Download picture and Copy caption buttons.

What it picks, most important first:
  1. Total fire ban or extreme fire danger around Adelaide today (SA CFS feed)
  2. A very hot day in the Adelaide Hills (Open-Meteo forecast)
  3. An SA race today or tomorrow
  4. Entries opening today, or closing in the next two days
  5. Otherwise it takes turns: races this week, coming up, entries opening
     soon, countdown to the next race, the weekend's riding weather (Thu to
     Sat), riding tips and the guides on the site. Whatever was posted least
     recently goes next, so it never repeats yesterday's post.
The wording changes from day to day too.

Both feeds are free and need no key. If one can't be reached, that kind of
post is just left out for the day.

daily-posts.json (on the site-check-data branch) keeps the last 60 posts.

  python3 .github/site-check/daily_post.py --state data/daily-posts.json
  python3 .github/site-check/daily_post.py --dry-run     # print today's post
"""

import argparse
import csv
import datetime as dt
import hashlib
import json
import random
import re
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
ADELAIDE = ZoneInfo("Australia/Adelaide")
SITE = "mtbsa.com.au"
TAGS = "#mtbsa #mountainbike #mtb #adelaide #southaustralia #adelaidehills #mtblife"
KEEP = 60
HOME_DISTRICTS = ["Adelaide Metropolitan", "Mount Lofty Ranges"]   # where most SA trails are
HILLS = (-34.95, 138.75)                                          # weather spot: Adelaide Hills
CFS = ("https://cfs.geohub.sa.gov.au/server/rest/services/CFS_Custodial_Read/"
       "South_Australia_Fire_Danger_Ratings_Read/MapServer/1/query")
METEO = "https://api.open-meteo.com/v1/forecast"
RANK = ["no", "moderate", "high", "extreme", "catastrophic"]
HOT = 35   # °C in the hills that's worth a heads-up


# ---------------------------------------------------------------- dates and races

def to_date(s):
    s = (s or "").strip()
    parts = s.split("/")
    if len(parts) == 3:  # Excel's 15/11/2026
        s = f"{parts[2]}-{parts[1].zfill(2)}-{parts[0].zfill(2)}"
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def nice(d):
    return d.strftime("%a %-d %b")


def date_range(r):
    a, b = to_date(r["date"]), to_date(r.get("end_date"))
    if not b or b == a:
        return nice(a)
    if a.month == b.month:
        return f"{a.day}–{b.day} {a:%b}"
    return f"{nice(a)} – {nice(b)}"


def read_races(path=ROOT / "races.csv"):
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = [{k: (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(f)]
    return [r for r in rows if r.get("id") and to_date(r.get("date"))]


def in_sa(r):
    return (r.get("region") or "").lower() != "interstate"


def finished(r, today):
    return (to_date(r.get("end_date")) or to_date(r["date"])) < today


def venue(r):
    v = r.get("venue") or ""
    return v if v and v != "See entry page" else (r.get("region") or "")


def item(r):
    return {"date": date_range(r), "name": r["name"], "where": venue(r), "level": r.get("level") or ""}


def days_word(n):
    return "today" if n <= 0 else "tomorrow" if n == 1 else f"in {n} days"


# ---------------------------------------------------------------- free feeds

def get_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "mtbsa-daily-post"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def read_fire(data):
    """CFS feed -> {district: {iso date: {"rating": str, "ban": bool}}}."""
    out = {}
    for f in data.get("features") or []:
        a = f.get("attributes") or {}
        name = str(a.get("firebandistrict") or "").strip()
        if not name:
            continue
        days = out.setdefault(name, {})
        for i in range(5):
            m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(a.get(f"ratingdate_{i}") or ""))
            if not m:
                continue
            day = f"{m[3]}-{int(m[2]):02d}-{int(m[1]):02d}"
            now = {"rating": str(a.get(f"firedangerrating_{i}") or "No Rating").strip(),
                   "ban": str(a.get(f"tfb{i}") or "").strip().lower().startswith("y")}
            had = days.get(day)
            if had:  # the feed sometimes lists a day twice: keep the worse
                now["ban"] = now["ban"] or had["ban"]
                if rank(had["rating"]) > rank(now["rating"]):
                    now["rating"] = had["rating"]
            days[day] = now
    return out


def rank(rating):
    word = (rating or "").strip().lower().split(" ")[0]
    return RANK.index(word) if word in RANK else 0


def fetch_fire():
    fields = ["firebandistrict"] + [f"{k}_{i}" if k != "tfb" else f"tfb{i}"
                                    for i in range(5) for k in ("ratingdate", "firedangerrating", "tfb")]
    q = urllib.parse.urlencode({"where": "1=1", "outFields": ",".join(fields),
                                "returnGeometry": "false", "f": "json"})
    return read_fire(get_json(f"{CFS}?{q}"))


def read_weather(data):
    """Open-Meteo daily forecast -> {iso date: {"max", "rain", "wind", "code"}}."""
    d = data.get("daily") or {}
    out = {}
    for i, day in enumerate(d.get("time") or []):
        def val(k):
            v = (d.get(k) or [None] * (i + 1))[i]
            return v if v is not None else 0
        out[day] = {"max": round(val("temperature_2m_max")), "rain": round(val("precipitation_sum"), 1),
                    "wind": round(val("wind_speed_10m_max")), "code": int(val("weather_code"))}
    return out


def fetch_weather():
    q = urllib.parse.urlencode({
        "latitude": HILLS[0], "longitude": HILLS[1], "timezone": "Australia/Adelaide", "forecast_days": 7,
        "daily": "weather_code,temperature_2m_max,precipitation_sum,wind_speed_10m_max"})
    return read_weather(get_json(f"{METEO}?{q}"))


def sky(code):
    if code in (0, 1):
        return "Sunny"
    if code == 2:
        return "Partly cloudy"
    if code == 3:
        return "Cloudy"
    if code in (45, 48):
        return "Foggy"
    if code >= 95:
        return "Storms"
    if code in (51, 53, 55, 56, 57, 61, 80):
        return "Showers"
    return "Rain" if code >= 61 else "Cloudy"


# ---------------------------------------------------------------- posts

def finish(post, caption):
    post["caption"] = re.sub(r"\n{3,}", "\n\n", caption.strip()) + "\n\n" + TAGS
    return post


def fire_post(fire, today, pick):
    key = today.isoformat()
    bans, bad = [], []
    for name in HOME_DISTRICTS:
        day = (fire.get(name) or {}).get(key)
        if not day:
            continue
        if day["ban"]:
            bans.append(name)
        if rank(day["rating"]) >= RANK.index("extreme"):
            bad.append((name, day["rating"]))
    if not bans and not bad:
        return None
    where = " and ".join(bans or [n for n, _ in bad])
    if bans:
        title = pick(["Total fire ban today", "Fire ban day: check before you ride",
                      "Fire ban day around Adelaide"])
        kicker = "Fire danger · today"
        what = f"A total fire ban is on today for the {where} district{'s' if len(bans) > 1 else ''}"
    else:
        rating = bad[0][1]
        title = f"{rating} fire danger today"
        kicker = "Fire danger · today"
        what = f"{rating} fire danger today for the {where} district{'s' if len(bad) > 1 else ''}"
    body = (f"{what}. Some parks and forests close on days like this. "
            "Check before you head out, carry plenty of water, and maybe give the trails a miss.")
    return finish({"topic": "fire", "type": "promo", "kicker": kicker, "title": title, "body": body},
                  f"🔥 {what}.\n\n" + pick([
                      "Some parks and forests close on fire ban days, so check before you load up the bike.",
                      "Lots of trails close on days like this. Check the park or forest before you go.",
                  ]) + "\n\nFire bans and ratings: cfs.sa.gov.au\nRace day weather and fire danger: " + SITE)


def hot_post(weather, today, pick):
    w = weather.get(today.isoformat())
    if not w or w["max"] < HOT:
        return None
    title = pick([f"{w['max']}° in the hills today", "Hot one today", f"Scorcher: {w['max']}° today"])
    body = ("If you're riding, go at first light, take more water than you think, "
            "and keep an eye out for snakes on the trail.")
    return finish({"topic": "hot", "type": "promo", "kicker": "Weather · today", "title": title, "body": body},
                  f"🥵 About {w['max']}° in the Adelaide Hills today.\n\n" + pick([
                      "Early laps only! Get out at first light and be home before the heat.",
                      "Dawn patrol kind of day. Ride early, drink lots and watch for snakes.",
                  ]) + f"\n\nTrails, races and race day weather: {SITE} (link in bio)")


def race_post(r, today, pick):
    n = (to_date(r["date"]) - today).days
    when = "Today" if n <= 0 else "Tomorrow"
    lead = pick([f"Race day {'today' if n <= 0 else 'tomorrow'}! 🏁", f"{when}: {r['name']} 🚵",
                 f"Who's racing {'today' if n <= 0 else 'tomorrow'}? 🔥"])
    it = item(r)
    return finish({
        "topic": "race-" + r["id"], "type": "race", "kicker": f"{when} · {r.get('level') or 'Race'}",
        "title": r["name"],
        "items": [{**it, "name": it["where"] or "See the calendar",
                   "where": " · ".join(x for x in (r.get("type"), r.get("ages")) if x)}],
        "body": r.get("summary") or "",
    }, f"{lead}\n\n{r['name']}\n📅 {date_range(r)}" + (f"\n📍 {venue(r)}" if venue(r) else "") +
        f"\n\n{r.get('summary') or ''}\n\n" +
        pick(["Good luck to everyone racing, and say hi if you see us out there!",
              "Go well everyone, and have fun out there.",
              "Spectators welcome: come and cheer!"]) +
        f"\n\nRace info: {SITE} (link in bio)")


def entries_post(opening, closing, today, pick):
    if opening:
        title = pick(["Entries open today", "Entries are open!", "Time to enter"])
        lines = [f"📝 {x['name']} ({date_range(x)})" for x in opening]
        return finish({"topic": "entries-open", "type": "list", "kicker": "Entries open today",
                       "title": title, "items": [item(x) for x in opening[:5]], "more": max(0, len(opening) - 5)},
                      pick(["Entries are open from today 📝", "Set a reminder: entries open today 🗓️",
                            "It's time to enter 🏁"]) + "\n\n" + "\n".join(lines) +
                      f"\n\nEntry links on {SITE} (link in bio). Turn on race alerts there and we'll tell you next time.")
    r = closing[0]
    n = (to_date(r["entries_close"]) - today).days
    title = pick(["Last chance to enter", f"Entries close {days_word(n)}", "Don't miss out"])
    lines = [f"⏰ {x['name']}: entries close {nice(to_date(x['entries_close']))}" for x in closing]
    return finish({"topic": "entries-close", "type": "list", "kicker": f"Entries close {days_word(n)}",
                   "title": title, "items": [item(x) for x in closing[:5]], "more": max(0, len(closing) - 5)},
                  pick(["Last call for entries! ⏰", "Don't leave it too late ⏰", "Entries are closing soon ⏰"]) +
                  "\n\n" + "\n".join(lines) + f"\n\nEntry links: {SITE} (link in bio)")


def list_post(topic, kicker, title, races, intro, outro):
    shown = races[:5]
    lines = [f"📍 {date_range(r)}: {r['name']}" + (f" at {venue(r)}" if venue(r) else "") for r in shown]
    return finish({"topic": topic, "type": "list", "kicker": kicker, "title": title,
                   "items": [item(r) for r in shown], "more": len(races) - len(shown)},
                  intro + "\n\n" + "\n".join(lines) + "\n\n" + outro)


def weekend_post(weather, today, pick):
    sat = today + dt.timedelta(days=(5 - today.weekday()) % 7)
    days = [d for d in (sat, sat + dt.timedelta(days=1)) if d.isoformat() in weather]
    if not days:
        return None
    items, lines = [], []
    for d in days:
        w = weather[d.isoformat()]
        rain = f"{w['rain']} mm rain" if w["rain"] >= 0.5 else "dry"
        items.append({"date": nice(d), "name": f"{sky(w['code'])}, {w['max']}°",
                      "where": f"{rain} · wind up to {w['wind']} km/h", "level": ""})
        lines.append(f"{d:%A}: {sky(w['code']).lower()}, {w['max']}°, {rain}")
    wet = any(weather[d.isoformat()]["rain"] >= 2 for d in days)
    hot = any(weather[d.isoformat()]["max"] >= HOT for d in days)
    tip = ("Wet trails get chewed up fast, so maybe give the dirt a day to dry out." if wet else
           "Get out early before the heat, and take plenty of water." if hot else
           pick(["Looks like a good one for a ride. Where are you heading?",
                 "Prime riding weather. Tag who you're riding with!",
                 "Bikes ready? Tell us your favourite trail below."]))
    return finish({"topic": "weekend-weather", "type": "list", "kicker": "Weekend riding weather",
                   "title": pick(["Weekend trail weather", "How's the weekend looking?", "Weekend ride forecast"]),
                   "items": items, "more": 0},
                  "Adelaide Hills weekend forecast 🌤️\n\n" + "\n".join(lines) + f"\n\n{tip}\n\n"
                  f"Where to ride near Adelaide: {SITE}/where-to-ride (link in bio)")


# Posts about the site's guides and general tips. Each has a few wordings.
EVERGREEN = [
    ("promo-site", "Mountain Biking SA", ["Every SA race. One place.", "Find your next SA race"],
     "Race dates, a simple page for every race, trail guides and a race day checklist. Free for every SA rider.",
     ["Every SA mountain bike race, in one place 🗓️🚵", "Looking for a race? We've got the whole SA calendar 🗓️"],
     "MTB SA is a free race calendar for South Australia, made by a local rider. Find a race, read what it's like in plain English, and tap through to enter.", ""),
    ("promo-beginner", "New to trails?", ["Beginner trails near Adelaide", "Where to start riding"],
     "The easiest places to start, what the trail colours mean, and tips for your first ride.",
     ["New to mountain biking? 🌲", "Just got a mountain bike? 🌲"],
     "We've put together the easiest trails around Adelaide, what the trail colours mean, and tips for your first ride.", "/beginner-trails"),
    ("promo-kids", "Family rides", ["Riding with kids", "Get the kids on the trails"],
     "Kid-friendly trails around Adelaide, and easy ways for kids to start racing in SA.",
     ["Getting the kids into mountain biking? 👨‍👧‍👦🚵", "School holidays sorted 🚵"],
     "Here are the best kid-friendly trails around Adelaide, tips for riding together, and easy ways for kids to start racing.", "/mtb-with-kids"),
    ("promo-racing", "Thinking about racing?", ["Your first race, made easy", "Racing isn't just for pros"],
     "Race types, licences, how entering works and what to bring, in plain English.",
     ["Thinking about your first MTB race? 🏁", "Ever wanted to try a race? 🏁"],
     "Our New to racing guide explains race types, licences, entering and what to bring, for riders and parents.", "/new-to-racing"),
    ("promo-checklist", "Race day", ["Don't forget anything", "Race day packing sorted"],
     "Our free race day checklist has everything to pack, for riders and parents. Print it or save it to your phone.",
     ["Race day packing sorted ✅", "Ever forgotten your shoes on race day? ✅"],
     "Grab our free race day checklist: everything to pack, for riders and the parents who drive them there.", "/race-day-checklist"),
    ("promo-where", "Trail guide", ["Where to ride near Adelaide", "Find a new trail this week"],
     "The best trail parks around Adelaide and further out, what each one is like, and who it suits.",
     ["Bored of the same trails? 🌲", "Where should you ride this week? 🗺️"],
     "Our trail guide covers the parks around Adelaide and beyond, what each one is like and who it suits.", "/where-to-ride"),
    ("promo-groups", "Ride with others", ["Find people to ride with", "Group rides in SA"],
     "Social rides, clubs and women's rides around Adelaide, so you never have to ride alone.",
     ["Want people to ride with? 👋", "Riding's better with mates 👋"],
     "Here are the social rides, clubs and groups around Adelaide that welcome new riders.", "/ride-with-others"),
    ("promo-skills", "Shops and skills", ["Level up your riding", "Bike shops and skills coaching"],
     "Bike shops, servicing and skills coaching around Adelaide, all on one page.",
     ["Want to ride faster and safer? 🛠️", "Bike need some love? 🛠️"],
     "Find bike shops, servicing and skills coaching around Adelaide on our Shops and skills page.", "/shops-and-skills"),
    ("promo-gear", "Gear guide", ["Gear that's worth it", "What gear do you really need?"],
     "The gear that's worth buying, with prices from local shops checked every day.",
     ["Shopping for MTB gear? 🛒", "Not sure what gear to buy? 🛒"],
     "Our gear guide covers what's worth buying, with prices from SA shops that we check every day.", "/gear"),
    ("tip-summer", "Summer riding tip", ["Beat the heat", "Summer riding, done right"],
     "Ride early, take more water than you think, and keep an eye out for snakes. Check the fire danger before you go.",
     ["Summer riding tips ☀️", "It's warming up out there ☀️"],
     "Ride at first light, carry plenty of water, watch for snakes, and check the fire danger before you head out. Some parks close on fire ban days.", "/where-to-ride"),
    ("tip-trail", "Trail tip", ["Share the trail", "Be a trail legend"],
     "Give way to riders coming uphill, say hi to walkers, and leave nothing behind but tyre tracks.",
     ["Quick trail etiquette refresher 🤙", "How to be a trail legend 🤙"],
     "Give way to riders climbing, slow down and say hi to walkers, stay off wet trails, and leave nothing behind but tyre tracks.", "/beginner-trails"),
]


def evergreen_post(e, pick):
    key, kicker, titles, body, leads, text, path = e
    return finish({"topic": key, "type": "promo", "kicker": kicker, "title": pick(titles), "body": body},
                  f"{pick(leads)}\n\n{text}\n\n🔗 {SITE}{path} (link in bio)")


# ---------------------------------------------------------------- choosing

def candidates(races, today, fire, weather, pick):
    """(urgent posts, everyday posts with a weight). Higher weight = comes round more often."""
    urgent, normal = [], []
    if fire:
        p = fire_post(fire, today, pick)
        if p:
            urgent.append(p)
    if weather:
        p = hot_post(weather, today, pick)
        if p:
            urgent.append(p)

    live = [r for r in races if not finished(r, today)]
    sa = sorted((r for r in live if in_sa(r)), key=lambda r: (r["date"], r["name"]))
    for r in sa:
        if (to_date(r["date"]) - today).days <= 1:
            urgent.append(race_post(r, today, pick))
    opening = [r for r in live if to_date(r.get("entries_open")) == today]
    closing = [r for r in live if (d := to_date(r.get("entries_close"))) and 0 <= (d - today).days <= 2]
    closing.sort(key=lambda r: r["entries_close"])
    if opening or closing:
        urgent.append(entries_post(opening, closing, today, pick))

    week = [r for r in sa if (to_date(r["date"]) - today).days <= 7]
    if week:
        normal.append((3, list_post(
            "week", "This week", "Racing this week in SA" if len(week) == 1 else f"{len(week)} races this week in SA",
            week, pick(["Racing in SA this week 🚵🔥", "Here's what's on this week 🏁", "Busy week on the trails 🔥"]),
            f"All the details and entry links: {SITE} (link in bio)")))
    month = [r for r in sa if (to_date(r["date"]) - today).days <= 31]
    if len(month) > len(week):
        normal.append((2, list_post(
            "month", "Next few weeks", pick(["Coming up in SA", "On the calendar", "Plan your next race"]),
            month, pick(["Coming up in SA mountain biking 🗓️", "Get these in the calendar 🗓️"]),
            f"All the details and entry links: {SITE} (link in bio)")))
    if sa and not week:
        r = sa[0]
        n = (to_date(r["date"]) - today).days
        if n <= 120:
            normal.append((1.5, finish({
                "topic": "countdown", "type": "race", "kicker": f"{n} days to go", "title": r["name"],
                "items": [{**item(r), "name": venue(r) or "See the calendar",
                           "where": " · ".join(x for x in (r.get("type"), r.get("ages")) if x)}],
                "body": r.get("summary") or "",
            }, pick([f"{n} days until {r['name']} ⏳", f"Next SA race: {r['name']}, {n} days away ⏳",
                     f"The countdown is on: {n} days ⏳"]) +
                f"\n\n📅 {date_range(r)}" + (f"\n📍 {venue(r)}" if venue(r) else "") +
                f"\n\n{r.get('summary') or ''}\n\nRace info: {SITE} (link in bio)")))
    soon = sorted((r for r in live if (d := to_date(r.get("entries_open"))) and 1 <= (d - today).days <= 14),
                  key=lambda r: r["entries_open"])
    if soon:
        r = soon[0]
        d = to_date(r["entries_open"])
        normal.append((2, list_post(
            "entries-soon", f"Entries open {nice(d)}", pick([f"Entries open soon: {r['name']}", "Get ready to enter"]),
            soon, pick([f"Heads up: entries open {nice(d)} 📝", f"Mark the date: entries open {nice(d)} 📝"]),
            f"Turn on race alerts at {SITE} and we'll tell you the day they open.")))
    if weather and today.weekday() in (3, 4, 5):   # Thu, Fri, Sat
        p = weekend_post(weather, today, pick)
        if p:
            normal.append((4, p))
    for e in EVERGREEN:
        if e[0] == "tip-summer" and today.month not in (11, 12, 1, 2, 3):
            continue
        normal.append((1, evergreen_post(e, pick)))
    return urgent, normal


def choose(urgent, normal, history, today):
    """Urgent first. Otherwise whatever is most overdue, never yesterday's topic."""
    yesterday = history[0].get("topic") if history else None
    # A hot day two days running only gets one post; fire bans and races always do.
    urgent = [p for p in urgent if p["topic"] != yesterday or p["topic"] != "hot"]
    if urgent:
        return urgent[0]
    last = {}
    for p in history:
        d = to_date(p.get("date"))
        if d and p.get("topic") not in last:
            last[p.get("topic")] = d

    def score(wp):
        weight, p = wp
        since = (today - last[p["topic"]]).days if p["topic"] in last else 30
        tie = int(hashlib.sha1(f"{today}{p['topic']}".encode()).hexdigest()[:6], 16) / 0xFFFFFF
        return since * weight + tie

    options = [wp for wp in normal if wp[1]["topic"] != yesterday] or normal
    return max(options, key=score)[1]


def make_post(races, today, history, fire=None, weather=None):
    rng = random.Random(today.isoformat())
    urgent, normal = candidates(races, today, fire, weather, rng.choice)
    post = choose(urgent, normal, history, today)
    post["date"] = today.isoformat()
    post["id"] = f"daily-{today.isoformat()}"
    return post


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", help="daily-posts.json to add today's post to")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--date", help="pretend it's this date (YYYY-MM-DD)")
    args = ap.parse_args()

    today = to_date(args.date) if args.date else dt.datetime.now(ADELAIDE).date()
    state = {"posts": []}
    if args.state and Path(args.state).exists():
        try:
            state = json.loads(Path(args.state).read_text())
        except ValueError:
            pass
    history = [p for p in state.get("posts", []) if p.get("date") != today.isoformat()]
    if not args.dry_run and len(history) < len(state.get("posts", [])):
        print("Today's post was already made, keeping it.")
        return

    feeds = {}
    for name, fn in (("fire", fetch_fire), ("weather", fetch_weather)):
        try:
            feeds[name] = fn()
        except Exception as e:  # a feed being down never stops the post
            print(f"Couldn't get the {name} feed ({e}), leaving it out today.")
    post = make_post(read_races(), today, history, **feeds)
    print(f"Today's post ({post['topic']}): {post['title']}\n\n{post['caption']}")
    if args.state and not args.dry_run:
        state["posts"] = [post] + history[:KEEP - 1]
        Path(args.state).write_text(json.dumps(state, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
