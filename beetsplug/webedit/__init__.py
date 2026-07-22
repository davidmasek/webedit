"""webedit: a web GUI to view and edit beets tags.

This plugin serves a small single-page web app that lets you browse albums
(with cover art), open one, and edit the album-level fields plus every track's
fields in a prefilled form -- the ``beet edit`` experience in a browser.

The HTTP/serving structure (module-level Flask ``app``, ``g.lib`` wiring, art
serving, the ``Subcommand`` that runs the server) follows the bundled
``beetsplug/web`` plugin.  The safe-type-aware field handling (``_safe_value``,
``apply_`` logic and safe-value handling) is adapted from ``beetsplug/edit``.
"""

from __future__ import annotations

import os
from collections import Counter, OrderedDict

import flask
import mediafile
from flask import g

from beets import ui, util
from beets.dbcore import types
from beets.library import Album, Item
from beets.plugins import BeetsPlugin

# These "safe" types can avoid the format/parse cycle that most fields go
# through: they are safe to edit with native (JSON) types. Adapted from
# beetsplug/edit.py.
SAFE_TYPES = (
    types.BaseFloat,
    types.BaseInteger,
    types.Boolean,
    types.DelimitedString,
)

# Fields we never expose as editable (protects id/path from being clobbered).
# The `id` is sent separately so the client can identify objects.
ALWAYS_IGNORE = {"id", "path", "artpath"}

# Read-only context fields shown alongside the editable ones so a page has
# enough identity to be useful. Artist roles are edited via the artist picker
# ("move to artist"), never as raw text, so they live here rather than in the
# editable set.
ALBUM_CONTEXT_FIELDS = {"albumartist"}
TRACK_CONTEXT_FIELDS = {"artist"}
TRACK_PAGE_CONTEXT_FIELDS = {"artist", "album", "albumartist"}


def _safe_value(obj, key, value):
    """Whether `value` is safe to trust as returned unchanged for `key`.

    Ensures values do not change type through the JSON edit round-trip.
    """
    if value is None:
        return True
    typ = obj._type(key)
    if not isinstance(typ, SAFE_TYPES):
        return False
    try:
        return isinstance(value, typ.model_type)
    except TypeError:
        # Parameterized generic model_type (e.g. list[str] for
        # DelimitedString on Python 3.9): can't isinstance-check it, so treat
        # the value as not-directly-safe and let it round-trip via set_parse.
        return False


def _field_kind(obj, key):
    """A coarse type tag ("bool"/"int"/"float"/"str") for the frontend so it
    can pick the right input widget."""
    typ = obj._type(key)
    if isinstance(typ, types.Boolean):
        return "bool"
    if isinstance(typ, types.BaseInteger):
        return "int"
    if isinstance(typ, types.BaseFloat):
        return "float"
    return "str"


def _json_value(obj, key):
    """Return a JSON-friendly, editable representation of `obj[key]`.

    Native scalars pass through; anything else (lists from DelimitedString,
    bytes, dates, ...) is rendered as its formatted string, matching how the
    edit plugin stringifies non-safe values.
    """
    value = obj[key]
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, (int, float, str)):
        return value
    return obj.formatted().get(key, "")


def _serialize(obj, editable_fields, default_fields):
    """Serialize an Item or Album for the editor.

    Returns ``{"id", "fields": {name: value}, "meta": {name: {...}}}`` where
    each field's ``meta`` records its ``kind``, whether it is ``editable`` in
    this context, and whether it is shown by ``default`` (before "show all").
    Everything not editable is display-only.
    """
    fields = {}
    meta = {}
    for key in sorted(obj.keys()):
        if key in ALWAYS_IGNORE:
            continue
        fields[key] = _json_value(obj, key)
        meta[key] = {
            "kind": _field_kind(obj, key),
            "editable": key in editable_fields,
            "default": key in default_fields,
        }
    return {"id": obj.id, "fields": fields, "meta": meta}


def _apply(obj, data, allowed):
    """Set the fields of `obj` from `data` (opposite of `_serialize`).

    Only keys in ``allowed`` (and never a protected field) are applied, so the
    curated editable set is enforced server-side regardless of what the client
    sends. Safe values that stayed their safe type are assigned directly;
    everything else is parsed from a string via ``set_parse`` (adapted from
    beetsplug/edit.py).
    """
    for key, value in data.items():
        if key not in allowed or key in ALWAYS_IGNORE:
            continue
        if _safe_value(obj, key, value):
            obj[key] = value
        else:
            obj.set_parse(key, "" if value is None else str(value))


