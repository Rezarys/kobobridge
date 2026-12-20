"""The ``x-kobo-synctoken`` header.

The eReader stores whatever the server puts in this header and sends it back on the next sync.
It is the only state the bridge keeps, which is why the bridge needs no database: the device
carries its own cursor.
"""

import json
from base64 import b64decode, b64encode
from datetime import datetime, timezone

HEADER = "x-kobo-synctoken"
VERSION = "1-2-0"
MIN_VERSION = "1-0-0"

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

_FIELDS = ("books_last_created", "books_last_modified")
# The identifier of the last book sent, which breaks ties between books sharing the modified
# stamp the cursor sits on. Absent from tokens written before 0.2.1; absent means every book
# at that stamp was sent, which is what those versions assumed.
_ID_FIELD = "books_last_id"


def to_epoch(moment):
    return (moment - EPOCH).total_seconds()


def from_epoch(value):
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return EPOCH


class SyncToken:
    """A cursor over the library, carried by the device."""

    def __init__(self, books_last_created=EPOCH, books_last_modified=EPOCH, books_last_id=None):
        self.books_last_created = books_last_created
        self.books_last_modified = books_last_modified
        self.books_last_id = books_last_id

    def is_behind(self, book):
        """True when ``book`` sits after this cursor and has not been sent yet."""
        if book.modified != self.books_last_modified:
            return book.modified > self.books_last_modified
        return self.books_last_id is not None and book.item_id > self.books_last_id

    @classmethod
    def from_headers(cls, headers):
        raw = headers.get(HEADER, "") or ""
        if not raw:
            return cls()
        # On its very first sync the device may still be holding a token issued by the
        # manufacturer's store. That one has a dot in it and means nothing here, so start over.
        if "." in raw:
            return cls()
        try:
            padded = raw + "=" * (-len(raw) % 4)
            payload = json.loads(b64decode(padded))
            if not isinstance(payload, dict):
                raise ValueError("token is not an object")
            if str(payload.get("version", "")) < MIN_VERSION:
                raise ValueError("token version is too old")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise ValueError("token carries no data object")
        except Exception:
            return cls()
        last_id = data.get(_ID_FIELD)
        if not isinstance(last_id, str):
            last_id = None
        return cls(
            books_last_id=last_id,
            **{name: from_epoch(data.get(name)) for name in _FIELDS}
        )

    def to_header_value(self):
        data = {name: to_epoch(getattr(self, name)) for name in _FIELDS}
        if self.books_last_id is not None:
            data[_ID_FIELD] = self.books_last_id
        payload = {"version": VERSION, "data": data}
        return b64encode(json.dumps(payload).encode()).decode("utf-8")

    def __repr__(self):
        return (
            "SyncToken(created={0.books_last_created}, modified={0.books_last_modified}, "
            "id={0.books_last_id})"
        ).format(self)
