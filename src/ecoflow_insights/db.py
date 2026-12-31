"""Opening the database, keeping its schema up to date, and allowing only one logger."""
import json
import os
import sqlite3
import time
from contextlib import contextmanager, suppress
from importlib import resources
from pathlib import Path


def migrations():
    """Numbered SQL scripts, in order. The number of the last one is the schema version."""
    files = resources.files(__package__).joinpath("migrations").iterdir()
    return sorted((int(f.name[:4]), f.read_text("utf-8")) for f in files if f.name.endswith(".sql"))


SCHEMA_VERSION = migrations()[-1][0]


def connect(path, patience=10, upgrade=False):
    """Open the database for writing, creating it if needed.

    Only the installer and the logger may upgrade an existing one. If any command could, a newer
    copy of the project would lock out the older version that is installed and recording.
    """
    path = located(path)
    # Readings show when people are home, so keep them private to this user.
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    unfinished = lambda: not path.exists() and _fresh(path).exists()  # start_over() was interrupted at the very end
    while True:
        if unfinished():
            with _swap_lock(path, alone=True):
                if unfinished():  # another process may just have finished it
                    _put_in_place(path)
        with _swap_lock(path):
            if not unfinished():  # it can also have happened while waiting for the lock
                return _open(path, patience, upgrade)


def located(path):
    """The file itself, also if this is a link to it. The locks are named after it, so everyone has to agree."""
    return Path(path).expanduser().resolve()


def open_copy(path):
    """Open a copy that nobody else uses, such as a backup, and bring it up to date."""
    return _open(Path(path), 10, upgrade=True)


def _open(path, patience, upgrade):
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
    except FileExistsError:
        pass  # never open an existing database directly: closing it would drop SQLite's locks
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        _prepare(conn, path, time.monotonic() + patience, upgrade)
    except BaseException:
        conn.close()
        raise
    return conn


def connect_readonly(path):
    """Open an existing, up-to-date database without being able to change its contents."""
    path = located(path)
    if not path.parent.exists():
        raise sqlite3.OperationalError("There is no database yet.")
    with _swap_lock(path):
        # Not mode=ro: with no logger running, SQLite has to create its working files before reading.
        # The web server may pass one connection between threads, but never uses it from two at once.
        conn = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, check_same_thread=False)
        try:
            conn.execute("PRAGMA query_only = ON")
            conn.row_factory = sqlite3.Row
            found = version(conn)
            if found != SCHEMA_VERSION:
                raise RuntimeError(f"The database is at version {found}, expected {SCHEMA_VERSION}")
        except BaseException:
            conn.close()
            raise
        return conn


def version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _prepare(conn, path, deadline, upgrade):
    """Several processes may do this at once: one makes the changes while the others wait."""
    copy = None
    while True:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA foreign_keys = ON")
            if 0 < version(conn) < SCHEMA_VERSION and not upgrade:
                raise RuntimeError("Your recordings are from an older version. "
                                   "Run ./install.sh to update.")
            if version(conn) < SCHEMA_VERSION:
                if version(conn) and not copy:
                    copy = _back_up(conn, _beside(path, f"before-v{SCHEMA_VERSION}"))
                _upgrade(conn)
            if version(conn) > SCHEMA_VERSION:
                raise RuntimeError(f"{path} was written by a newer version. Please update.")
            return
        except BaseException as error:
            if isinstance(error, sqlite3.OperationalError) and time.monotonic() < deadline:
                time.sleep(0.05)
                continue
            if copy:
                copy.unlink(missing_ok=True)  # nothing was changed, and every new try would leave another one
            raise


def _upgrade(conn):
    isolation, conn.isolation_level = conn.isolation_level, None  # manage the transaction here
    # To change a rule of a table, SQLite needs it made again. With this on, dropping the old one would also delete
    # what refers to it, such as all prices of a tariff. It cannot be changed inside a transaction.
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        current = version(conn)  # another process may have finished while this one waited
        for number, script in migrations():
            if number > current:
                for statement in _statements(script):
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {number}")
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Updating the database went wrong, so nothing was changed.")
        conn.execute("COMMIT")
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.isolation_level = isolation


def _beside(path, what):
    """A name for a copy next to the database that no file has yet."""
    name, number = f"{path.stem}-{what}-{time.strftime('%Y%m%d-%H%M%S')}", 1
    while (found := path.with_name(f"{name}{f'-{number}' if number > 1 else ''}{path.suffix}")).exists():
        number += 1
    return found


def _back_up(conn, target):
    partial = target.with_name(f"{target.name}.{os.getpid()}")
    partial.unlink(missing_ok=True)
    try:
        conn.execute("VACUUM INTO ?", (str(partial),))
        partial.chmod(0o600)
        partial.rename(target)
    finally:
        partial.unlink(missing_ok=True)  # half a copy would only help to fill the disk
    return target


