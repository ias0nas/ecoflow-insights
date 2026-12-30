-- One database describes one home.
-- Timestamps (ts) are UTC epoch seconds. Prices are per kWh in home.currency, including tax.
-- Readings are stored as measured; costs and savings are always derived, never stored.

CREATE TABLE home (
    id        INTEGER PRIMARY KEY CHECK (id = 1),
    name      TEXT NOT NULL,
    timezone  TEXT NOT NULL,              -- IANA name, e.g. Europe/Athens
    currency  TEXT NOT NULL               -- ISO 4217, e.g. EUR
) STRICT;

CREATE TABLE device (
    id         INTEGER PRIMARY KEY,
    serial     TEXT NOT NULL UNIQUE,
    model      TEXT NOT NULL,
    host       TEXT NOT NULL,             -- last known address, not an identity
    port       INTEGER NOT NULL,
    first_seen INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL           -- last time a connection was made
) STRICT;

-- Fast readings for the whole system. NULL means the reading was missing or implausible.
CREATE TABLE system_sample (
    device_id INTEGER NOT NULL REFERENCES device(id),
    ts        INTEGER NOT NULL,
    home_w    REAL,
    grid_w    REAL,                       -- + import, - export
    solar_w   REAL,
    battery_w REAL,                       -- + charge, - discharge
    soc_pct   REAL,
    inverter_w REAL,                      -- + discharge, - charge (opposite to battery_w)
    socket_w  REAL,                       -- supplied by the battery's own socket
    PRIMARY KEY (device_id, ts)
) STRICT, WITHOUT ROWID;

-- What the battery actually said when a reading was implausible. Some faults follow a pattern,
-- so the true value may be recoverable later.
CREATE TABLE rejected_reading (
    device_id INTEGER NOT NULL REFERENCES device(id),
    ts        INTEGER NOT NULL,
    key       TEXT NOT NULL,
    raw       ANY NOT NULL,               -- text if it was not a finite number
    PRIMARY KEY (device_id, ts, key)
) STRICT, WITHOUT ROWID;

CREATE TABLE metric (
    id   INTEGER PRIMARY KEY,
    key  TEXT NOT NULL UNIQUE,
    unit TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('gauge', 'counter', 'setting', 'text'))
) STRICT;

-- Everything else, stored when it changes and at least once an hour.
CREATE TABLE measurement (
    device_id INTEGER NOT NULL REFERENCES device(id),
    metric_id INTEGER NOT NULL REFERENCES metric(id),
    ts        INTEGER NOT NULL,
    value     ANY NOT NULL,
    PRIMARY KEY (device_id, metric_id, ts)
) STRICT, WITHOUT ROWID;

-- Explains gaps and oddities: start, stop, disconnected, rejected, counter_decreased.
CREATE TABLE event (
    id        INTEGER PRIMARY KEY,
    device_id INTEGER REFERENCES device(id),
    ts        INTEGER NOT NULL,
    kind      TEXT NOT NULL,
    detail    TEXT NOT NULL DEFAULT ''
) STRICT;
CREATE INDEX event_ts ON event(ts);

-- A contract for buying or selling energy during a range of local dates.
CREATE TABLE tariff (
    id                      INTEGER PRIMARY KEY,
    key                     TEXT NOT NULL UNIQUE,
    name                    TEXT NOT NULL,
    direction               TEXT NOT NULL CHECK (direction IN ('import', 'export')),
    valid_from              TEXT NOT NULL,  -- first day, YYYY-MM-DD
    valid_to                TEXT,           -- last day, or NULL if still running
    timezone                TEXT,           -- only if the meter does not follow home.timezone
    standing_charge_per_day REAL NOT NULL DEFAULT 0
) STRICT;

-- Repeating prices. The first matching row, by position, wins.
CREATE TABLE tariff_rate (
    tariff_id     INTEGER NOT NULL REFERENCES tariff(id) ON DELETE CASCADE,
    position      INTEGER NOT NULL,
    label         TEXT NOT NULL,
    price_per_kwh REAL NOT NULL,
    start_minute  INTEGER NOT NULL CHECK (start_minute BETWEEN 0 AND 1440),
    end_minute    INTEGER NOT NULL CHECK (end_minute BETWEEN 0 AND 1440), -- same as start = all day
    weekdays      TEXT NOT NULL DEFAULT '0123456',  -- 0 = Monday
    season_from   TEXT NOT NULL DEFAULT '01-01',    -- MM-DD, inclusive, may wrap the year
    season_to     TEXT NOT NULL DEFAULT '12-31',
    PRIMARY KEY (tariff_id, position)
) STRICT, WITHOUT ROWID;

-- Explicit prices for dynamic tariffs. These take priority over tariff_rate.
CREATE TABLE tariff_price (
    tariff_id     INTEGER NOT NULL REFERENCES tariff(id) ON DELETE CASCADE,
    start_ts      INTEGER NOT NULL,
    end_ts        INTEGER NOT NULL CHECK (end_ts > start_ts),
    price_per_kwh REAL NOT NULL,
    PRIMARY KEY (tariff_id, start_ts)
) STRICT, WITHOUT ROWID;

-- What was bought, and what is being considered. Payback is calculated from these.
CREATE TABLE asset (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('battery', 'expansion', 'solar', 'meter', 'installation', 'other')),
    status      TEXT NOT NULL CHECK (status IN ('owned', 'planned')),
    cost        REAL NOT NULL,              -- after discounts and grants
    acquired_on TEXT,
    capacity_wh REAL
) STRICT;
