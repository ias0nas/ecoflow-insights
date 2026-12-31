"""Just enough of Octopus Energy to find out which tariffs someone has, and what they cost."""
import base64
import json
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

KEY = "sk_test_abcdefgh"


def rate(price, start, end=None, payment=None):
    return {"value_exc_vat": price / 1.05, "value_inc_vat": price, "valid_from": start, "valid_to": end, "payment_method": payment}


def nights(start, days, night, day, hours=("00:30:00", "05:30:00")):
    """A cheaper price every night, in winter, when the clock in Britain is that of UTC."""
    first, found = datetime.fromisoformat(start), []
    for n in range(days):
        date, following = (f"{first + timedelta(days=i):%Y-%m-%d}" for i in (n, n + 1))
        found += [rate(night, f"{date}T{hours[0]}Z", f"{date}T{hours[1]}Z"), rate(day, f"{date}T{hours[1]}Z", f"{following}T{hours[0]}Z")]
    return found


class FakeOctopus(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}/v1"
        self.key = KEY
        self.homes = []
        self.products = {}  # code: (name, description, {kind of price: rates}, more about it)
        self.log = []  # (path, query) of every request
        self.extra = {}  # the start of a half-hour in which the home gets the night price too: what it is, in pence
        self.billing = "ok"  # or "unsupported", or the code of an error
        self.missing = set()  # days, as text, without a bill
        self.failing = None  # the status of every answer, or 0 for none at all

    def agree(self, *agreements, export=False, moved_out=None):
        """A meter with these agreements, as (product, from, until), at the newest home."""
        meter = {"mpan": str(len(self.log)), "is_export": export, "meters": [], "agreements": [
            {"tariff_code": f"E-1R-{product}-P", "valid_from": start, "valid_to": end} for product, start, end in agreements]}
        if moved_out or not self.homes:
            self.homes.append({"moved_in_at": "2020-01-01T00:00:00Z", "moved_out_at": moved_out, "address_line_1": "1 Secret Street",
                               "electricity_meter_points": []})
        self.homes[-1]["electricity_meter_points"].append(meter)

    def sell(self, code, name, description="", more=None, **kinds):
        self.products[code] = name, description, {kind.replace("_", "-"): rates for kind, rates in kinds.items()}, more or {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def failed(self):
        failing = self.server.failing
        if failing == 0:
            self.close_connection = True
            self.connection.close()
        elif failing:
            self.answer(failing, {"detail": "no"})
        return failing is not None

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.log.append((self.path, None))
        if self.failed():
            return
        assert self.path == "/v1/graphql/"
        if "obtainKrakenToken" in asked["query"]:
            if asked["variables"]["key"] != self.server.key:
                return self.answer(200, {"data": {"obtainKrakenToken": None}, "errors": [{"message": "Invalid data.", "extensions": {"errorType": "VALIDATION"}}]})
            return self.answer(200, {"data": {"obtainKrakenToken": {"token": "token"}}})
        assert self.headers["Authorization"] == "token"
        if "gbrCostOfUsage" in asked["query"]:
            return self.costs(**asked["variables"])
        assert "viewer" in asked["query"]
        self.answer(200, {"data": {"viewer": {"accounts": [{"number": "A-1234ABCD"}]}}})

    def costs(self, account, periods):
        """As the real one answered on 30 December 2026: the day price is always there, the night price only when it counts."""
        assert account == "A-1234ABCD" and len(periods) <= 14
        self.server.log.append(("costs", (periods[0]["start"][:10], periods[-1]["start"][:10])))
        moment = lambda text, otherwise=None: datetime.fromisoformat(text).timestamp() if text else otherwise
        covered = [(moment(a["valid_from"]), moment(a["valid_to"], 1e12)) for home in self.server.homes for meter in home["electricity_meter_points"]
                   for a in meter["agreements"] if "-IOG" in a["tariff_code"]]  # not the older ones, that begin with INTELLI
        whole = all(any(a <= moment(p["start"]) and moment(p["end"]) <= b for a, b in covered) for p in periods)
        if self.server.billing != "ok" or not whole:
            code = {"ok": "KT-GB-4303", "unsupported": "KT-GB-4303"}.get(self.server.billing, self.server.billing)
            return self.answer(200, {"data": None, "errors": [{"message": "no", "extensions": {"errorType": "APPLICATION", "errorCode": code}}]})
        found = []
        for period in periods:
            ts, end = (int(datetime.fromisoformat(period[side]).timestamp()) for side in ("start", "end"))
            intervals = []
            while ts < end and period["start"][:10] not in self.server.missing:
                local = datetime.fromtimestamp(ts, ZoneInfo("Europe/London"))
                night = 8 if local.hour * 60 + local.minute >= 1410 or local.hour * 60 + local.minute < 330 else self.server.extra.get(ts)
                for band, rate in ("ECO7_DAY", 30), ("ECO7_NIGHT", night), ("EV_DEVICE_OFF_PEAK", 8), ("EV_DEVICE_PEAK", 30), ("HP_DEVICE", 7), ("STANDARD", 12):
                    if rate is not None:
                        intervals.append({"period": {"start": local.isoformat(), "end": datetime.fromtimestamp(ts + 1800, local.tzinfo).isoformat()},
                                          "rateApplied": f"{rate:.5f}", "bandSubcategory": band})
                ts += 1800
            found.append({"intervals": intervals})
        self.answer(200, {"data": {"gbrCostOfUsage": {"periods": found}}})

    def do_GET(self):
        url = urlsplit(self.path)
        query = {name: values[0] for name, values in parse_qs(url.query).items()}
        self.server.log.append((url.path, query))
        if self.failed():
            return
        parts = url.path.strip("/").split("/")[1:]
        if parts[0] == "accounts":
            if self.headers["Authorization"] != "Basic " + base64.b64encode(f"{self.server.key}:".encode()).decode():
                return self.answer(401, {"detail": "Authentication credentials were not provided."})
            return self.answer(200, {"number": parts[1], "properties": self.server.homes})
        assert "Authorization" not in self.headers  # the prices are public, so they do not get the key
        name, description, kinds, more = self.server.products[parts[1]]
        if len(parts) == 2:
            return self.answer(200, {"code": parts[1], "display_name": name, "description": description, **more})
        found = kinds.get(parts[4])
        if found is None:
            return self.answer(400, {"detail": "This tariff has other rates."})
        since = datetime.fromisoformat(query["period_from"])
        found = [r for r in found if not r["valid_to"] or datetime.fromisoformat(r["valid_to"]) > since]
        size, page = int(query["page_size"]), int(query["page"])
        assert size <= 1500
        self.answer(200, {"count": len(found), "next": "http://elsewhere.example/" if len(found) > size * page else None,
                          "results": sorted(found, key=lambda r: r["valid_from"], reverse=True)[size * (page - 1):size * page]})


def start():
    server = FakeOctopus()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
