"""Per-account index of completed media downloads."""

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from iptv_player.download_links import clean, java_hash
from iptv_player.downloads import filesystem_path
from iptv_player.storage.json_file import write_json_file

_MEDIA_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".ts", ".webm", ".mpeg", ".mpg"}
_DOWNLOAD_TAG = re.compile(r"\[((?:movie|series)-\d+-[0-9a-f]+)\]")


def scan_download_folder(root):
    """Scan at most four folder levels, omitting partial and ambiguous files."""
    tagged, untagged_movies = {}, {}

    def add_unique(mapping, key, filename):
        mapping[key] = filename if key not in mapping else None

    def fail(error):
        raise error

    walk_root = filesystem_path(root, force=True)
    for directory, children, files in os.walk(walk_root, onerror=fail, followlinks=False):
        relative = os.path.relpath(directory, walk_root)
        depth = 0 if relative == "." else len(relative.split(os.sep))
        children[:] = sorted(
            name for name in children if not os.path.islink(os.path.join(directory, name))
        ) if depth < 4 else []
        for name in sorted(files):
            walked_file = os.path.join(directory, name)
            if os.path.islink(walked_file) or os.path.splitext(name)[1].lower() not in _MEDIA_EXTENSIONS:
                continue
            filename = filesystem_path(os.path.join(root, relative, name))
            match = _DOWNLOAD_TAG.search(name)
            if match:
                add_unique(tagged, match.group(1), filename)
            elif relative.split(os.sep)[0].casefold() == "movies":
                add_unique(untagged_movies, clean(os.path.splitext(name)[0]).casefold(), filename)
    return {"tagged": tagged, "movies": untagged_movies}


def account_download_index_file(base_filename, account_id):
    base = Path(base_filename)
    return str(base.with_name(f"{base.stem}.{account_id}{base.suffix}"))


def load_download_index(filename):
    try:
        with open(filename, encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise ValueError("Invalid download index format")
    items = data["items"]
    if not all(isinstance(key, str) and isinstance(value, str) for key, value in items.items()):
        raise ValueError("Invalid download index entries")
    return items


def remember_download(filename, content_type, stream_id, destination):
    if content_type not in ("Movies", "Series") or not stream_id:
        raise ValueError("A movie or episode identity is required")
    entries = load_download_index(filename)
    entries[f"{content_type}:{stream_id}"] = os.path.abspath(destination)
    write_json_file(filename, {"items": entries})


def local_or_stream(index, entry, stream_url, scanned=None):
    if not isinstance(entry, dict) or entry.get("type") not in ("Movies", "Series"):
        return stream_url
    stream_id = entry.get("stream_id")
    filename = index.get(f'{entry["type"]}:{stream_id}') if stream_id else None
    if filename and not os.path.isfile(filename):
        filename = None
    if not filename and scanned:
        host = urlsplit(stream_url).netloc.rsplit("@", 1)[-1].lower()
        if host and stream_id:
            kind = "movie" if entry["type"] == "Movies" else "series"
            filename = scanned["tagged"].get(f"{kind}-{stream_id}-{java_hash(host)}")
        if not filename and entry["type"] == "Movies" and entry.get("title"):
            filename = scanned["movies"].get(clean(entry["title"]).casefold())
    return filename if filename and os.path.isfile(filename) else stream_url


def prefer_local_playlist(index, playlist, scanned=None):
    """Keep the original stream URL for a local file that may later disappear."""
    for item in playlist:
        stream_url = item.get("url", "")
        selected_url = local_or_stream(index, item.get("history"), stream_url, scanned)
        if selected_url != stream_url:
            item["stream_url"] = stream_url
            item["url"] = selected_url