# --- Flask app (mirrors beetsplug/web) --------------------------------------

# Directory this module lives in; also where ``static/`` sits.
_HERE = os.path.dirname(os.path.abspath(__file__))

# Pass ``root_path``/``instance_path`` explicitly so Flask never tries to
# auto-discover them. When beets loads a plugin from ``pluginpath`` it patches
# ``beetsplug.__path__`` at runtime, but Flask's ``find_package`` re-resolves
# the namespace via ``importlib.util.find_spec`` and doesn't see that patch,
# which otherwise raises ``StopIteration`` here.
app = flask.Flask(
    __name__, root_path=_HERE, instance_path=os.path.join(_HERE, "instance")
)


@app.before_request
def before_request():
    g.lib = app.config["lib"]


def _cfg_fields(key):
    """The configured editable field set under ``key``."""
    return set(app.config["webedit_config"][key].as_str_seq())


def _album_editable():
    """Album-level fields the album page lets you edit directly."""
    return _cfg_fields("albumfields")


def _track_editable():
    """Track fields editable inline within an album."""
    return _cfg_fields("itemfields")


def _track_page_editable():
    """Track fields editable on a dedicated track page (adds lyrics, which has
    its own long-text widget)."""
    return _track_editable() | {"lyrics"}


def _album_payload(album):
    """Serialized album + its tracks, sorted by (disc, track, title)."""
    a_edit = _album_editable()
    t_edit = _track_editable()
    items = sorted(
        album.items(),
        key=lambda it: (it.disc or 0, it.track or 0, (it.title or "").lower()),
    )
    return {
        "album": _serialize(album, a_edit, a_edit | ALBUM_CONTEXT_FIELDS),
        "items": [
            _serialize(item, t_edit, t_edit | TRACK_CONTEXT_FIELDS)
            for item in items
        ],
    }


def _item_payload(item):
    """Serialized single item for the track page (all fields; the curated set
    is editable, the rest read-only), plus its album membership for links."""
    edit = _track_page_editable()
    ser = _serialize(item, edit, edit | TRACK_PAGE_CONTEXT_FIELDS)
    ser["album_id"] = item.album_id
    return {"item": ser}


@app.route("/")
def home():
    return flask.send_from_directory(os.path.join(_HERE, "static"), "index.html")


@app.route("/api/config")
def config_():
    return flask.jsonify(
        readonly=app.config["webedit_config"]["readonly"].get(bool)
    )


@app.route("/api/albums")
def albums():
    out = []
    for album in g.lib.albums():
        out.append(
            {
                "id": album.id,
                "album": album.album,
                "albumartist": album.albumartist,
                "year": album.year,
                "tracks": len(album.items()),
                "has_art": bool(album.artpath),
            }
        )
    out.sort(key=lambda a: ((a["albumartist"] or "").lower(), a["year"] or 0))
    with g.lib.transaction() as tx:
        count = tx.query("SELECT COUNT(*) FROM items WHERE album_id IS NULL")[0][0]
        cover_rows = tx.query(
            "SELECT id FROM items WHERE album_id IS NULL ORDER BY id LIMIT 4"
        )
    return flask.jsonify(
        albums=out,
        singletons=count,
        singleton_cover_ids=[r[0] for r in cover_rows],
    )


@app.route("/api/album/<int:album_id>")
def album(album_id):
    album = g.lib.get_album(album_id)
    if not album:
        return flask.abort(404)
    return flask.jsonify(**_album_payload(album))


# Resolved embedded-art results as (mime, bytes) or None (scanned, none found),
# keyed by "a<album id>" / "i<item id>". Bounded LRU so a large library can't
# grow this without limit. Albums with an external cover file bypass it.
_ART_CACHE_MAX = 256
_art_cache = OrderedDict()


def _read_embedded_art(path):
    """Embedded art of a single file as ``(mime, data)``, or ``None``.

    Prefers a front-cover image; falls back to the first image present.
    """
    try:
        images = mediafile.MediaFile(util.syspath(path)).images or []
    except Exception:  # noqa: BLE001 - unreadable file: just skip it
        return None
    if not images:
        return None
    chosen = images[0]
    for img in images:
        if img.type == mediafile.ImageType.front:
            chosen = img
            break
    if chosen.data:
        return (chosen.mime_type or "image/jpeg", chosen.data)
    return None


