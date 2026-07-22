# beets-webedit

A [beets][] plugin that serves a small **web GUI to view and edit your tags** —
the `beet edit` experience, but in a browser form with every field prefilled and
album cover art on display.

- Browse your albums (and artists) as a grid of covers. Every album, artist and
  track is a link, and every view has its own URL you can bookmark or share.
- **Album page** — edit the album's name, year and genre, and every track's
  title, track number, genre and year inline. The album artist is shown as a
  link and changed via a picker, not free text.
- **Track page** — a focused editor for one track: its core fields plus a
  roomy **lyrics** editor, a **"show all fields"** view (read-only) for
  everything else, and actions to move it between albums or artists.
- **Read-only by default.** Only a small, curated set of fields is editable;
  everything else is shown for reference. The surface is small on purpose, so
  edits are deliberate and hard to get wrong.
- Album art is shown (view-only) — from an external cover file, or falling back
  to art embedded in the tracks.
- Album-less **singletons** are grouped under a **Singles** list. Any track can
  be **moved to another album** or **made a single**.
- **Artists as entities.** Editing an artist's name, sort name or MusicBrainz ID
  propagates — in sync — to every album and track under that artist. "Move to
  artist" reuses the same machinery to keep the MusicBrainz ID consistent.
- An **"Organize files"** button previews every file whose location no longer
  matches beets' path format (e.g. after renaming an album) and relocates them
  in one click — the `beet move` operation, from the browser.

Edits are written straight back to your files' tags and the beets database using
beets' own machinery (`try_sync`), with the same safe-type/parse handling the
built-in `edit` plugin uses.

[beets]: https://beets.io

## Install

The plugin must live in the **same Python environment as beets**. How you add
it depends on how beets itself was installed.

**1. Recommended — install the package (no `pluginpath` needed):**

```sh
# beets installed with pipx (the common case):
pipx inject beets /path/to/webedit

# beets installed with pip in a venv/global env:
pip install /path/to/webedit
```

Then enable it:

```yaml
# ~/.config/beets/config.yaml
plugins: webedit
```

Because `beetsplug` is a namespace package, an installed `webedit` is picked up
automatically — no `pluginpath` required, and it coexists with beets' bundled
plugins.

**2. From a checkout, without installing** — point beets at the `beetsplug`
directory (note: the `beetsplug` dir itself, not its parent):

```yaml
# ~/.config/beets/config.yaml
pluginpath: /path/to/webedit/beetsplug
plugins: webedit
```

> Homebrew's beets ships its own isolated environment; the cleanest path there
> is to install beets with `pipx` instead and use `pipx inject` as above.

### Docker (e.g. the LinuxServer.io beets image)

No extra Python dependencies are needed beyond Flask, which the
[linuxserver/beets][lsio] image already bundles for its `web` plugin.

Mount the plugin onto the config volume (survives container recreation, no
rebuild) and enable it via `pluginpath`. Assuming `/config` is bind-mounted from
a host folder:

```sh
mkdir -p /path/to/config/plugins
cp -r /path/to/webedit/beetsplug/webedit /path/to/config/plugins/
# → the container sees it at /config/plugins/webedit
```

```yaml
# config.yaml
pluginpath: /config/plugins
plugins:
  - webedit
webedit:
  host: 0.0.0.0     # required in Docker — 127.0.0.1 only binds inside the
                    # container and won't be reachable from the host
  port: 8338
```

Then run the server (as a separate process; wire it into your compose however
you like):

```sh
beet webedit 0.0.0.0 8338
```

[lsio]: https://docs.linuxserver.io/images/docker-beets/

## Usage

```sh
beet webedit                 # serve on http://127.0.0.1:8338
beet webedit 0.0.0.0 9000    # custom host and port
beet webedit -d              # Flask debug mode
```

Then open <http://127.0.0.1:8338> in your browser.

## Configuration

```yaml
webedit:
  host: 127.0.0.1
  port: 8338
  readonly: no             # set to `yes` to disable saving (PATCH/POST -> 405)
  # The *editable* field sets. Everything else is shown read-only. Artist
  # roles (artist/albumartist) are always changed via the picker, never here.
  itemfields: title track genre year      # editable per track
  albumfields: album year genre           # editable per album
```

The track page always adds `lyrics` (with its own long-text widget) to the
editable track fields, and exposes every remaining field read-only under "show
all fields".

> **Note:** the server is unauthenticated and lets anyone who can reach it edit
> your library. Bind it to `127.0.0.1` (the default) unless you know what you're
> doing, and consider `readonly: yes` when exposing it more widely.

## How it works

- Serving, JSON serialization, and album-art delivery follow beets' bundled
  `web` plugin.
- Field handling (which values are safe as native types vs. parsed from a
  string) is adapted from the bundled `edit` plugin. Only a curated set of
  fields is writable, enforced server-side.
- The frontend is a single dependency-free `static/index.html` (vanilla JS).
