"""Electricity prices from Octopus Energy, a supplier in Great Britain, so that nobody has to type them in.

It only reads. The user's key is needed to find out which tariffs they have. The prices of those are public.
"""
import base64
import http.client
import json
import re
import sqlite3
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from bisect import bisect_right
from contextlib import suppress
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import db, drive, history, household

URL = "https://api.octopus.energy/v1"
ZONE = ZoneInfo("Europe/London")
TIMEOUT = 30
PAGE = 1500  # the most they give at once
FOREVER = 1 << 40
BEFORE_DAYS = 100  # how far back to look for the day on which the first tariff that matters began
MANY_PRICES = 6  # more than this in one day are not worth listing as hours
CHECK_SECONDS = 86400
RETRY_SECONDS = 3600
SOON_SECONDS = 5 * 3600  # prices of the next day are there in the afternoon, well before the known ones end
INTELLIGENT = "23:30", "05:30"  # if the description does not say it
MOST_PAGES = 100
SLOT = 1800
BILLED_DAYS = 14  # how many days to ask about at once
BILLED_FIRST = 200  # and how many at most the first time
GIVE_UP_DAYS = 30  # a day that is still missing after this long will not come any more
NO_LIST = {"KT-GB-4301", "KT-GB-4302", "KT-GB-4303", "KT-GB-4304"}  # no such tariff on that day, or not with a list
BILLED_AGAIN = 10  # days that are asked about again, because a bill can still be corrected
SHORT = 60  # minutes: a day that differs this little from the next price is given to it
STRANGE = "Octopus gave an answer that was not expected."

_opener = urllib.request.build_opener(drive.NoRedirects)


class Problem(Exception):
    """Something the user can read and act on."""


class Offline(Problem):
    """No answer, or one that says to try again later."""


class NoAccess(Problem):
    """The key does not work, or no longer."""


# ---- Asking
def _send(path, query=None, body=None, headers=None):
    url = URL + path + ("?" + urllib.parse.urlencode(query) if query else "")
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data, {"User-Agent": "ecoflow-insights", "Accept": "application/json",
                                                 **({"Content-Type": "application/json"} if data else {}), **(headers or {})})
    try:
        with _opener.open(request, timeout=TIMEOUT) as answer:
            return json.loads(answer.read())
    except urllib.error.HTTPError as error:
        with error:
            if error.code in (401, 403):
                raise NoAccess("Octopus does not accept this key.") from None
            if error.code == 429 or error.code >= 500:
                raise Offline("Octopus is busy right now.") from None
            raise _Refused(error.code) from None
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise Offline("Octopus could not be reached. Is this computer online?") from error


class _Refused(Problem):
    def __init__(self, status):
        super().__init__(f"{STRANGE[:-1]} (error {status}).")


class _NotForThisTariff(Problem):
    """A question that makes no sense for the tariff someone has."""


def _graph(query, variables=None, token=None):
    answer = _send("/graphql/", body={"query": query, "variables": variables or {}}, headers={"Authorization": token} if token else None)
    if answer.get("errors"):
        about = [e.get("extensions") or {} for e in answer["errors"]]
        if all(a.get("errorCode") in NO_LIST for a in about):
            raise _NotForThisTariff(STRANGE)
        raise NoAccess("Octopus does not accept this key.") if {a.get("errorType") for a in about} & {"VALIDATION", "AUTHORIZATION"} else \
            Offline("Octopus could not answer right now.")
    return answer["data"]


def _token(key):
    """A short-lived one, for the questions that do not take the key itself."""
    return _graph("mutation ($key: String!) { obtainKrakenToken(input: {APIKey: $key}) { token } }", {"key": key})["obtainKrakenToken"]["token"]


def _accounts(key):
    """The numbers of the accounts this key belongs to."""
    return [account["number"] for account in _graph("{ viewer { accounts { number } } }", token=_token(key))["viewer"]["accounts"]]


def _moment(text, otherwise):
    return int(datetime.fromisoformat(text).timestamp()) if text else otherwise


