# Prompt: make the PC version match the Android version

Copy everything below the line into your AI coding assistant, with `C:\others\IPTV\IPTV_PC` open as the project.

---

You are working on the PC IPTV player in `C:\others\IPTV\IPTV_PC` (Python, PyQt5, VLC). Make its screens and downloads
work like the Android app in `C:\others\IPTV\StreamNator_Android`. Implement the changes; do not only describe them.

## 1. Read first

- Feature comparison: `C:\others\IPTV\StreamNator_Android\docs\FEATURES.md`. Verify each gap in the PC code first.
- Android layouts: `app\src\main\res\layout`. Android code: `app\src\main\java\com\streamnator\app`
  (`ui\main`, `ui\player`, `download`, `history`). Use the Android project as the reference for this task. Edit it only
  when a task applies to both apps.
- PC code to extend, not duplicate:

| Area | PC file |
|---|---|
| Main window, download folder, resume question | `IPTVPlayer.py` |
| Home rows, grid, tabs, search, sort | `iptv_player\ui\browse_catalog.py` |
| Artwork loading | `iptv_player\ui\poster_catalog.py` |
| Movie and series details | `iptv_player\ui\info_panels.py` |
| Download transfer | `iptv_player\downloads.py` |
| Download window and queue | `iptv_player\ui\downloads.py` |
| Index of downloaded files, local-first playback | `iptv_player\storage\downloads.py` |
| Saved download folder | `iptv_player\config\preferences.py` |
| History | `iptv_player\storage\history.py`, `iptv_player\ui\history.py` |
| Player, colors | `iptv_player\ui\player.py`, `iptv_player\ui\theme.py` |

## 2. Rules

- Keep PyQt5 and VLC. Do not break accounts, stream URLs, EPG, caching, favorites, history or saved settings.
- Keep PC-only tools (custom categories, export, TMDB, external players) in menus.
- Never show or log usernames, passwords or full stream URLs. They contain the account password.
- Run network, disk and image work in background threads.
- There are about 12,000 channels, 41,000 movies and 15,000 series. Paint only visible cards; never one widget per item.

## 3. Shared style

- Background `#141414`, cards and windows `#181818`, controls `#2A2A2A`, focused controls `#404040`, accent `#E50914`,
  text `#FFFFFF`, secondary text `#B3B3B3`. Use it on every page and dialog. Keep the Light and System options.
- Corners: 6 px cards, 20 px buttons and search. Keyboard focus: 2 px white outline.
- Live cards 208 x 117. Movie and series cards 136 x 204. Gap 10 px. Side margins 48 px, or 16 px in narrow windows.
- Category titles 17 px bold, card names 13 px, secondary text 11 to 12 px.
- Hovered or selected cards grow to 1.05 in 120 ms. Never crop posters. Show initials while an image is missing.
- Support Arabic text, high-DPI screens and window resizing.

## 4. Screens

### Home

```text
+----------------------------------------------------------------------------+
| STREAMNATOR   [ Search channels, movies, series                    ]  [ : ] |
| (All) Live TV  Movies  Series  Favorites       [All categories v]  [ Sort ] |
|                                                                            |
| Continue Watching   Movies >                                               |
| [poster] [poster] [poster] [poster]        red bar = progress              |
|                                                                            |
| Full category name, never cut off   Series >                               |
| [poster] [poster] [poster] [poster]        check mark = downloaded         |
|                                                                            |
| News   Live TV >                                                           |
| [ logo 16:9 ] [ logo 16:9 ] [ logo 16:9 ]                                  |
|  Channel name                                                              |
|  Current programme                                                         |
+----------------------------------------------------------------------------+
```

- Row order: Continue Watching, Recently Watched, Favorites, then provider categories.
- Clicking a category title opens it as a grid. Back returns to the rows.
- Rows scroll smoothly sideways with Shift+wheel, touchpad, arrow buttons and keyboard.
- Sort: default, A-Z, Z-A, newest, oldest, highest rated, lowest rated. Remember it. Do not re-sort watch rows.
- Menu: Accounts, Watch History, Downloads, Refresh, TV Guide, Settings, PC tools.
- Click a channel: play. Click a movie or series: open its window. Right-click: Play, Favorites, Download.
- Keep the three-column view available from the menu.