def _cached_art(key, resolve):
    """Memoize ``resolve()`` (which returns ``(mime, data)`` or ``None``) in the
    bounded LRU under ``key``."""
    if key in _art_cache:
        _art_cache.move_to_end(key)
        return _art_cache[key]
    result = resolve()
    _art_cache[key] = result
    while len(_art_cache) > _ART_CACHE_MAX:
        _art_cache.popitem(last=False)
    return result


def _album_embedded_art(album):
    """Art embedded in one of the album's tracks, or ``None``."""
    for item in album.items():
        art = _read_embedded_art(item.path)
        if art:
            return art
    return None


# Art rarely changes and the grid re-requests it on every navigation, so let
# the browser cache it briefly to avoid reload flicker.
_ART_MAX_AGE = 300


def _cache_art(resp):
    resp.headers["Cache-Control"] = f"private, max-age={_ART_MAX_AGE}"
    return resp


def _art_response(art):
    if art is None:
        return flask.abort(404)
    mime, data = art
    return _cache_art(flask.Response(data, mimetype=mime))


@app.route("/api/album/<int:album_id>/art")
def album_art(album_id):
    album = g.lib.get_album(album_id)
    if not album:
        return flask.abort(404)
    # 1) External cover file (fast path, reflects on-disk changes).
    if album.artpath and os.path.isfile(util.syspath(album.artpath)):
        return _cache_art(flask.send_file(util.syspath(album.artpath)))
    # 2) Fall back to art embedded in a track (cached).
    return _art_response(
        _cached_art(f"a{album_id}", lambda: _album_embedded_art(album))
    )


@app.route("/api/item/<int:item_id>/art")
def item_art(item_id):
    item = g.lib.get_item(item_id)
    if not item:
        return flask.abort(404)
    return _art_response(
        _cached_art(f"i{item_id}", lambda: _read_embedded_art(item.path))
    )


@app.route("/api/album/<int:album_id>", methods=["PATCH"])
def update_album(album_id):
    cfg = app.config["webedit_config"]
    if cfg["readonly"].get(bool):
        return flask.abort(405)

    album = g.lib.get_album(album_id)
    if not album:
        return flask.abort(404)

    payload = flask.request.get_json(force=True) or {}
    a_edit = _album_editable()
    t_edit = _track_editable()

    # Apply album-level changes first, then per-track changes on freshly
    # loaded items so track edits win over inherited album fields.
    album_data = payload.get("album") or {}
    _apply(album, album_data, a_edit)
    if album._dirty:
        album.try_sync(True, False)

    for item_payload in payload.get("items") or []:
        item_id = item_payload.get("id")
        if item_id is None:
            continue
        item = g.lib.get_item(int(item_id))
        if not item or item.album_id != album_id:
            continue
        data = {k: v for k, v in item_payload.items() if k != "id"}
        _apply(item, data, t_edit)
        if item._dirty:
            item.try_sync(True, False)

    # Return the fresh, normalized state so the UI can re-render.
    return flask.jsonify(**_album_payload(g.lib.get_album(album_id)))


@app.route("/api/item/<int:item_id>")
def item_detail(item_id):
    item = g.lib.get_item(item_id)
    if not item:
        return flask.abort(404)
    return flask.jsonify(**_item_payload(item))


@app.route("/api/item/<int:item_id>", methods=["PATCH"])
def update_item(item_id):
    if app.config["webedit_config"]["readonly"].get(bool):
        return flask.abort(405)
    item = g.lib.get_item(item_id)
    if not item:
        return flask.abort(404)
    payload = flask.request.get_json(force=True) or {}
    data = payload.get("item") or {}
    data = {k: v for k, v in data.items() if k != "id"}
    _apply(item, data, _track_page_editable())
    if item._dirty:
        item.try_sync(True, False)
    return flask.jsonify(**_item_payload(g.lib.get_item(item_id)))


# --- Singletons (album-less tracks) -----------------------------------------


def _singleton_items():
    """All album-less items, sorted by artist then title."""
    return sorted(
        g.lib.items("singleton:true"),
        key=lambda it: ((it.artist or "").lower(), (it.title or "").lower()),
    )


@app.route("/api/singletons")
def singletons():
    """Album-less tracks as a light list; each links to its own track page."""
    items = [
        {"id": it.id, "title": it.title, "artist": it.artist}
        for it in _singleton_items()
    ]
    return flask.jsonify(items=items)


