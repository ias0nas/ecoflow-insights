-- What the logger is doing, so the web page can explain a missing battery.
-- Updated when something changes and on every retry; while recording, the samples show it is alive.
CREATE TABLE logger_state (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    state      TEXT NOT NULL CHECK (state IN ('searching', 'recording', 'retrying', 'stopped')),
    message    TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL,
    version    TEXT NOT NULL
) STRICT;
