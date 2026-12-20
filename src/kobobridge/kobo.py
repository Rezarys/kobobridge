"""The endpoints the eReader calls.

Everything sits under ``/kobo/<device token>/``. The device is told to come here by editing one
line of its own configuration file, and the token is one this project generated. No account and
no credential belonging to the device manufacturer is involved at any point.
"""

import base64
import os
import secrets
import uuid
from datetime import timezone

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context

from .abs import AudiobookshelfError
from .logs import get_logger
from .synctoken import EPOCH
from .synctoken import HEADER as SYNC_HEADER
from .synctoken import SyncToken
from .state import utcnow

# The device stops asking for more once a sync answer gets long, so answers are cut into
# batches and the next one is announced with the continue header.
SYNC_ITEM_LIMIT = 100

# One category identifier is enough for a library that does not sell anything.
DEFAULT_CATEGORY = "00000000-0000-0000-0000-000000000001"

bp = Blueprint("kobo", __name__, url_prefix="/kobo/<device_token>")


def kobo_time(moment):
    """The timestamp shape the device parses."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def bridge():
    return current_app.extensions["kobobridge"]


@bp.url_value_preprocessor
def take_token(_endpoint, values):
    if values is not None:
        request.device_token = values.pop("device_token", None)


@bp.url_defaults
def put_token_back(_endpoint, values):
    if "device_token" not in values:
        values["device_token"] = getattr(request, "device_token", None)


@bp.before_request
def check_token():
    given = getattr(request, "device_token", None) or ""
    if not secrets.compare_digest(str(given), bridge().config.device_token):
        return jsonify({"error": "unknown device token"}), 401
    return None


def base_url():
    """Where the device should come back to. Behind a reverse proxy, set the public url."""
    configured = bridge().config.public_url
    if configured:
        return configured
    return request.url_root.rstrip("/")


def prefix():
    return "{0}/kobo/{1}".format(base_url(), bridge().config.device_token)


# ---------------------------------------------------------------------------
# Library lookups
# ---------------------------------------------------------------------------


def is_bridge_id(book_uuid):
    """Whether this identifier could have been minted by the bridge at all.

    Every identifier the bridge hands the reader is a version 5 UUID of a library item id, so
    anything that is not shaped like a UUID cannot be in the listing however recent the
    listing is. A reader carries identifiers from wherever it was synced before, and those
    are not ours to resolve.
    """
    try:
        uuid.UUID(str(book_uuid))
    except (ValueError, AttributeError, TypeError):
        return False
    return True


def find_book(book_uuid):
    """Resolve a device side identifier back to a library item.

    A miss asks for a refresh, because the reader may be asking about a book added since the
    listing was taken. The refresh is not forced: on a large library the listing is the slow
    step and it holds the lock, so forcing it here turned one unknown book into one full
    listing per request. A reader that asks for the covers of a hundred unknown books in a
    burst then queued a hundred listings, each behind the last, and nothing else was served
    meanwhile. Honouring the cache window bounds that at one listing per window.

    An identifier that is not shaped like a UUID skips the refresh entirely: no listing can
    ever contain it, so re-listing the library to look for it is work that cannot succeed.
    """
    if not is_bridge_id(book_uuid):
        return None
    library = bridge()
    book = library.book_by_uuid(book_uuid)
    if book is None:
        library.refresh()
        book = library.book_by_uuid(book_uuid)
    return book


def not_ours(book_uuid):
    """The answer for a book this bridge does not serve.

    The reader asks about every book it holds, including books it was given by whatever it
    was synced to before this bridge existed. Those identifiers are not ours and never will
    be. Answering 404 tells the reader the request itself was wrong, and a reader that is
    told that on every sync pass has no way to stop asking. The long standing open
    implementation of this protocol answers such a request with an empty body and a success
    status whenever it is not proxying to the manufacturer's store, which is this bridge's
    permanent position, so that is what is answered here.
    """
    get_logger().debug("%s is not a book this bridge serves, answered empty", book_uuid)
    return jsonify({})


def unreachable(error, book_uuid):
    """The answer when a lookup could not reach the library at all.

    A lookup reaches the server, and the server can be down. Before this, that came out of a
    cover or a metadata request as an unhandled error and a stack trace, which is both the
    least useful thing to put in a bug report and the wrong thing to tell a reader: an
    unreachable library is not a book that does not exist.
    """
    get_logger().error("looking up %s failed: %s", book_uuid, error)
    return jsonify({"error": str(error)}), 502


# Audiobookshelf renders a cover by spawning ffmpeg and caches the result under the dimensions
# it was asked for, so a size it has not been asked for before is always a fresh process and
# never a cache hit. Rounding the request to a few fixed sizes is what makes that cache work,
# and it is the same move the long standing open implementation makes for the same reason.
#
# The rounding is on the width, because the width is what is sent. Rounding the height and
# answering with a width mixes two axes: a reader asking for 355 by 530, the shape that shows
# up in a library grid, would land in a band chosen by 530 and be served a 720 wide image for
# a 355 wide slot. That is four times the pixels on exactly the path this is meant to unclog.
COVER_WIDTHS = (360, 720, 1080)


def cover_width(width):
    """Round the width the reader asked for up to the nearest one the bridge will ask for."""
    try:
        wanted = int(width)
    except (TypeError, ValueError):
        wanted = 0
    for available in COVER_WIDTHS:
        if wanted <= available:
            return available
    return COVER_WIDTHS[-1]


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


def download_urls(book):
    """The formats offered for one book. The device picks the first one it understands."""
    url = "{0}/download/{1}".format(prefix(), book.item_id)
    formats = ["KEPUB"] if book.is_kepub else ["EPUB3", "EPUB"]
    return [
        {
            "Format": fmt,
            "Size": book.size,
            "Url": url,
            "Platform": "Generic",
        }
        for fmt in formats
    ]


def book_metadata(book):
    book_uuid = book.uuid
    metadata = {
        "Categories": [DEFAULT_CATEGORY],
        "Contributors": list(book.authors),
        "ContributorRoles": [{"Name": name} for name in book.authors],
        "CoverImageId": book_uuid,
        "CrossRevisionId": book_uuid,
        "CurrentDisplayPrice": {"CurrencyCode": "USD", "TotalAmount": 0},
        "CurrentLoveDisplayPrice": {"TotalAmount": 0},
        "Description": book.description,
        "DownloadUrls": download_urls(book),
        "EntitlementId": book_uuid,
        "ExternalIds": [],
        "Genre": DEFAULT_CATEGORY,
        "IsEligibleForKoboLove": False,
        "IsInternetArchive": False,
        "IsPreOrder": False,
        "IsSocialEnabled": True,
        "Language": book.language,
        "PhoneticPronunciations": {},
        "PublicationDate": kobo_time(book.created),
        "Publisher": {"Imprint": "", "Name": book.publisher},
        "RevisionId": book_uuid,
        "Title": book.title,
        "WorkId": book_uuid,
    }
    if book.series:
        metadata["Series"] = {
            "Name": book.series,
            "Number": int(book.series_index) if book.series_index else 1,
            "NumberFloat": float(book.series_index) if book.series_index else 1.0,
            "Id": str(uuid.uuid5(uuid.NAMESPACE_DNS, book.series)),
        }
    return metadata


def book_entitlement(book):
    book_uuid = book.uuid
    return {
        "Accessibility": "Full",
        "ActivePeriod": {"From": kobo_time(utcnow())},
        "Created": kobo_time(book.created),
        "CrossRevisionId": book_uuid,
        "Id": book_uuid,
        "IsHiddenFromArchive": False,
        "IsLocked": False,
        "IsRemoved": False,
        "LastModified": kobo_time(book.modified),
        "OriginCategory": "Imported",
        "RevisionId": book_uuid,
        "Status": "Active",
    }


def reading_state(book):
    """What the device last told us about this book, or a clean unread state."""
    stored = bridge().reading_states.get(book.uuid)
    last_modified = stored.get("LastModified") or kobo_time(book.modified)
    response = {
        "EntitlementId": book.uuid,
        "Created": kobo_time(book.created),
        "LastModified": last_modified,
        "PriorityTimestamp": last_modified,
        "StatusInfo": stored.get("StatusInfo")
        or {
            "LastModified": last_modified,
            "Status": "ReadyToRead",
            "TimesStartedReading": 0,
        },
        "Statistics": stored.get("Statistics") or {"LastModified": last_modified},
        "CurrentBookmark": stored.get("CurrentBookmark") or {"LastModified": last_modified},
    }
    return response


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@bp.route("/v1/initialization")
def initialization():
    """Hand the device a resource table that points back at this bridge."""
    return jsonify({"Resources": bridge().resources(prefix(), base_url())})


@bp.route("/v1/auth/device", methods=["POST"])
@bp.route("/v1/auth/refresh", methods=["POST"])
def auth():
    """The device wants a token here. It is never checked again, so any token will do."""
    payload = request.get_json(silent=True) or {}
    return jsonify(
        {
            "AccessToken": base64.b64encode(os.urandom(24)).decode("utf-8"),
            "RefreshToken": base64.b64encode(os.urandom(24)).decode("utf-8"),
            "TokenType": "Bearer",
            "TrackingId": str(uuid.uuid4()),
            "UserKey": payload.get("UserKey", ""),
        }
    )


def select_for_sync(books, token):
    """Pick the batch to send, and say where the cursor lands.

    Returns ``(batch, new_token, more_to_come)``. Books are compared against the cursor the
    device sent back, so a device that has seen everything gets an empty answer.

    Selection runs on the modified stamp alone. A freshly added book always has a modified
    stamp at least as recent as its added stamp, so nothing is missed, and a book is offered
    exactly once. The created cursor decides only whether a book is announced as new or as
    changed, which is why it never takes part in the filter: doing so would resend books that
    the device already holds every time a batch was cut short.
    """
    candidates = [book for book in books if token.is_behind(book)]
    candidates.sort(key=lambda book: (book.modified, book.item_id))
    batch, rest = candidates[:SYNC_ITEM_LIMIT], candidates[SYNC_ITEM_LIMIT:]
    more = bool(rest)
    split_group = False
    if more:
        # Avoid parking the cursor in the middle of a group of books sharing one timestamp.
        boundary = rest[0].modified
        trimmed = [book for book in batch if book.modified < boundary]
        # Unless the whole batch shares that timestamp. Then the cursor stops inside the group
        # and carries the identifier of the last book sent, so the next round resumes there.
        # Without it the rest of the group was skipped for good: a bulk import or edit that
        # gave more than a hundred books one stamp lost everything past the first hundred.
        split_group = not trimmed
        batch = trimmed or batch
    new_token = SyncToken(
        books_last_created=token.books_last_created,
        books_last_modified=token.books_last_modified,
    )
    if batch:
        new_token.books_last_modified = max(book.modified for book in batch)
        if split_group:
            new_token.books_last_id = batch[-1].item_id
        # Only over the batch that was actually sent. A book still waiting for the next batch
        # must not be labelled as merely changed when it finally goes out.
        new_token.books_last_created = max(
            [token.books_last_created] + [book.created for book in batch]
        )
    return batch, new_token, more


def is_new(book, token):
    """Whether ``book`` goes out as new rather than as changed.

    When the last round stopped inside a group of books sharing one stamp, the rest of that
    group usually shares the created stamp of the books already sent too, and it has never
    reached the device either.
    """
    if book.created > token.books_last_created:
        return True
    return token.books_last_id is not None and book.created == token.books_last_created


@bp.route("/v1/library/sync")
def sync():
    library = bridge()
    token = SyncToken.from_headers(request.headers)
    # A sync that opens reads the library afresh, so that a book added a moment ago shows up.
    # A sync that is being continued, because the last answer said there was more to come,
    # walks the list that answer promised. Re-listing between rounds made a library of two
    # thousand books twenty full listings instead of one, which is most of why a first sync
    # took so long, and it let books shift under the cursor between two rounds.
    continuing = library.sync_unfinished and token.books_last_modified > EPOCH
    try:
        books = library.listing() if continuing else library.refresh(force=True)
    except AudiobookshelfError as error:
        get_logger().error("sync failed: %s", error)
        return jsonify({"error": str(error)}), 502

    batch, new_token, more = select_for_sync(books, token)
    results = []
    for book in batch:
        entitlement = {
            "BookEntitlement": book_entitlement(book),
            "BookMetadata": book_metadata(book),
            "ReadingState": reading_state(book),
        }
        key = "NewEntitlement" if is_new(book, token) else "ChangedEntitlement"
        results.append({key: entitlement})

    library.sync_unfinished = more
    headers = {SYNC_HEADER: new_token.to_header_value()}
    if more:
        headers["x-kobo-sync"] = "continue"
    get_logger().info(
        "sync: %s of %s books sent, %s",
        len(results),
        len(books),
        "more to come" if more else "device is up to date",
    )
    response = jsonify(results)
    response.headers.extend(headers)
    return response


@bp.route("/v1/library/<book_uuid>/metadata")
def metadata(book_uuid):
    try:
        book = find_book(book_uuid)
    except AudiobookshelfError as error:
        return unreachable(error, book_uuid)
    if book is None:
        return not_ours(book_uuid)
    return jsonify([book_metadata(book)])


@bp.route("/v1/library/<book_uuid>/state", methods=["GET", "PUT"])
def state(book_uuid):
    try:
        book = find_book(book_uuid)
    except AudiobookshelfError as error:
        return unreachable(error, book_uuid)
    if book is None:
        return not_ours(book_uuid)
    if request.method == "GET":
        return jsonify([reading_state(book)])

    payload = request.get_json(silent=True) or {}
    incoming = (payload.get("ReadingStates") or [{}])[0]
    now = kobo_time(utcnow())
    entry = {"LastModified": now}
    outcome = {"EntitlementId": book_uuid}
    for field, result in (
        ("CurrentBookmark", "CurrentBookmarkResult"),
        ("Statistics", "StatisticsResult"),
        ("StatusInfo", "StatusInfoResult"),
    ):
        value = incoming.get(field)
        if value:
            value = dict(value)
            value["LastModified"] = now
            entry[field] = value
            outcome[result] = {"Result": "Success"}
    bridge().reading_states.put(book_uuid, entry)
    return jsonify({"RequestResult": "Success", "UpdateResults": [outcome]})


@bp.route("/download/<item_id>")
def download(item_id):
    """Stream one ebook straight through, so a large book never lands in memory."""
    logger = get_logger()
    try:
        upstream = bridge().client.ebook_stream(item_id)
    except AudiobookshelfError as error:
        logger.error("download of %s failed: %s", item_id, error)
        return jsonify({"error": str(error)}), 502
    headers = {}
    for name in ("Content-Length", "Content-Disposition"):
        if name in upstream.headers:
            headers[name] = upstream.headers[name]
    # The device sizes its download against what the sync answer announced. A mismatch here
    # is the shape a download takes when the device reports success and shows no book.
    logger.info(
        "download of %s: upstream says %s bytes, type %s",
        item_id,
        headers.get("Content-Length", "no length"),
        upstream.headers.get("Content-Type", "no type"),
    )
    return Response(
        stream_with_context(upstream.iter_content(chunk_size=65536)),
        headers=headers,
        content_type=upstream.headers.get("Content-Type", "application/epub+zip"),
    )


@bp.route("/<book_uuid>/<width>/<height>/<is_greyscale>/image.jpg")
@bp.route("/<book_uuid>/<width>/<height>/<quality>/<is_greyscale>/image.jpg")
def cover(book_uuid, width, height, is_greyscale, quality=None):
    logger = get_logger()
    try:
        book = find_book(book_uuid)
    except AudiobookshelfError as error:
        return unreachable(error, book_uuid)
    if book is None:
        logger.warning("cover asked for %s, which is not in the library listing", book_uuid)
        return jsonify({"error": "unknown book"}), 404
    try:
        upstream = bridge().client.cover_stream(book.item_id, width=cover_width(width))
    except AudiobookshelfError as error:
        # Audiobookshelf answers 404 here for an item that simply has no cover art. That is a
        # fact about the library, not a failure of the bridge, and it has to be passed on as
        # itself: a reader told 404 shows its own placeholder and moves on, while a reader
        # told 502 has been handed a server fault and may back off the whole run of covers.
        if error.status == 404:
            logger.info("%s (%s) has no cover art", book.title, book.item_id)
            return jsonify({"error": "no cover art"}), 404
        logger.warning("cover of %s (%s) failed: %s", book.title, book.item_id, error)
        return jsonify({"error": str(error)}), 502
    headers = {}
    # Carried through so the size lands in the log, which is what tells a cover that was
    # served from one that was asked for and came back empty.
    if "Content-Length" in upstream.headers:
        headers["Content-Length"] = upstream.headers["Content-Length"]
    return Response(
        stream_with_context(upstream.iter_content(chunk_size=32768)),
        headers=headers,
        content_type=upstream.headers.get("Content-Type", "image/jpeg"),
    )


@bp.route("/v1/library/tags", methods=["GET", "POST", "DELETE"])
@bp.route("/v1/library/tags/<path:rest>", methods=["GET", "POST", "PUT", "DELETE"])
def tags(rest=None):
    """Shelves are not mirrored yet. Answering politely keeps the device from retrying."""
    return jsonify([])


@bp.route("/v1/analytics/<path:rest>", methods=["GET", "POST"])
@bp.route("/v1/assets", methods=["GET"])
@bp.route("/v1/categories", methods=["GET", "POST"])
@bp.route("/v1/categories/<path:rest>", methods=["GET", "POST"])
@bp.route("/v1/configuration", methods=["GET", "POST"])
@bp.route("/v1/deals", methods=["GET", "POST"])
@bp.route("/v1/affiliate", methods=["GET", "POST"])
@bp.route("/v1/funnelmetrics", methods=["GET", "POST"])
@bp.route("/v1/products", methods=["GET", "POST"])
@bp.route("/v1/products/<path:rest>", methods=["GET", "POST"])
@bp.route("/v2/products", methods=["GET", "POST"])
@bp.route("/v1/user/<path:rest>", methods=["GET", "POST"])
def quiet(rest=None):
    """Everything the store would answer and a private library has no opinion about."""
    return jsonify({})


@bp.route("/v1/library/downloadkeys", methods=["GET", "POST"])
@bp.route("/v1/library/downloadlink", methods=["GET", "POST"])
def download_keys():
    """The key exchange a store book needs before it can be opened.

    A book served from your own library carries no protection, so there is no key to hand
    over and the device downloads straight from the address in the sync answer. What matters
    is that this address answers at all: the resource table names it, and a device that asks
    here and gets nothing back can abandon a download it has already reported as finished.
    """
    return jsonify({})


@bp.route("/v1/library/search", methods=["GET", "POST"])
def library_search():
    """Searching the library from the device is not mirrored, so the result is empty."""
    return jsonify([])


@bp.route("/v1/library/<ids>", methods=["GET", "POST", "DELETE"])
def entitlements(ids):
    """Adding or removing a book from the device side.

    The library lives in Audiobookshelf and the bridge only reads it, so nothing is created
    or deleted here. The address is answered rather than left to fail because the resource
    table advertises it.
    """
    return jsonify({})


@bp.route("/", methods=["GET"])
def root():
    return jsonify({"Resources": {}})
