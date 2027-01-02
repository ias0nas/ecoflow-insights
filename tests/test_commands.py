"""The commands as people type them, with a battery that only exists here."""
import re
import threading
from pathlib import Path

import pytest

from ecoflow_insights import cli, db, discovery, logger, service, update, web
from ecoflow_insights.discovery import Found

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture
def run(tmp_path, capsys, monkeypatch):
    for name in ("DB", "HOST", "PORT", "SERIAL", "INTERVAL", "WEB_PORT"):
        monkeypatch.delenv(f"ECOFLOW_{name}", raising=False)

    def command(name, *args, database=True):
        capsys.readouterr()  # what an earlier one said
        cli.main([name, *map(str, args), *(["--db", str(tmp_path / "x.db")] if database else [])])
        return capsys.readouterr().out

    return command


def fails(run, *args, **options):
    with pytest.raises(SystemExit) as stopped:
        run(*args, **options)
    return str(stopped.value.code)


def test_entering_prices_and_reading_them_back(run, tmp_path):
    assert "Nothing has been set up" in fails(run, "export")
    said = run("setup", EXAMPLES / "time-of-use.toml")
    assert "Saved your home" in said and "Import price now" in said
    copy = tmp_path / "copy.toml"
    copy.write_text(run("export"), "utf-8")
    run("setup", copy)
    assert run("export") == copy.read_text("utf-8")


def test_a_file_that_removes_something_asks_first(run, monkeypatch):
    run("setup", EXAMPLES / "time-of-use.toml")
    before = run("export")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda question: "n")
    assert "Nothing was changed" in fails(run, "setup", EXAMPLES / "flat.toml")
    assert run("export") == before
    monkeypatch.setattr("builtins.input", lambda question: "y")
    assert "would remove" in run("setup", EXAMPLES / "flat.toml")
    assert run("export") != before
    run("setup", EXAMPLES / "time-of-use.toml", "--yes")


def test_dynamic_prices(run):
    run("setup", EXAMPLES / "dynamic.toml")
    key = re.search(r'\[\[tariff\]\]\s+key = "([^"]+)"', run("export"))[1]
    assert re.fullmatch(r"Imported \d+ prices\.\n", run("prices", key, EXAMPLES / "dynamic-prices.csv"))
    assert fails(run, "prices", "nonsense", EXAMPLES / "dynamic-prices.csv")


def test_status(run, tmp_path):
    assert "No tariff set up yet" in run("status")
    conn = db.connect(tmp_path / "x.db")
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, 0)
    with conn:
        conn.execute("INSERT INTO system_sample (device_id, ts, home_w) VALUES (?, 1798569126, 300)", (device,))
    run("note", "meter 12345.6 kWh")
    said = run("status")
    assert "STREAM 5000 ES21...0001: 1 samples" in said and "home_w 300" in said and "grid_w missing" in said and "note: 1" in said
    assert "ES21TEST00000001" not in said  # it gets pasted into bug reports


def test_looking_at_the_battery(run, battery, monkeypatch):
    host, port = battery.server_address
    said = run("probe", "--host", host, "--port", port, database=False)
    assert "STREAM 5000 at 127.0.0.1" in said and "ES21TEST00000001" not in said
    monkeypatch.setattr(cli, "discover", lambda: [Found("STREAM 5000", "ES21TEST00000001", "10.0.0.9", 502)])
    assert run("discover", database=False).split() == ["STREAM", "5000", "ES21...0001", "10.0.0.9:502"]
    monkeypatch.setattr(cli, "discover", list)
    assert "Third-Party Control" in fails(run, "discover", database=False)
    assert "Third-Party Control" in fails(run, "probe", database=False)


def test_recording_from_the_terminal(run, battery, tmp_path, monkeypatch):
    host, port = battery.server_address
    monkeypatch.setattr(cli.signal, "signal", lambda sig, action: threading.Timer(2, action).start())  # Ctrl+C after a moment
    said = run("log", "--host", host, "--port", port, "--interval", "1")
    assert "Recording STREAM 5000" in said
    assert db.connect(tmp_path / "x.db").execute("SELECT count(*) FROM system_sample").fetchone()[0] >= 1


def test_the_version(capsys):
    for option, said in (("--version", f"ecoflow-insights {update.VERSION}\n"), ("--help", "Get the newest version and install it")):
        with pytest.raises(SystemExit) as stopped:
            cli.main([option])
        assert stopped.value.code == 0 and said in capsys.readouterr().out
    assert re.fullmatch(r"\d+\.\d+\.\d+", update.VERSION)


def test_updating_is_also_a_command_like_the_others(monkeypatch):
    monkeypatch.setattr(update, "run", lambda: 75)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["update"])
    assert stopped.value.code == 75


@pytest.mark.parametrize("interval", ["0", "16", "x"])
def test_only_sensible_intervals(run, interval):
    assert fails(run, "log", "--interval", interval) == "2"


def test_where_the_dashboard_is_served(run, monkeypatch):
    served = []
    monkeypatch.setattr(web, "serve", lambda app, port: served.append(port))
    monkeypatch.setattr(cli.threading, "Thread", lambda **options: type("T", (), {"start": lambda self: None})())
    assert "http://localhost:9001" in run("web", "--port", "9001")
    assert served == [9001]


# ---- Finding batteries
class Info:
    def __init__(self, addresses, **properties):
        self.addresses, self.port = addresses, 502
        self.properties = {key.encode(): value and value.encode() for key, value in properties.items()}

    def parsed_scoped_addresses(self):
        return self.addresses


@pytest.fixture
def network(monkeypatch):
    """What answers at each attempt."""
    attempts, seconds = [], [0.0]

    class Zeroconf:
        def __enter__(self):
            self.answers = attempts.pop(0) if attempts else {}
            return self

        def __exit__(self, *args):
            pass

        def get_service_info(self, kind, name):
            return self.answers[name]

    def browse(zc, kind, handlers):
        for name in zc.answers:
            handlers[0](zeroconf=zc, service_type=kind, name=name, state_change=None)

    monkeypatch.setattr(discovery, "Zeroconf", Zeroconf)
    monkeypatch.setattr(discovery, "ServiceBrowser", browse)
    monkeypatch.setattr(discovery.time, "monotonic", lambda: seconds[0])
    monkeypatch.setattr(discovery.time, "sleep", lambda s: seconds.__setitem__(0, seconds[0] + s))
    return attempts


def test_batteries_are_found_even_if_the_first_answer_is_lost(network):
    network += [{}, {"b": Info(["fe80::1%en0", "192.168.1.9"], model="STREAM 5000", serial="B"), "a": Info(["192.168.1.8"], model="STREAM 3000", serial="A")}]
    assert discovery.discover() == [Found("STREAM 3000", "A", "192.168.1.8", 502), Found("STREAM 5000", "B", "192.168.1.9", 502)]


def test_answers_that_are_not_complete(network):
    network += [{"gone": None, "odd": Info(["fe80::1"], model=None)}]
    assert discovery.discover() == [Found("", "", "fe80::1", 502)]


def test_it_gives_up_after_a_while(network):
    assert discovery.discover(seconds=20) == []