def agreements(key, now, connected=False):
    """Which tariffs the home has and had: the account's number, and [(direction, tariff code, from, until)].

    connected: also if they all have ended, because then their prices have to end too.
    """
    key = key.strip()
    if not re.fullmatch(r"sk_[A-Za-z]+_\w{8,}", key):  # so that something else that was copied goes nowhere
        raise Problem("This does not look like a key from Octopus. It starts with sk_live_.")
    login = {"Authorization": "Basic " + base64.b64encode(f"{key}:".encode()).decode()}
    ended = []
    for number in _accounts(key):
        found = []
        for home in _send(f"/accounts/{urllib.parse.quote(number)}/", headers=login)["properties"]:
            left = _moment(home.get("moved_out_at"), FOREVER)
            for meter in home.get("electricity_meter_points", []):
                parts = [("export" if meter.get("is_export") else "import", a["tariff_code"], _moment(a["valid_from"], 0),
                          min(left, _moment(a.get("valid_to"), FOREVER))) for a in meter.get("agreements", [])]
                parts = sorted((p for p in parts if p[2] < p[3]), key=lambda p: p[2])
                if any(start <= now < end for _, _, start, end in parts):
                    found.append(parts)
                elif parts:
                    ended.append((parts[0][0], parts[-1][3], number, parts))
        for direction in "import", "export":
            if len({tuple(parts) for parts in found if parts[0][0] == direction}) > 1:
                raise Problem("You have more than one electricity meter with Octopus, and it is not clear which one belongs to "
                              "the battery. Please enter your prices yourself.")
        if any(parts[0][0] == "import" for parts in found):
            over = [e for e in ended if e[0] == "export" and e[2] == number]
            if connected and over and not any(parts[0][0] == "export" for parts in found):  # only selling has ended
                found.append(max(over, key=lambda e: e[1])[3])
            return number, [part for parts in found for part in parts]
    last = {direction: max((e for e in ended if e[0] == direction), key=lambda e: e[1], default=None) for direction in ("import", "export")}
    if connected and last["import"]:
        return last["import"][2], [part for e in last.values() if e for part in e[3]]
    raise Problem("This account has no electricity from Octopus at the moment.")


# ---- Prices
class Course:
    """How a price goes over time: [(from, until, price)] in pounds."""

    def __init__(self, rows):
        # The same price can be there twice, for those who pay by direct debit and for the few who do not
        self.parts = sorted((_moment(r["valid_from"], 0), _moment(r["valid_to"], FOREVER), round(r["value_inc_vat"] / 100, 8))
                            for r in rows if r.get("payment_method") in (None, "DIRECT_DEBIT"))
        self.debit = any(r.get("payment_method") == "NON_DIRECT_DEBIT" for r in rows)  # whether others pay another price
        self._starts = [part[0] for part in self.parts]

    def at(self, ts):
        i = bisect_right(self._starts, ts) - 1
        return self.parts[i][2] if i >= 0 and ts < self.parts[i][1] else None

    def during(self, start, end):
        """The parts of this time, or [] if any of it is not known."""
        found, ts = [], start
        for a, b, price in self.parts[max(0, bisect_right(self._starts, start) - 1):]:
            if ts >= end or a > ts:
                break
            if b > ts:
                found.append((ts, min(b, end), price))
                ts = b
        return found if ts >= end else []