def write_private(file, data):
    """Save this as JSON, readable only by the user, completely or not at all."""
    draft = file.with_name(f"{file.name}.new")
    draft.unlink(missing_ok=True)
    try:
        with os.fdopen(os.open(draft, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
            json.dump(data, out, indent=1)
            out.flush()
            os.fsync(out.fileno())  # or a power cut could leave an empty file under the right name
        draft.replace(file)
    finally:
        draft.unlink(missing_ok=True)  # there is a key in it


def is_damage(error):
    """Whether this error can mean that the file is broken. A busy database or a full disk cannot."""
    return isinstance(error, sqlite3.DatabaseError) and not isinstance(error, sqlite3.OperationalError)


def damaged(path):
    """Whether the file itself is broken."""
    try:
        conn = sqlite3.connect(f"{located(path).as_uri()}?mode=rw", uri=True)
        try:
            return conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok"
        finally:
            conn.close()
    except sqlite3.DatabaseError as error:
        return is_damage(error)


@contextmanager
def _swap_lock(path, alone=False):
    """Held by everyone who opens the database, and alone by the one that puts another file in its place.

    Someone who has opened the old file but not yet its working files would otherwise make those next to the new one.
    """
    try:
        import fcntl
    except ImportError:  # Windows: only the logger replaces files, and it does not run there
        yield
        return
    handle = os.open(f"{path}.swap", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX if alone else fcntl.LOCK_SH)
        yield
    finally:
        os.close(handle)


PARTS = ("", "-wal", "-shm")  # SQLite's working files can have readings the main file has not


def _fresh(path):
    return path.with_name(f"{path.name}.new")


def start_over(path):
    """Put a damaged database aside and a new one in its place, because not recording is worse.

    Returns the name of the old file, and whether two things could be brought over: the numbers that readings
    waiting to be saved refer to, and what the user filled in. Only the logger may do this, with its
    own connections closed. The new database is completely ready before the old one is touched.
    """
    path = located(path)
    fresh, aside = _fresh(path), _beside(path, "damaged")
    try:
        for part in PARTS:
            fresh.with_name(fresh.name + part).unlink(missing_ok=True)
        conn = _open(fresh, 10, upgrade=False)
        try:
            numbers = _bring_over(conn, path, ("device", "metric"))
            setup = _bring_over(conn, path, ("home", "tariff", "tariff_rate", "tariff_price", "asset"))
            with conn:
                for kind in ("damaged",) if setup else ("damaged", "setup_lost"):
                    conn.execute("INSERT INTO event (ts, kind, detail) VALUES (?, ?, ?)",
                                 (int(time.time()), kind, aside.name))
        finally:
            conn.close()
    except BaseException:
        for part in PARTS:
            fresh.with_name(fresh.name + part).unlink(missing_ok=True)
        raise
    with _swap_lock(path, alone=True):
        _put_in_place(path)
    return aside.name, numbers, setup


def _put_in_place(path):
    """Move the old database aside and the new one in its place. If this is interrupted, connect() finishes it.

    Only while holding the swap lock alone. The old file is the only copy, so nothing may ever take its name.
    """
    fresh = _fresh(path)
    try:
        conn = sqlite3.connect(fresh)
        name = conn.execute("SELECT detail FROM event WHERE kind = 'damaged'").fetchone()[0]
        conn.close()
    except (sqlite3.Error, TypeError):  # it was never finished: that event is the last thing written
        fresh.unlink(missing_ok=True)
        return
    for part in PARTS:
        old, kept = path.with_name(path.name + part), path.with_name(name + part)
        if old.exists():
            if kept.exists():
                raise FileExistsError(f"{kept} exists already")
            with suppress(FileNotFoundError):  # whoever closes the database last removes the working files
                old.rename(kept)
    fresh.replace(path)


def _bring_over(conn, source, tables):
    """Copy these tables from a damaged database, all or none of them."""
    found = []
    try:
        old = sqlite3.connect(source)
        try:
            if version(old) != version(conn):
                return False
            for table in tables:
                rows = old.execute(f"SELECT * FROM {table}")
                found.append((table, [column[0] for column in rows.description], rows.fetchall()))
        finally:
            old.close()
    except sqlite3.Error:
        return False
    try:  # an error here, such as a full disk, says nothing about the old file, so it is not caught
        with conn:
            for table, columns, rows in found:
                conn.executemany(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})", rows)
    except sqlite3.IntegrityError:
        return False
    return True


def _statements(script):
    statement = ""
    for piece in script.split(";"):
        statement += piece + ";"
        if sqlite3.complete_statement(statement):
            if any(line.strip(" ;") and not line.strip().startswith("--") for line in statement.splitlines()):
                yield statement
            statement = ""


@contextmanager
def only_logger(path):
    """Refuse to start a second logger: they would keep cutting off each other's connection."""
    import fcntl

    with open(f"{located(path)}.lock", "a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another logger is already recording to this database.") from None
        handle.truncate(0)
        handle.write(str(os.getpid()))
        handle.flush()
        yield


def running_logger(path):
    """The process id of the logger using this database, 0 if it did not say, None if there is none."""
    import fcntl

    try:
        with open(f"{located(path)}.lock") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return int(handle.read() or 0)
    except FileNotFoundError:
        pass
    return None
