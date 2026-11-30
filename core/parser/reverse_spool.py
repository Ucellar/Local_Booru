"""Private temporary FIFO for prepared reverse tickets. Only the pass that wrote a row can read it."""
from __future__ import annotations

import io
import pickle
import sqlite3
import threading
from pathlib import Path, PosixPath, PurePath, PurePosixPath, PureWindowsPath, WindowsPath

from core.parser.engine import FileJob, ReverseTicket, _State
from core.parser.lanes import Open
from core.parser.models import Match, Post


_CLASSES = (Open, FileJob, ReverseTicket, _State, Match, Post,
            Path, PurePath, PurePosixPath, PosixPath, PureWindowsPath, WindowsPath)
_GLOBALS = {(cls.__module__, cls.__name__): cls for cls in _CLASSES}
_PLAIN = (type(None), bool, int, float, str, bytes, list, tuple, set, frozenset, dict)


class _TicketReader(pickle.Unpickler):
    def find_class(self, module, name):
        try:
            return _GLOBALS[module, name]
        except KeyError:
            raise pickle.UnpicklingError(f"unsupported ticket type: {module}.{name}") from None


class ReverseSpool:
    def __init__(self, sources):
        # The ticket refers to live site/service instances (locks, sessions and backoff state).
        # Store their per-run identities and reattach the same live objects when the file gets its turn.
        self.sources = tuple(sources)
        self.identities = {id(source): i for i, source in enumerate(self.sources)}
        self.db = None
        self.lock = threading.Lock()

    def _source_id(self, obj):
        index = self.identities.get(id(obj))
        if index is not None:
            return index
        kind = type(obj)
        if kind in _PLAIN or kind in _CLASSES or (kind is type and obj in _CLASSES):
            return None
        raise TypeError(f"unsupported ticket value: {kind.__name__}")

    def put(self, lane, entry):
        buffer = io.BytesIO()
        writer = pickle.Pickler(buffer, protocol=pickle.HIGHEST_PROTOCOL)
        writer.persistent_id = self._source_id
        writer.dump(entry)
        with self.lock:
            if self.db is None:
                # Empty filename: SQLite opens a private temporary disk database and removes it
                # on close. No user path, shared database, or previously persisted pickle is opened.
                db = sqlite3.connect("", check_same_thread=False, isolation_level=None)
                try:
                    db.executescript("""
                        PRAGMA cache_size=-512;
                        PRAGMA synchronous=OFF;
                        CREATE TABLE backlog (id INTEGER PRIMARY KEY, lane TEXT, path TEXT, payload BLOB);
                        CREATE INDEX lane_fifo ON backlog(lane, id);
                        CREATE INDEX by_path ON backlog(path);
                    """)
                except BaseException:
                    db.close()
                    raise
                self.db = db
            self.db.execute("INSERT INTO backlog(lane,path,payload) VALUES(?,?,?)",
                            (lane, str(entry.job.path), buffer.getbuffer()))

    def take(self, lane):
        with self.lock:
            row_id, payload = self.db.execute(
                "SELECT id,payload FROM backlog WHERE lane=? ORDER BY id LIMIT 1", (lane,)
            ).fetchone()
            reader = _TicketReader(io.BytesIO(payload))
            reader.persistent_load = self.sources.__getitem__
            entry = reader.load()
            self.db.execute("DELETE FROM backlog WHERE id=?", (row_id,))
            return entry

    def contains(self, path):
        with self.lock:
            return self.db is not None and self.db.execute(
                "SELECT 1 FROM backlog WHERE path=? LIMIT 1", (str(path),)
            ).fetchone() is not None

    def close(self):
        with self.lock:
            if self.db is not None:
                self.db.close()
                self.db = None
