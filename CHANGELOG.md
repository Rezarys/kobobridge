# Changelog

## 0.2.3

- A book whose files are missing from disk is no longer offered to the reader. Audiobookshelf keeps such an item in the library listing and marks it `isMissing`; the bridge went on offering it, so a reader could list a book it cannot download. Items marked `isMissing` are now skipped when a library is listed. A book already on a reader stays there: the bridge never tells a reader to remove a book.

Fixed by @JimminyRiggit, in pull request 10, with a test.

## 0.2.2

- Reading progress now survives a restart. The bridge kept it in memory only, so every restart of the bridge or its container lost it, although the README says it is kept in a file. It is now written to `kobobridge/reading-state.json` under `$XDG_DATA_HOME`, or under `~/.local/share` when that is not set. In the container image that is `/data/kobobridge/reading-state.json`, so it lasts as long as the volume mounted on `/data`.
- A book is no longer reported as changed to a reader that never received it. In a sync sent over several batches, the cursor on the time a book was added moved forward after each batch, so a book added early and edited late, which falls in a later batch, was already behind that cursor and was sent as a change to a book the reader did not have. The cursor now moves only once the last batch is sent.

Both fixed by @JimminyRiggit, in pull requests 8 and 9, with a test for each.

## 0.2.1

- More than a hundred books sharing one modified time in Audiobookshelf now all reach the reader. A sync is sent in batches of a hundred, and the reader's cursor is a time. When a whole batch shared one time, as after a bulk import or a bulk edit, the cursor moved onto that time and every book of the group past the first hundred was skipped for good. The cursor now also carries the identifier of the last book sent when it stops inside such a group, and the next batch resumes there. Tokens written by earlier versions still read as before.

## 0.2.0

- `KOBOBRIDGE_COLLECTION_ID` syncs one Audiobookshelf collection instead of the whole library. It needs a paid key in `KOBOBRIDGE_LICENSE_KEY`; sales are not open yet, so in this version no key unlocks it. Without a valid key the bridge logs why and syncs the whole library, exactly as before. Syncing the whole library stays free, and so does every bug fix. The code is MIT like the rest; the key is how you pay for the feature, not a permission you need.
- A book put in the collection after the reader's last sync is still sent: the bridge notes when it first saw each book in the collection, in `collection-seen.json`, and treats the book as added at that moment.
- In this version every key is refused locally and nothing is sent to the license server. Once sales are open, a start that has both settings checks the key with the Lemon Squeezy license server, one request to check it and one to activate it, and keeps the result in `license.json` beside the reading state; later starts read that file and make no network call. The key itself is not written to disk, only a hash of it. These requests are the only ones the bridge makes to anything other than your Audiobookshelf, and they are only made when both settings are present.

## 0.1.5

- `/v1/categories/<id>` answers rather than 404s. 0.1.3 added `/v1/categories`, but a reader asks for a child of it: a Libra Colour on 4.46 asks nine times while it draws its home screen, and every one of those was a 404.
- A book this bridge does not serve is answered with an empty body and a success status instead of 404, on both `/v1/library/<id>/metadata` and `/v1/library/<id>/state`. A reader holds books from whatever it was synced to before, and it asks about those too. A 404 says the request itself was wrong, so the reader has no reason to stop asking, and the same set of books failed on every sync pass. This is what the long standing open implementation of this protocol answers when it is not proxying to the manufacturer's store, which is this project's permanent position.
- An identifier that is not shaped like a UUID no longer costs a full listing of the library. Every identifier this bridge mints is a version 5 UUID, so a plain number cannot be in any listing however recent, and asking the library again for one was work that could not succeed. On a library of two thousand books the first such request in each sync pass paid a listing of the whole library.

The last two were reported by @zeeohee0 in issue 3, with a log showing the same identifiers, about thirty five of them, failing on every pass. The first was fixed by @Bothari in pull request 5.

## 0.1.4

- Covers are asked for at one of three widths instead of at whatever size the reader asked for. Audiobookshelf renders a cover by starting ffmpeg, one process per rendering, and caches the result under the exact dimensions it was asked for, so an unrounded size was a fresh process every time and never a cache hit.
- No height is sent with a cover any more, only a width. A height as well stretched the cover to fit the reader's frame rather than keeping its own proportions, and it made the server hold one rendering per pair of dimensions rather than one per width.
- A book that has no cover art is reported as missing rather than as a server failure. Audiobookshelf answers 404 for such a book, and that was being passed on as 502, which says the server is broken rather than that this one book has no picture. A client handed a server fault may give up on the covers that follow it.
- A library too large for one answer is now listed once for the whole sync rather than once per round. A library of two thousand books is sent over about twenty rounds, and each round read the whole library again. The listing is the slow step: it holds a lock, and it resolves the true size of every new book one request at a time. It also meant books could shift under the reader's cursor between two rounds.
- A cover asked for a book that is not in the listing no longer forces a full listing of its own. A reader asking for a burst of such covers queued one listing per request, each waiting on the last, and nothing else was served in the meantime.
- A lookup that cannot reach Audiobookshelf answers 502 instead of failing with a stack trace.

Reported by @zeeohee0 in issue 3.

## 0.1.3

- The bridge logs what it does. Every call from the reader is written with its status, its size and how long it took, a library listing reports how many books it found and how long it took, and a failure names the book it was about when the bridge knows which one it was. The device token is replaced with `<token>` in the log, so a log can be pasted into a bug report as it is. `--log-level debug` adds every call made to Audiobookshelf. Before this, the server ran under waitress, which writes nothing per request, and there was no way to tell a reader that never asked for a cover from one that asked and got an error.
- The container image sets `PYTHONUNBUFFERED`. Output was block buffered because a container has no terminal attached, so lines waited in the buffer instead of reaching `docker logs` and even the startup text looked missing.
- Nine of the forty nine addresses handed to the reader answered 404, among them `get_download_keys` and `get_download_link`, the pair a reader asks for when it begins a download. The others were `add_entitlement`, `delete_entitlement`, `library_search`, `categories`, `configuration_data`, `funnel_metrics` and `productsv2`. All of them now answer. A test walks the whole table and fails if any address in it refuses.
- Covers now carry their length through from Audiobookshelf, so a served cover shows its size in the log instead of a dash.
- `kobobridge --version` reported 0.1.1 while the package was 0.1.2.

Reported by @zeeohee0 in issue 3.

## 0.1.2

- Download sizes are now the size of the ebook rather than the size of the whole library item. A library listing never carries `ebookFile`, so the size reported to the reader fell back to `media.size`, which on an item holding an audiobook and an ebook is the audio: one 716 KB epub was advertised as 419 MB, and a library of 1,374 books as 781 GB against 5 GB on disk. The true figure is read with a one byte ranged request and cached against the item's `updatedAt`, so only new or changed books are ever fetched. Reported and fixed by @Bothari.
- Covers are asked for as jpeg. The route the reader reads is `image.jpg`, and Audiobookshelf answers webp to any request whose `Accept` header is `*/*`.

## 0.1.1

- The readme no longer points at a container image that is not published. Build it from the `Dockerfile` in the repository instead.

## 0.1.0

First release.

- Serves the eReader sync protocol in front of an Audiobookshelf library, read only.
- Sends epub and kepub files, with covers, authors, series and descriptions.
- Cuts large libraries into batches so a first sync completes.
- Keeps reading progress pushed by the reader in a local file, never in Audiobookshelf.
- No telemetry, and no call to any server other than your own Audiobookshelf.