@app.route("/api/item/<int:item_id>/reassign", methods=["POST"])
def reassign_item(item_id):
    """Move a track to a different album, or detach it into a singleton.

    Body: ``{"target": <album_id>}`` to move into that album, or
    ``{"target": "single"}`` to make it album-less. Only the DB/tags change;
    the file is relocated later via "Organize files" (its destination now
    reflects the new grouping).
    """
    if app.config["webedit_config"]["readonly"].get(bool):
        return flask.abort(405)

    item = g.lib.get_item(item_id)
    if not item:
        return flask.abort(404)

    target = (flask.request.get_json(force=True) or {}).get("target")
    old_album_id = item.album_id

    if target in (None, "single", "singleton"):
        item.album_id = None
    else:
        try:
            target_album = g.lib.get_album(int(target))
        except (TypeError, ValueError):
            return flask.abort(400)
        if not target_album:
            return flask.abort(404)
        if target_album.id == old_album_id:
            return flask.jsonify(ok=True, album_id=old_album_id)
        # Inherit the target album's shared fields, mirroring add_album().
        for key in Album.item_keys:
            item[key] = target_album[key]
        item.album_id = target_album.id

    item.try_sync(True, False)  # write tags + store, no move

    # Drop a source album that no longer has any tracks.
    if old_album_id and old_album_id != item.album_id:
        old = g.lib.get_album(old_album_id)
        if old and not old.items():
            old.remove()

    for aid in (old_album_id, item.album_id):
        if aid:
            _art_cache.pop(f"a{aid}", None)

    return flask.jsonify(ok=True, album_id=item.album_id)


# --- Artists (edit an artist as an entity, synced across occurrences) --------
#
# beets has no artist table: artists are denormalized name + MB-id fields on
# every item (role "artist") and album (role "albumartist"). We treat an artist
# as its name and let you edit the canonical name / sort name / MusicBrainz id
# once, applying it to every item and album where that name appears.


def _set_artist_role(obj, role, old_name, name, sort, mb_id):
    """Set an artist role's whole family of fields on ``obj``.

    ``role`` is "artist" (items) or "albumartist" (albums/items). beets keeps
    both singular fields (``artist``, ``artist_sort``, ``mb_artistid``) and
    plural list fields (``artists``, ``artists_sort``, ``mb_artistids``), and
    on write the plural forms take precedence -- so both must be updated or the
    change won't stick in the file. The plural forms are only touched when the
    value is single-artist, to avoid clobbering genuine features/collaborations.
    """
    obj[role] = name
    obj[f"{role}_sort"] = sort
    obj[f"mb_{role}id"] = mb_id
    if obj.get(f"{role}_credit") in (old_name, "", None):
        obj[f"{role}_credit"] = name

    if len(obj.get(f"{role}s") or []) <= 1:  # single-artist: keep lists in sync
        obj[f"{role}s"] = [name] if name else []
        obj[f"{role}s_sort"] = [sort] if sort else []
        obj[f"mb_{role}ids"] = [mb_id] if mb_id else []
        if obj.get(f"{role}s_credit") in ([old_name], [], None):
            obj[f"{role}s_credit"] = [name] if name else []


def _artist_occurrences(name):
    """(item ids where artist==name, album ids where albumartist==name)."""
    with g.lib.transaction() as tx:
        items = [r[0] for r in tx.query(
            "SELECT id FROM items WHERE artist = ?", (name,))]
        albums = [r[0] for r in tx.query(
            "SELECT id FROM albums WHERE albumartist = ?", (name,))]
    return items, albums


@app.route("/api/artists")
def artists():
    with g.lib.transaction() as tx:
        alb = tx.query(
            "SELECT albumartist, COUNT(*), MIN(id) FROM albums "
            "WHERE albumartist != '' GROUP BY albumartist"
        )
        trk = tx.query(
            "SELECT artist, COUNT(*), MIN(id) FROM items "
            "WHERE artist != '' GROUP BY artist"
        )
    by_name = {}
    for name, n, album_id in alb:
        d = by_name.setdefault(
            name, {"name": name, "albums": 0, "tracks": 0, "art": None}
        )
        d["albums"] = n
        d["art"] = {"type": "album", "id": album_id}
    for name, n, item_id in trk:
        d = by_name.setdefault(
            name, {"name": name, "albums": 0, "tracks": 0, "art": None}
        )
        d["tracks"] = n
        if d["art"] is None:
            d["art"] = {"type": "item", "id": item_id}
    out = sorted(by_name.values(), key=lambda a: a["name"].lower())
    return flask.jsonify(artists=out)