def _course(product, code, kind, start):
    rows, page = [], 1
    while True:
        try:
            answer = _send(f"/products/{product}/electricity-tariffs/{code}/{kind}/",
                           {"page_size": PAGE, "page": page, "period_from": datetime.fromtimestamp(start, ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%MZ")})
        except _Refused:  # it has another kind of price
            return Course([])
        rows += answer["results"]
        if not answer.get("next") or not answer["results"]:  # not to be followed as it is: it can lead to another address
            return Course(rows)
        page += 1
        if page > MOST_PAGES:
            raise Problem(STRANGE)


def _minutes(text):
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def _hours(product, description):
    """When the night price of a tariff counts, if that is known. With older night meters it differs per home."""
    said = re.search(r"between (\d\d:\d\d)\s*(?:-|–|and)\s*(\d\d:\d\d)", description or "")
    if said:
        return said.groups()
    return INTELLIGENT if re.match("IOG|INTELLI", product) else None


def _pattern(day, standard, by_day, by_night, hours):
    """The prices of one day as ((from, until, price), ...) in minutes, or None if not all of it is known."""
    start, end = history.day_bounds(day, ZONE.key)
    parts = standard.during(start, end)
    if parts:
        def minute(ts):
            local = datetime.fromtimestamp(ts, ZONE)
            return local.hour * 60 + local.minute
        parts = [(minute(a), minute(b) if b < end else 1440, price) for a, b, price in parts]
    else:
        light, dark = by_day.at(start + 43200), by_night.at(start + 43200)
        if light is None or dark is None or not hours:
            return None
        a, b = map(_minutes, hours)
        parts = [(0, a, light), (a, b, dark), (b, 1440, light)] if a < b else [(0, b, dark), (b, a, light), (a, 1440, dark)]
    joined = []
    for a, b, price in parts:
        if a == b:
            continue
        if joined and joined[-1][2] == price:
            joined[-1] = joined[-1][0], b, price
        else:
            joined.append((a, b, price))
    return tuple(joined)


def _rates(pattern):
    """The same as the hours that someone would type in: the price that counts longest is the one for all other times."""
    longest = {}
    for a, b, price in pattern:
        longest[price] = longest.get(price, 0) + b - a
    base = max(longest, key=longest.get)
    parts = [part for part in pattern if part[2] != base]
    if len(parts) > 1 and parts[0][0] == 0 and parts[-1][1] == 1440 and parts[0][2] == parts[-1][2]:  # across midnight
        parts = [*parts[1:-1], (parts[-1][0], parts[0][1], parts[0][2])]
    clock = lambda minute: f"{minute // 60:02}:{minute % 60:02}"

    def label(a, b, price):
        if price > base:
            return "Peak"
        return "Night" if a <= 180 < b or a > b and 180 < b else "Off-peak"

    return [*({"label": label(*part), "price_per_kwh": part[2], "from": clock(part[0]), "to": clock(part[1])} for part in parts),
            {"label": "Day" if parts else "Standard", "price_per_kwh": base}]


def _apart(a, b):
    """For how many minutes of the day these two patterns have another price."""
    return sum(max(0, min(end, stop) - max(start, begin)) for start, end, price in a for begin, stop, other in b if price != other)


def tariffs(found, since, now, earliest=None):
    """Everything about these agreements that matters for a recording from `since` on, or from the day `earliest`.

    Returns the tariffs as in a setup document, for those that change all the time {key: [(from, until, price)]}, and what
    the user should know about them.
    """
    today = datetime.fromtimestamp(now, ZONE).date()
    earliest = earliest or datetime.fromtimestamp(since, ZONE).date() - timedelta(days=BEFORE_DAYS)
    result, changing, notes = [], {}, []
    for direction, code, start, end in found:
        begin = max(datetime.fromtimestamp(start, ZONE).date(), earliest)
        # Should one ever end in the middle of a day, that day belongs to the next one
        last = None if end == FOREVER else datetime.fromtimestamp(end, ZONE).date() - timedelta(days=1)
        if last and last < begin:
            continue
        product = re.fullmatch(r"E-\w+?-(.+)-[A-P]", code)
        if not product:
            raise Problem(f"The tariff {code} is of a kind that is not known here. Please enter your prices yourself.")
        product = product[1]
        about = _send(f"/products/{product}/")
        since_ts = history.day_bounds(begin, ZONE.key)[0]
        standard, by_day, by_night, standing = (_course(product, code, kind, since_ts) for kind in (
            "standard-unit-rates", "day-unit-rates", "night-unit-rates", "standing-charges"))
        hours = _hours(product, about.get("description"))
        if by_day.parts and not hours:
            raise Problem(f"{about['display_name']} has a cheaper night, but Octopus does not say when it begins for your meter. "
                          "Please enter your prices yourself.")

        if direction == "import" and not standing.parts:
            raise Problem(f"Octopus gives no standing charge for {about['display_name']}. Please enter your prices yourself.")
        if standard.debit or by_day.debit:
            notes.append(f"{about['display_name']} has another price for those who do not pay by direct debit. This is the one with it.")

        # Every day from the first to the last that anything is known about, which can be a price that starts next month
        final = max([today, begin, *(datetime.fromtimestamp(c.parts[-1][0], ZONE).date() for c in (standard, by_day, by_night, standing) if c.parts)])
        days, charge = [], None if direction == "import" else 0
        for n in range((min(final, last or final) - begin).days + 1):
            day = begin + timedelta(days=n)
            noon = history.day_bounds(day, ZONE.key)[0] + 43200
            charge = standing.at(noon) if standing.at(noon) is not None else charge
            pattern = _pattern(day, standard, by_day, by_night, hours)
            if pattern and charge is not None:  # or what is known about that day already stays
                days.append((day, pattern, charge))
        if not days:
            if begin > today:
                continue  # signed, but its prices are not there yet
            raise Problem(f"Octopus gives no prices for {about['display_name']}. Please enter your prices yourself.")

        changes = sum(a[1] != b[1] for a, b in zip(days, days[1:]))
        dynamic = about.get("is_tracker") or changes > 2 + len(days) / 7 or any(len({p[2] for p in d[1]}) > MANY_PRICES for d in days)
        runs = []
        for day, pattern, charge in days:
            what = None if dynamic else pattern, charge
            if not runs or runs[-1][1] != what:
                # A new price can begin at half past midnight. That one day is not worth a tariff of its own.
                if not dynamic and len(runs) > 1 and day - runs[-1][0] == timedelta(days=1) and runs[-1][1][1] == charge \
                        and _apart(runs[-1][1][0], pattern) <= SHORT:
                    day = runs.pop()[0]
                runs.append((day, what))
        for (day, (pattern, charge)), following in zip(runs, [*runs[1:], None]):
            until = following[0] - timedelta(days=1) if following else last
            key = f"octopus-{direction}-{day}"
            result.append({"key": key, "name": about["display_name"], "direction": direction, "valid_from": day.isoformat(),
                           **({"valid_to": until.isoformat()} if until else {}), "timezone": ZONE.key,
                           "standing_charge_per_day": charge, **({"dynamic": True} if dynamic else {}),
                           "rate": [] if dynamic else _rates(pattern)})
            if dynamic:
                first = max(history.day_bounds(day, ZONE.key)[0], since - 86400)
                stop = history.day_bounds(until, ZONE.key)[1] if until else FOREVER
                stop = min(stop, history.day_bounds(final, ZONE.key)[1])  # the last one can be without an end
                changing[key] = [(max(a, first), min(b, stop), price) for a, b, price in standard.parts if b > first and a < stop]
    # One that ended before the recording began is of no use, and next to the current one it only looks like a mistake
    began = datetime.fromtimestamp(since, ZONE).date().isoformat()
    result = [t for t in result if t.get("valid_to", "9999") >= began]
    return result, {key: prices for key, prices in changing.items() if any(t["key"] == key for t in result)}, list(dict.fromkeys(notes))


# ---- Extra cheap half-hours
def has_extra(code):
    """Whether the home gets the night price at other times too, while Octopus charges the car."""
    return bool(re.match(r"E-\w+?-(IOG|INTELLI-(?!FLUX))", code))


def days_with_extra(found, first, last):
    """The whole days from first to last on which a tariff counted that has them, with its code: {day: code}.

    Octopus refuses to answer about others.
    """
    days = {}
    for direction, code, start, end in found:
        if direction == "import" and has_extra(code):
            begin = datetime.fromtimestamp(start, ZONE).date()
            if history.day_bounds(begin, ZONE.key)[0] < start:
                begin += timedelta(days=1)
            until = last if end == FOREVER else min(last, datetime.fromtimestamp(end, ZONE).date() - timedelta(days=1))
            begin = max(begin, first)
            days |= {begin + timedelta(days=n): code for n in range((until - begin).days + 1)}
    return dict(sorted(days.items()))


def billed(key, account, days):
    """In which half-hours of these days the home was billed the night price: {day: {moment, ...}}.

    That settles what nobody else can know: a boost does not count, and neither does what goes over the car's six hours a
    day. A day is None if Octopus has no such list for it, and left out if the list is not complete, or not there yet.
    """
    token, found = _token(key), {}
    parts = []
    for day in days:
        # Not two tariffs at once: if one of them has no such list, there is no answer about the other either
        if not parts or len(parts[-1]) == BILLED_DAYS or parts[-1][-1] + timedelta(days=1) != day or days[day] != days[parts[-1][-1]]:
            parts.append([])
        parts[-1].append(day)
    for part in parts:
        bounds = {day: history.day_bounds(day, ZONE.key) for day in part}
        periods = [{side: datetime.fromtimestamp(ts, ZONE).isoformat() for side, ts in zip(("start", "end"), bounds[day])} for day in part]
        try:
            answer = _graph("query ($account: String!, $periods: [DateTimeRangeInput]!) { gbrCostOfUsage(accountNumber: $account, periods: $periods) "
                            "{ periods { intervals { period { start end } bandSubcategory } } } }", {"account": account, "periods": periods}, token)
        except _NotForThisTariff:
            found |= dict.fromkeys(part)
            continue
        there, night = set(), set()
        for period in answer["gbrCostOfUsage"]["periods"]:
            for interval in period["intervals"]:
                start, end = (_moment(interval["period"][side], None) for side in ("start", "end"))
                if end - start == SLOT:  # the day price of the home is always there, the night price only if it counted
                    {"ECO7_DAY": there, "ECO7_NIGHT": night}.get(interval["bandSubcategory"], set()).add(start)
        for day, (start, end) in bounds.items():
            if there.issuperset(range(start, end, SLOT)):
                found[day] = {ts for ts in night if start <= ts < end}
    return found


OURS = "tariff_id IN (SELECT id FROM tariff WHERE key LIKE 'octopus-import-%' AND NOT dynamic)"


def count_extra(conn):
    return conn.execute(f"SELECT count(*) FROM tariff_price WHERE {OURS}").fetchone()[0]


def store_extra(conn, found):
    """Keep the half-hours with the night price at another time, instead of what was known about these days.

    With the night price of the tariff itself: a bill that is rounded in another way must not make it a third price.
    """
    with conn:
        for day in found:
            conn.execute(f"DELETE FROM tariff_price WHERE {OURS} AND start_ts >= ? AND start_ts < ?", history.day_bounds(day, ZONE.key))
        book = household.PriceBook(conn)
        lowest = dict(conn.execute("SELECT key, min(price_per_kwh) FROM tariff JOIN tariff_rate ON tariff_id = tariff.id GROUP BY key").fetchall())
        for ts in sorted(ts for moments in found.values() for ts in moments):
            usual = book.at("import", ts)
            if usual and is_ours(usual.tariff) and usual.label != household.DYNAMIC and usual.per_kwh > lowest[usual.tariff]:
                conn.execute("INSERT INTO tariff_price (tariff_id, start_ts, end_ts, price_per_kwh) "
                             "VALUES ((SELECT id FROM tariff WHERE key = ?), ?, ?, ?)", (usual.tariff, ts, ts + SLOT, lowest[usual.tariff]))


# ---- Putting them with what is there
def is_ours(key):
    return key.startswith(household.OCTOPUS)


def merge(document, new, connected=False):
    """The setup document with these tariffs in it, and the names of those that they replace.

    What was filled in for the time before stays, and so do prices for after the last agreement. In between, only what
    Octopus says counts. connected: whatever else is there was added since, such as the prices of the next supplier. If they
    begin too early they are not removed, but begin when Octopus ends.
    """
    document = document or {"home": {"name": "Home", "timezone": ZONE.key, "currency": "GBP"}, "tariff": [], "asset": []}
    if document["home"]["currency"] != "GBP":
        if document["tariff"]:
            raise Problem(f"Your prices are in {document['home']['currency']}, and those of Octopus are in pounds.")
        document = {**document, "home": {**document["home"], "currency": "GBP"}}
    first, last, said = {}, {}, {tariff["key"]: tariff for tariff in new}
    for tariff in new:
        first[tariff["direction"]] = min(tariff["valid_from"], first.get(tariff["direction"], "9999"))
        last[tariff["direction"]] = max(tariff.get("valid_to", "9999"), last.get(tariff["direction"], ""))
    alone = lambda tariff: {"home": document["home"], "tariff": [tariff]}
    kept, replaced = [], []
    for tariff in document["tariff"]:
        begin = first.get(tariff["direction"])
        if begin and begin <= tariff["valid_from"] <= last[tariff["direction"]]:
            end = last[tariff["direction"]]
            if connected and tariff["key"] not in said and not is_ours(tariff["key"]) and end < tariff.get("valid_to", "9999"):
                kept.append({**tariff, "valid_from": (date.fromisoformat(end) + timedelta(days=1)).isoformat()})
                continue
            # One that came from Octopus can have been corrected by hand while there was no connection
            if tariff["key"] not in said or not household.same(alone(tariff), alone(said[tariff["key"]])):
                replaced.append(tariff)
            continue
        if begin and tariff["valid_from"] < begin <= tariff.get("valid_to", "9999"):
            tariff = {**tariff, "valid_to": (date.fromisoformat(begin) - timedelta(days=1)).isoformat()}
            replaced.append(tariff)
        kept.append(tariff)
    return {**document, "tariff": kept + new}, list(dict.fromkeys(t["name"] if t["name"] != t["key"] else "your own prices" for t in replaced))


def store(conn, new, changing, connected=False, since=None):
    """Save them. Whoever has the form open at that moment is told, as with any other change."""
    before = household.document(conn)
    after, _ = merge(before, new, connected)
    if since:  # nor is one that was stored earlier
        began = datetime.fromtimestamp(since, ZONE).date().isoformat()
        after["tariff"] = [t for t in after["tariff"] if not is_ours(t["key"]) or t.get("valid_to", "9999") >= began]
    if before is None or not household.same(before, after):  # or whoever has the form open would be disturbed every day
        household.save(conn, after, household.revision(before), replace=True)
    for key, prices in changing.items():
        household.store_prices(conn, key, prices)


# ---- The connection
class Octopus:
    """One per database, in the dashboard's process. Looks once a day whether something changed."""

    def __init__(self, path):
        self.path = db.located(path)
        self.file = self.path.with_name(f"{self.path.stem}-octopus.json")
        self._lock = threading.Lock()  # held while asking Octopus and saving what it said
        self._state = {}
        with suppress(OSError, ValueError, TypeError):
            self._state = dict(json.loads(self.file.read_text("utf-8")))

    def _save(self, **changes):
        state = {**self._state, **changes}
        db.write_private(self.file, state)  # if that fails, there is no connection that would be gone after a restart
        self._state = state

    @property
    def connected(self):
        return bool(self._state.get("key"))

    def _find(self, key, earliest=None):
        """earliest: the first day it was used for, if it is connected already. Readings from before that can have come back
        from a backup, but nobody agreed to other prices for those."""
        now = int(time.time())
        conn = db.connect_readonly(self.path)
        try:
            since = history.first_reading(conn) or now
        finally:
            conn.close()
        try:
            number, found = agreements(key, now, connected=bool(earliest))
            return number, found, *tariffs(found, since, now, earliest and date.fromisoformat(earliest))
        except Problem:
            raise
        except Exception:  # an answer nobody thought of
            traceback.print_exc()
            raise Problem(STRANGE) from None

    def _add_extra(self, conn, key, account, found):
        """Returns how many extra cheap half-hours there are, or None if the home does not get any, and until when that is settled."""
        now, since = int(time.time()), history.first_reading(conn)
        if not since or not any(direction == "import" and has_extra(code) for direction, code, _, _ in found):
            return None, None
        last = datetime.fromtimestamp(now, ZONE).date() - timedelta(days=1)
        first = max(datetime.fromtimestamp(since, ZONE).date(), last - timedelta(days=BILLED_FIRST))
        settled = self._state.get("billed_until")
        if count_extra(conn) < (self._state.get("extra") or 0):  # the database lost some
            settled = None
        if settled:
            settled = min(date.fromisoformat(settled), last)
            first = max(first, settled - timedelta(days=BILLED_AGAIN))
        days = days_with_extra(found, first, last)
        answer = billed(key, account, days)
        if days and all(day in answer and answer[day] is None for day in days) and not count_extra(conn):
            return None, None  # there is no such list for this tariff
        store_extra(conn, {day: moments for day, moments in answer.items() if moments is not None})
        for day in days:  # up to the first day that is still missing, unless that has been so for long
            if day not in answer and day > last - timedelta(days=GIVE_UP_DAYS):
                break
            settled = max(settled or day, day)
        return count_extra(conn), settled and settled.isoformat()

    def look(self, key):
        """What connecting would do, for the user to agree on. Nothing is saved, not even the key."""
        _, _, new, _, notes = self._find(key)
        conn = db.connect_readonly(self.path)
        try:
            _, replaced = merge(household.document(conn), new)
        finally:
            conn.close()
        return {"tariffs": new, "replaced": replaced, "notes": notes}

    def connect(self, key):
        with self._lock:
            try:
                self._update(key.strip())
            except OSError as error:
                raise Problem(f"This computer could not save it: {error.strerror or 'the disk may be full'}.") from None

    def refuse_changes(self, conn, data):
        """Prices that are filled in elsewhere while there is a connection would be gone after the next look."""
        now = household.document(conn) or {"tariff": []}
        home = data.get("home") if isinstance(data, dict) else None
        if self.connected and home and (home.get("currency") != (now.get("home") or home)["currency"] or not household.same(
                *({"home": home, "tariff": d.get("tariff", [])} for d in (now, data)))):
            raise Problem("Your prices come from Octopus. To change them yourself, disconnect Octopus under Electricity prices first.")

    def disconnect(self):
        """The prices stay, and can be changed by hand from then on."""
        with self._lock:
            self._state = {}
            for file in self.file, self.file.with_name(f"{self.file.name}.new"):  # that one after a power cut
                file.unlink(missing_ok=True)

    def _update(self, key, earliest=None):
        number, found, new, changing, _ = self._find(key, earliest)
        conn = db.connect(self.path)
        try:
            store(conn, new, changing, bool(earliest), history.first_reading(conn))
            try:
                extra, billed_until = self._add_extra(conn, key, number, found)
                problem = None
            except (Problem, sqlite3.Error) as error:  # the prices themselves are there, and that matters most
                extra, billed_until, problem = self._state.get("extra"), self._state.get("billed_until"), str(error)
            except Exception:
                traceback.print_exc()
                extra, billed_until, problem = self._state.get("extra"), self._state.get("billed_until"), STRANGE
        finally:
            conn.close()
        now = datetime.now(ZONE).date().isoformat()
        current = [t for t in new if t["direction"] == "import" and t["valid_from"] <= now <= t.get("valid_to", "9999")]
        ended = {t["key"] for t in new if t.get("valid_to", "9999") < now}
        until = max((prices[-1][1] for key_, prices in changing.items() if prices and key_ not in ended), default=None)
        earliest = earliest or min((t["valid_from"] for t in new), default=now)
        self._save(key=key, account=number, earliest=earliest, tariff=current[0]["name"] if current else None, until=until,
                   extra=extra, billed_until=billed_until, checked_at=int(time.time()),
                   error=problem and {"at": int(time.time()), "text": f"The extra cheap half-hours could not be looked up. {problem}", "reconnect": False})

    def due(self, now):
        state = self._state
        if not self.connected:
            return False
        error = state.get("error")
        if error:
            return not error["reconnect"] and not 0 <= now - error["at"] < RETRY_SECONDS
        since = now - (state.get("checked_at") or 0)
        ending = state.get("until") and state["until"] - now < SOON_SECONDS and since >= RETRY_SECONDS
        return bool(ending) or not 0 <= since < CHECK_SECONDS

    def check(self):
        with self._lock:
            if not self.connected:
                return
            try:
                self._update(self._state["key"], self._state["earliest"])
            except NoAccess:
                self._failed("Octopus no longer accepts the key.", True)
            except Problem as error:
                self._failed(str(error))
            except household.Conflict:
                self._failed("Your prices were being changed at the same time.")
            except (household.SetupError, sqlite3.Error, RuntimeError, OSError) as error:
                self._failed(f"The prices could not be saved: {getattr(error, 'strerror', None) or error}")  # not with the name of a file
            except Exception:  # an answer nobody thought of
                traceback.print_exc()
                self._failed(STRANGE)

    def _failed(self, text, reconnect=False):
        error = {"at": int(time.time()), "text": text, "reconnect": reconnect}
        try:
            self._save(error=error)
        except OSError:
            self._state = {**self._state, "error": error}  # or it would try again every minute

    def run(self, stop=None):
        stop = stop or threading.Event()
        while not stop.wait(60):
            if self.due(time.time()):
                self.check()

    def status(self):
        state = self._state
        return {"connected": self.connected, **{name: state.get(name) for name in ("account", "tariff", "extra", "checked_at", "error")}}
