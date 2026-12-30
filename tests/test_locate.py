import pytest

from ecoflow_insights import cli, logger
from ecoflow_insights.discovery import Found


def known(conn, battery, serial="ES21TEST00000001"):
    logger.register_device(conn, serial, "STREAM 5000", *battery.server_address, 0)


def test_known_address_is_used_without_discovery(battery, conn, monkeypatch):
    known(conn, battery)
    monkeypatch.setattr(cli, "discover", lambda: pytest.fail("should not be needed"))
    assert cli.locate(conn=conn) == battery.server_address


def test_known_address_is_ignored_if_another_device_answers(battery, conn, monkeypatch):
    known(conn, battery, serial="ES21TEST00000099")
    monkeypatch.setattr(cli, "discover", lambda: [Found("STREAM 5000", "ES21TEST00000099", "10.0.0.9", 502)])
    assert cli.locate(conn=conn) == ("10.0.0.9", 502)


def test_several_batteries_need_a_choice(monkeypatch):
    found = [Found("STREAM 5000", s, h, 502) for s, h in (("A", "10.0.0.1"), ("B", "10.0.0.2"))]
    monkeypatch.setattr(cli, "discover", lambda: found)
    with pytest.raises(LookupError, match="--serial"):
        cli.locate()
    assert cli.locate(serial="B") == ("10.0.0.2", 502)