### Movie window

```text
+--------------------------------------------------------------+
| +-----------+  Movie title                              [ X ] |
| |           |  * 7.5  -  2025-03-01  -  01:40:19              |
| |   whole   |  Category: ...                                  |
| |   poster  |  Genre: ...                                     |
| |           |  Stopped at 23:10 of 1:40:19 (23%)              |
| +-----------+                                                 |
| [ > Play ]   [ + My List ]   [ Download ]                     |
| Description: ...                                             |
| Actors: ...                                                  |
| Director: ...                                                |
+--------------------------------------------------------------+
```

Write "Not provided by the server" when actors or the description are empty.

### Series window

```text
+--------------------------------------------------------------+
|                 whole poster, large                     [ X ] |
| Series title                                                 |
| * 8.1  -  2024  -  Drama                                     |
| Description...                                               |
| [ Season 1 (10) v ]   [ + My List ]   [ Download ]           |
| [thumb]  Episode title                                 [ v ] |
|          S1 E1 - 00:45:00                                    |
|          Stopped at 23:10 of 45:00 (51%)                     |
+--------------------------------------------------------------+
```

Download offers the selected season or all seasons, and shows the number of files before starting.

Continue Watching keeps one card per series, for the episode opened last. It opens this window on that
season and episode, with a **▶ Continue S1 E3** button above the list. A finished episode makes the button
play the next one; a finished finale hides the button and removes the series from Continue Watching.

### Player

- Controls hide after 4 seconds: back, title, seek bar, times, favorite, previous, -10 s, play/pause, +10 s, next, list.
- The channel or episode list slides in from the right, with the current item highlighted.
- Keep the PC audio, subtitle, speed and volume controls.
- If a video was partly watched, show where it stopped and ask **Continue** or **Start from beginning**. Do not ask when
  the next episode starts automatically. Respect a resume choice already saved in Settings.

### Watch History

Newest first: artwork, title, episode, date and time, and "Stopped at 23:10 of 45:00 (51%)" or "Watched".
Allow play, remove one, and clear all.

### Downloads

```text
+----------------------------------------------------------------------------+
| <-  Downloads                                    [ Sort ] [ Change folder ] |
|     D:\StreamNator                                                         |
| S1 E2 - Pilot                                                       [ 42% ] |
|     Series/Example                                                         |
|     368 MB of 878 MB (42%)                                                 |
|     4.2 MB/s - 02:01 left - 01:27 elapsed                                  |
| S1 E3 - Second                                                      [ ... ] |
|     Series/Example - Waiting                                               |
| Example Movie (2025)                                                 [ X ] |
|     Movies - 1.4 GB                                                        |
+----------------------------------------------------------------------------+
```

- Show the queue first, then every video found in the folder.
- Update once per second. Say "unknown" for total size and time left if the server sends no size.
- Queue items: cancel, and retry with the failure reason. Files: play, and delete after confirmation.
- Sort files by folder, name, newest, oldest or largest. Episode 2 must come before episode 10.

## 5. Download paths

The user chooses the root folder, which is remembered. On first use, suggest
`%USERPROFILE%\Downloads\StreamNator`. Keep a folder that is already saved. If it is unavailable, ask for another;
never switch silently.

```text
<chosen folder>\
    Movies\
        Example Movie (2025) [movie-123-4ce6a24d].mkv
    Series\
        Example\
            S1 E1 - First.mp4
            S1 E2 - Pilot.mp4
            S1 E3 - Second.mp4.part      <- unfinished
```

- Movies always go in `Movies`. All seasons of a series go in one `Series\<series name>` folder.
- Episode title for the file name: `S<season> E<episode> - <episode title>`.
- Clean the series name with `clean()` below before using it as a folder.
- File names carry no ID. If another item already has the name, add ` (2)`, ` (3)`, ... before the extension.
- On Windows, prefix reserved names such as `CON` with `_`, and handle paths over 260 characters.

Use this naming code in both apps:

```python
import re
from urllib.parse import urlsplit


def java_hash(text):
    value = 0
    data = text.encode("utf-16-be")
    for i in range(0, len(data), 2):
        value = (value * 31 + int.from_bytes(data[i:i + 2], "big")) & 0xFFFFFFFF
    return format(value, "x")


def clean(name):
    name = "".join(" " if c in '\\/:*?"<>|[]' or ord(c) < 32 or 127 <= ord(c) < 160 else c for c in name)
    return re.sub(r"\s+", " ", name)[:80].strip(" .") or "Untitled"


def download_tag(kind, stream_id, server_url):
    server = urlsplit(server_url).netloc.rsplit("@", 1)[-1].lower()
    return f"{kind}-{stream_id}-{java_hash(server)}"


def download_name(title, extension):
    return f"{clean(title)}.{extension}"
```

Add these as tests:

| Input | Expected |
|---|---|
| name: `Example: Movie (2025)`, `mkv` | `Example Movie (2025).mkv` |
| tag: `movie`, `123`, `http://example.com:8080` | `movie-123-4ce6a24d` |

- The tag identifies an item in the list file `streamnator-<8 hex digits>.json` at the top of the download folder (`{"items": {"<tag>": "Movies/Film.mkv"}}`); it is not part of the file name. Each device writes its own list and reads all of them.
- `kind` is `movie` or `series`. `stream_id` is the movie ID or the **episode** ID, not the series ID.
- Take the server from the account's stream URL, including its port.

## 6. How to download

Source URLs, using the account's saved URL formats and User-Agent:

```text
Movie:    {server}/movie/{username}/{password}/{stream_id}.{container_extension}
Episode:  {server}/series/{username}/{password}/{episode_id}.{container_extension}
```

1. Download one file at a time, because providers limit connections. Skip files already downloaded or queued.
2. Write to `<final name>.part`.
3. If a `.part` file exists, send `Range: bytes=<its size>-` and `Accept-Encoding: identity`.
   - `206`: check that `Content-Range` starts at that size, then append.
   - `200`: the server ignored the range, so overwrite the file from the start.
   - `416`: if the total in `Content-Range` equals the file size, it is complete. Otherwise delete it and start again.
4. Reject text, HTML, JSON and `.m3u8` responses. Live TV cannot be downloaded.
5. When the size matches, rename `.part` to the final name. Never overwrite a finished file.
6. On a connection error, keep `.part` and retry up to 4 times, waiting 5, 10 and 15 seconds. Reset the count if data
   arrived. Do not retry when the server refuses the request or the disk is full; show the reason.
7. On cancel, delete `.part`. On app exit, stop safely and keep it.
8. Save the queue and restore it at startup. Store the account and media IDs, not the URL, and rebuild the URL when needed.
9. Measure speed from bytes received each second and smooth it. Do not count resumed bytes as speed.

## 7. Finding downloaded files

- Scan the chosen folder in the background at startup, after a folder change and after each download, 4 levels deep.
- Look up each item's tag in the list files (see section 5). Ignore `.part` files.
- A file without a record matches by name: movies by title; episodes by series folder, season and episode title.
- Rename files that still have `[<tag>]` in their name, and record them.
- Also keep using the existing per-account download index, so older PC downloads still work.
- When playing, use the local file first. If it is missing or damaged, play the stream from the same position.
- The stream and its local file share one watch position.

## 8. Order of work

1. Compare the versions and list the real gaps.
2. Download paths, transfer, resume, queue and folder scan, with tests.
3. Downloads window.
4. Shared style, top bar, rows and cards.
5. Movie and series windows.
6. Continue Watching, progress bars, resume question and Watch History.
7. Player controls and slide-out list.

After each step, run the existing tests and start the app to check it. Do not weaken tests. If a test expects old behavior
that this prompt changes, such as deleting partial files, update it and say so.

## 9. Finished when

- The screens match the layouts above with mouse, keyboard and different window sizes.
- The full catalog scrolls smoothly while a download runs.
- An Android download copied into the same subfolder on PC shows a check mark and plays offline.
- An interrupted download continues after restarting the app.
- Existing accounts, favorites, history and downloads still work.
- `README.md` describes the new behavior.

At the end, list what changed, which tests ran, what you checked on screen, and what still differs from Android.