@app.route("/api/artist")
def artist():
    name = flask.request.args.get("name", "")
    if not name:
        return flask.abort(400)
    item_ids, album_ids = _artist_occurrences(name)

    sorts, mbs = Counter(), Counter()
    tracks, albums = [], []
    for iid in item_ids:
        it = g.lib.get_item(iid)
        if not it:
            continue
        sorts[it.artist_sort] += 1
        mbs[it.mb_artistid] += 1
        tracks.append({
            "id": it.id, "title": it.title,
            "album": it.album, "album_id": it.album_id,
        })
    for aid in album_ids:
        al = g.lib.get_album(aid)
        if not al:
            continue
        sorts[al.albumartist_sort] += 1
        mbs[al.mb_albumartistid] += 1
        albums.append({"id": aid, "album": al.album, "year": al.year})

    def mode(counter):
        return counter.most_common(1)[0][0] if counter else ""

    tracks.sort(key=lambda t: ((t["album"] or "").lower(), (t["title"] or "").lower()))
    albums.sort(key=lambda a: (a["year"] or 0, (a["album"] or "").lower()))
    if album_ids:
        art = {"type": "album", "id": min(album_ids)}
    elif item_ids:
        art = {"type": "item", "id": min(item_ids)}
    else:
        art = None
    return flask.jsonify(
        name=name,
        sort=mode(sorts),
        mb_id=mode(mbs),
        sort_varies=len(sorts) > 1,
        mb_varies=len(mbs) > 1,
        art=art,
        albums=albums,
        tracks=tracks,
    )


@app.route("/api/artist", methods=["PATCH"])
def update_artist():
    if app.config["webedit_config"]["readonly"].get(bool):
        return flask.abort(405)
    payload = flask.request.get_json(force=True) or {}
    old_name = payload.get("old_name")
    if not old_name:
        return flask.abort(400)
    name = payload.get("name", old_name)
    sort = payload.get("sort", "")
    mb_id = payload.get("mb_id", "")

    item_ids, album_ids = _artist_occurrences(old_name)
    for iid in item_ids:
        it = g.lib.get_item(iid)
        if not it:
            continue
        _set_artist_role(it, "artist", old_name, name, sort, mb_id)
        if it._dirty:
            it.try_sync(True, False)
    for aid in album_ids:
        al = g.lib.get_album(aid)
        if not al:
            continue
        _set_artist_role(al, "albumartist", old_name, name, sort, mb_id)
        if al._dirty:
            al.try_sync(True, False)  # stores, propagates + writes item files

    return flask.jsonify(ok=True, name=name)


def _resolve_artist(name):
    """Best-guess ``(sort, mb_id)`` for an artist name from its existing
    occurrences, so "move to artist" keeps the MusicBrainz id in sync. When the
    name is new (no occurrences), the sort defaults to the name and the id is
    left blank.
    """
    item_ids, album_ids = _artist_occurrences(name)
    sorts, mbs = Counter(), Counter()
    for iid in item_ids:
        it = g.lib.get_item(iid)
        if it:
            sorts[it.artist_sort] += 1
            mbs[it.mb_artistid] += 1
    for aid in album_ids:
        al = g.lib.get_album(aid)
        if al:
            sorts[al.albumartist_sort] += 1
            mbs[al.mb_albumartistid] += 1
    sort = (sorts.most_common(1)[0][0] if sorts else "") or name
    mb_id = mbs.most_common(1)[0][0] if mbs else ""
    return sort, mb_id


@app.route("/api/album/<int:album_id>/set-artist", methods=["POST"])
def set_album_artist(album_id):
    """Point an album at a different album artist (entity-aware). Resolves the
    target name's canonical sort/MB-id and syncs the whole role family."""
    if app.config["webedit_config"]["readonly"].get(bool):
        return flask.abort(405)
    album = g.lib.get_album(album_id)
    if not album:
        return flask.abort(404)
    name = ((flask.request.get_json(force=True) or {}).get("name") or "").strip()
    if not name:
        return flask.abort(400)
    sort, mb_id = _resolve_artist(name)
    _set_artist_role(album, "albumartist", album.albumartist, name, sort, mb_id)
    if album._dirty:
        album.try_sync(True, False)
    return flask.jsonify(**_album_payload(g.lib.get_album(album_id)))


