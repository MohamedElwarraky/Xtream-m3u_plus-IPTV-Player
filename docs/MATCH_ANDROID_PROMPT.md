# Prompt: make the PC version match the Android version

Copy everything below the line into your AI coding assistant, with `C:\others\IPTV\IPTV_PC` open as the project.

---

You are working on the PC IPTV player in `C:\others\IPTV\IPTV_PC` (Python, PyQt5, VLC). Make its interface look and
behave like the Android version in `C:\others\IPTV\StreamNator_Android`, so both feel like the same app.

## Read first

1. Android feature list and PC gaps: `C:\others\IPTV\StreamNator_Android\docs\FEATURES.md`
2. Android layouts: `app\src\main\res\layout` (`activity_main`, `item_row`, `item_card`, `dialog_movie`,
   `view_series_header`, `item_entry`, `activity_player`, `activity_downloads`, `activity_history`)
3. Android behavior: `app\src\main\java\com\streamnator\app`, folders `ui\main`, `ui\player`, `download`, `history`
4. PC code: `IPTVPlayer.py`, and in `iptv_player`: `ui\browse_catalog.py`, `ui\poster_catalog.py`, `ui\info_panels.py`,
   `ui\downloads.py`, `ui\history.py`, `ui\player.py`, `ui\theme.py`, `downloads.py`, `storage\`

The Android project is a read-only reference. Check every gap in the feature list against the PC code before changing
anything, because the list may be out of date. Extend existing PC code instead of writing a second version of it.

## Rules

- Keep PyQt5. Do not rewrite the app in another framework.
- Do not break accounts, provider requests, stream URL formats, EPG, caching, VLC playback or saved user data.
- Keep PC-only features (custom categories, export, TMDB, external players). Put them in the menu or right-click menus.
- Never write usernames, passwords or full stream URLs to logs, error messages or test files.
- Never block the interface: network, disk and image work must run in the background.
- The catalog has about 12,000 channels, 41,000 movies and 15,000 series. Draw only what is visible, and do not create
  one widget per item.

## Visual design

- Colors: background `#141414`, cards and windows `#181818`, controls `#2A2A2A`, focused controls `#404040`,
  accent `#E50914`, text `#FFFFFF`, secondary text `#B3B3B3`.
- Use this dark design by default on every page and dialog, not only Browse. Keep the Light and System options.
- Corners: 6 px for cards and lists, 20 px for buttons and search. Focus: a 2 px white outline.
- Sizes: live cards 208 x 117 (16:9), movie and series cards 136 x 204 (2:3), 10 px between cards, 48 px side margins,
  reduced to 16 px in narrow windows.
- Text: category titles 17 px bold, card names 13 px, secondary text 11 to 12 px, window titles 21 to 24 px bold.
- Hovered or selected cards grow to 1.05 in about 120 ms. Do not animate layout or use blur.
- Never crop posters. Show initials until the image loads or if it fails.
- Support high-DPI screens, window resizing and Arabic text.

## Screens

**Top bar**, always visible: app name in red, search, menu. Below it: All, Live TV, Movies, Series and Favorites tabs, then
the category filter and Sort button. Menu: Accounts, Watch History, Downloads, Refresh, TV Guide, Settings, PC tools.

**Home:** Continue Watching, Recently Watched, Favorites, then one row per category. Show full category titles, wrapping
long ones, with the type beside them. Rows scroll smoothly with the mouse, touchpad, arrows and keyboard. Clicking a title
opens its grid.

**Cards:** name; current programme for live channels, loaded only for visible cards; a red progress bar if partly watched;
a check mark if downloaded. Right-click offers Play, Favorites, and Download, Manage or Delete download.

**Sort:** default, A-Z, Z-A, newest, oldest, highest rated and lowest rated. Remember the choice. Do not re-sort Continue
Watching or Recently Watched.

**Click actions:** a channel plays immediately. A movie or series opens its details window over Browse, not the
three-column view. Keep the three-column view available from the menu.

**Movie window:** large poster on the left. Title, rating, date, duration, category, genre and stopped position on the right.
Then Play, My List and Download buttons, followed by description, actors and director. Say when the provider does not
supply actors or a description.

**Series window:** large complete image, title, rating, year, genre and description. Then a season dropdown, My List and
Download (this season or all seasons). Each episode shows a thumbnail, title, season and episode number, duration,
"Stopped at" or "Watched", and its download state.

**Player:** full-screen video with controls that hide after 4 seconds: back, title, seek bar, times, favorite, previous,
back 10 seconds, play or pause, forward 10 seconds, next, and list. The list slides in from the right with the current item
highlighted. Keep the PC audio, subtitle, speed and volume controls.

**Resume:** if a movie or episode was partly watched, show where it stopped and offer Continue or Start from beginning.
Do not ask when the next episode starts automatically. Keep any resume choice the user already saved.

**Watch History:** newest first, with artwork, title, episode, date and time, and text such as
"Stopped at 23:10 of 45:00 (51%)". Allow play, remove one and clear all.

**Downloads:** show the folder, Change folder and Sort. List the queue first, then the downloaded files.
- Active item: downloaded and total size, percentage, speed, time left and elapsed time. Update every second. Show
  "unknown" if the server does not send the size.
- Queue: cancel, and retry for failed items. Restore the queue after a restart.
- Keep `.part` files after a connection failure or app exit, and resume them with HTTP Range requests. If the server
  ignores the range, restart that file safely. Delete the partial file when the user cancels.
- Save to `Movies` and `Series\<series name>`, using the file name format in `FEATURES.md`.
- Scan the chosen folder in the background and mark files that are already there, including files from Android.
- Keep files in the existing PC download index working.
- Downloaded files: play, delete with confirmation, and sort by folder, name, date or size.

**Local first:** play the downloaded file if it exists. If it is missing or damaged, play the stream instead.

## Order of work

1. Compare both versions and list the real gaps.
2. Shared colors and styles, then top bar, rows and cards.
3. Movie and series windows.
4. Home history rows, progress bars, resume and Watch History.
5. Downloads: resume, retry, saved queue, folder scan and file list.
6. Player controls and slide-out list.

After each step, run the existing tests, add tests for new logic, and start the app to check the result. Do not remove or
weaken a test to make it pass.

## Finished when

- Both versions have the same screens, wording, colors and click behavior, apart from PC-only tools.
- Browsing the full catalog stays smooth while images load and a download runs.
- Mouse, keyboard and window resizing all work.
- A file downloaded on Android is recognised on PC when copied into the PC download folder.
- Existing accounts, favorites, history and downloads still work after the update.
- `README.md` describes the new behavior.

At the end, list what changed, which tests ran, what you checked on screen, and anything still different from Android.

