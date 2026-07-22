# webedit — developer notes

A beets plugin serving a web GUI to view/edit tags. Backend reuses patterns from
beets' bundled `web` plugin (Flask app, `g.lib`, art serving, the `Subcommand`
that runs the server) and `edit` plugin (safe-type-aware field handling).

## Layout

- `beetsplug/webedit/__init__.py` — plugin + Flask app + all routes.
- `beetsplug/webedit/static/index.html` — single-page frontend (vanilla JS, no build step).
- No `beetsplug/__init__.py` — see namespace note below.

## Gotchas & design decisions

- **Namespace packaging.** `beetsplug` is a PEP 420 *implicit* namespace package
  (beets ships no `beetsplug/__init__.py`). We must not ship one either, or a
  `pip install` would shadow beets' bundled plugins. Packaged via
  `tool.setuptools.packages.find` with `namespaces = true`.
- **Flask under `pluginpath`.** `flask.Flask(__name__)` crashes when the plugin
  is loaded from `pluginpath` (beets patches `beetsplug.__path__` at runtime, but
  Flask's `find_package` re-resolves via `importlib.util.find_spec` and misses it
  → `StopIteration`). Fixed by passing explicit `root_path`/`instance_path`.
- **Client-side routing.** The frontend is one HTML doc but every view has a
  hash URL: `#/albums`, `#/artists`, `#/singles`, `#/album/<id>`,
  `#/artist/<name>`, `#/track/<id>`. A `hashchange` handler (`onHashChange` →
  `route`) dispatches; text links are real `<a href="#/…">` anchors, cards use
  `go()`. The dirty guard lives in `onHashChange` (confirm + revert via a
  `reverting` flag so cancelling keeps the in-progress edits). Note: because it's
  one document, **backend/JS edits need a full reload** (`/?r=…`), not just a hash
  change, to take effect.
- **Read-only by default; curated editable sets.** Fields are display-only unless
  they're in a small editable set. `_serialize(obj, editable, default)` tags each
  field `editable`/`default`; `_apply(obj, data, allowed)` enforces the whitelist
  **server-side** (client can't PATCH outside it). Sets: album = `albumfields`
  (`album year genre`), track-in-album = `itemfields` (`title track genre year`),
  track page = `itemfields ∪ {lyrics}`. Artist roles are never raw-editable —
  they go through the picker (see set-artist below). There is no `ignore_fields`
  config anymore; the whitelist supersedes it.
- **Field round-trip** (from `edit.py`): scalar/"safe" values pass through as
  native JSON; everything else is stringified and parsed back via `set_parse`.
  `_safe_value` guards `isinstance(value, typ.model_type)` in a try/except because
  on Python 3.9 `DelimitedString.model_type` is `list[str]` (a parameterized
  generic that can't be isinstance-checked).
- **Saves write tags, don't move files.** `try_sync(True, False)` everywhere.
  Relocation is a separate, deliberate step — the "Organize files" button
  (`Item.destination()` vs `path`, applied via `Album/Item.move()`).
- **Album art.** Endpoint serves the external cover file (`album.artpath`) if
  present, else falls back to embedded art (via `mediafile`, preferring the front
  image and its real `mime_type`). Resolved results are cached per album in a
  bounded LRU (`_art_cache`, keyed `a<album id>` / `i<item id>`); the grid always
  requests art and relies on the `onerror` placeholder for albums with none.
  `GET /api/item/<id>/art` serves a single item's embedded art (used for the
  per-track thumbnails in the Singles view).
- **Album page vs track page.** The album page (`_album_payload`, sorted
  `(disc, track, title)`) edits album-level fields + each track's `itemfields`
  inline; the album artist is read-only there (changed via the picker). The
  **track page** (`GET/PATCH /api/item/<id>`, `_item_payload`) is the single-track
  editor: `itemfields ∪ {lyrics}` editable, `album_id` included for the back link,
  and a read-only "show all fields" dump of everything else. Field inputs render
  in a natural order (`FIELD_ORDER`: title/track/… first) rather than alphabetical.
- **Singletons** = items with `album_id IS NULL`. `GET /api/singletons` returns a
  light `{id,title,artist}` list (sorted by artist then title) rendered as the
  Singles **navigation list**; each row links to that track's page (no more inline
  multi-row singles editor / `PATCH /api/singletons`).