@app.route("/api/item/<int:item_id>/set-artist", methods=["POST"])
def set_item_artist(item_id):
    """Point a track at a different artist (entity-aware, single item)."""
    if app.config["webedit_config"]["readonly"].get(bool):
        return flask.abort(405)
    item = g.lib.get_item(item_id)
    if not item:
        return flask.abort(404)
    name = ((flask.request.get_json(force=True) or {}).get("name") or "").strip()
    if not name:
        return flask.abort(400)
    sort, mb_id = _resolve_artist(name)
    _set_artist_role(item, "artist", item.artist, name, sort, mb_id)
    if item._dirty:
        item.try_sync(True, False)
    return flask.jsonify(**_item_payload(g.lib.get_item(item_id)))


# --- Organize files (relocate to match the path format) ---------------------


def _relpath(path):
    """Display `path` (bytes) relative to the library directory."""
    disp = util.displayable_path(path)
    root = util.displayable_path(g.lib.directory)
    try:
        return os.path.relpath(disp, root)
    except ValueError:
        return disp


def _pending_moves():
    """Items whose on-disk path doesn't match their path-format destination.

    Returns a list of albums, each with the tracks that would move. Singleton
    (album-less) items are grouped under a synthetic entry with ``id`` None.
    """
    by_album = {}
    for item in g.lib.items():
        dest = item.destination()
        if dest == item.path:
            continue
        key = item.album_id
        group = by_album.get(key)
        if group is None:
            if key:
                album = g.lib.get_album(key)
                group = {
                    "id": key,
                    "album": album.album if album else "",
                    "albumartist": album.albumartist if album else "",
                    "moves": [],
                }
            else:
                group = {
                    "id": None,
                    "album": "(no album)",
                    "albumartist": "",
                    "moves": [],
                }
            by_album[key] = group
        group["moves"].append(
            {
                "id": item.id,
                "from": _relpath(item.path),
                "to": _relpath(dest),
            }
        )
    return sorted(
        by_album.values(),
        key=lambda a: ((a["albumartist"] or "").lower(), (a["album"] or "").lower()),
    )


@app.route("/api/pending-moves")
def pending_moves():
    groups = _pending_moves()
    count = sum(len(g_["moves"]) for g_ in groups)
    return flask.jsonify(albums=groups, count=count)


@app.route("/api/apply-moves", methods=["POST"])
def apply_moves():
    if app.config["webedit_config"]["readonly"].get(bool):
        return flask.abort(405)

    # Recompute server-side rather than trusting the client's paths.
    groups = _pending_moves()
    moved_files = 0
    organized = 0
    errors = []
    for group in groups:
        pending = len(group["moves"])
        try:
            if group["id"] is not None:
                # Moving the album relocates its tracks and cover art together
                # and prunes now-empty source directories.
                g.lib.get_album(group["id"]).move()
            else:
                for mv in group["moves"]:
                    g.lib.get_item(mv["id"]).move(store=True)
            moved_files += pending
            organized += 1
        except Exception as exc:  # noqa: BLE001 - report, don't abort the batch
            errors.append({"album": group["album"], "error": str(exc)})
    return flask.jsonify(
        moved_files=moved_files, organized_albums=organized, errors=errors
    )


# --- Plugin hook ------------------------------------------------------------


class WebEditPlugin(BeetsPlugin):
    def __init__(self):
        super().__init__()
        self.config.add(
            {
                "host": "127.0.0.1",
                "port": 8338,
                "readonly": False,
                # Curated *editable* field sets. Everything else is shown
                # read-only (behind "show all fields" on the track page).
                # Artist roles are edited via the artist picker, not raw text.
                "itemfields": "title track genre year",
                "albumfields": "album year genre",
            }
        )

    def commands(self):
        cmd = ui.Subcommand("webedit", help="start the web tag editor")
        cmd.parser.add_option(
            "-d", "--debug", action="store_true", default=False,
            help="debug mode",
        )

        def func(lib, opts, args):
            if args:
                self.config["host"] = args.pop(0)
            if args:
                self.config["port"] = int(args.pop(0))

            app.config["lib"] = lib
            app.config["webedit_config"] = self.config
            app.config["JSONIFY_PRETTYPRINT_REGULAR"] = False

            app.run(
                host=self.config["host"].as_str(),
                port=self.config["port"].get(int),
                debug=opts.debug,
                threaded=True,
            )

        cmd.func = func
        return [cmd]