- **Move to artist** (`POST /api/album/<id>/set-artist`, `.../item/<id>/set-artist`,
  body `{name}`): entity-aware re-pointing of `albumartist`/`artist`. Resolves the
  target name's canonical `(sort, mb_id)` from existing occurrences
  (`_resolve_artist`, mode) so the MB id stays in sync, then applies
  `_set_artist_role` to the single object. The frontend surfaces this as the
  "Change artist" picker (existing artists + a "set to new name" affordance).
- **Artists** have no beets entity — they're denormalized name + MB-id fields on
  every item (role `artist`) and album (role `albumartist`). The Artists view
  groups by name and edits the canonical name / sort / `mb_*id` once, applying it
  to every occurrence (`update_artist` → `_set_artist_role`, then item/album
  `try_sync`). **Gotcha:** beets stores both singular (`mb_artistid`) and plural
  list (`mb_artistids`, `artists_sort`, `artists_credit`) forms, and the plural
  forms win on write — so both must be set or the change won't stick in the file.
  `_set_artist_role` updates the plural forms too, but only for single-artist
  values (to avoid clobbering features/collaborations).
- **Reassign** (`POST /api/item/<id>/reassign`): `{"target": <album_id>}` moves a
  track into that album (copying `Album.item_keys` onto the item, mirroring
  `add_album`), `{"target": "single"}` detaches it. A source album left with no
  items is removed. Files relocate later via "Organize files".
- **`readonly` config** guards every mutating endpoint (PATCH/POST → 405); GET/
  preview stays available. The frontend fetches `GET /api/config` at startup and,
  when read-only, hides Save/Organize/action controls, renders every field
  read-only (editable fields collapse to display via `editable && !READONLY` in
  `renderField`), and shows a "read-only" indicator.
- **Art caching:** art responses send `Cache-Control: private, max-age=300` so the
  browser doesn't re-fetch covers on every navigation. Server-side, resolved
  embedded art is memoised in the bounded LRU.
- **Keyboard:** Cmd/Ctrl+S saves the current view; Escape closes a modal or leaves
  a detail view.

## Endpoints

`GET /` · `GET /api/config` · `GET /api/albums` (+singleton count/cover ids) ·
`GET/PATCH /api/album/<id>` · `POST /api/album/<id>/set-artist` ·
`GET /api/album/<id>/art` · `GET/PATCH /api/item/<id>` · `GET /api/item/<id>/art` ·
`POST /api/item/<id>/reassign` · `POST /api/item/<id>/set-artist` ·
`GET /api/singletons` · `GET /api/artists` · `GET/PATCH /api/artist` ·
`GET /api/pending-moves` · `POST /api/apply-moves`.

## Local dev / testing

Scaffolding (`.venv/`, `test-config.yaml`, `testlib/`, `sample_src/`,
`reset-testlib.sh`) is gitignored — local only, `test-config.yaml` uses absolute
paths.

```sh
# one-time: python3 -m venv .venv && .venv/bin/pip install beets flask mutagen
./reset-testlib.sh                              # rebuild testlib from sample_src
.venv/bin/beet -c test-config.yaml webedit      # serve on :8338 (add -d for reload)
```

- Frontend edits: just refresh the browser (served fresh). Backend edits: restart
  (or `-d` for Flask's reloader).
- `reset-testlib.sh` imports album folders as-is and `Non-Album/` as singletons,
  and sets external art only on the synthetic albums so the embedded-art fallback
  is exercised by the real ones.
- Verify writes hit both DB and file: `beet -c test-config.yaml ls -f …` and
  `mediafile.MediaFile(path)`.
