"""Per-account index of completed media downloads."""

import json
import os
from pathlib import Path

from iptv_player.storage.json_file import write_json_file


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


def local_or_stream(index, entry, stream_url):
    if not isinstance(entry, dict) or entry.get("type") not in ("Movies", "Series"):
        return stream_url
    stream_id = entry.get("stream_id")
    filename = index.get(f'{entry["type"]}:{stream_id}') if stream_id else None
    return filename if filename and os.path.isfile(filename) else stream_url


def prefer_local_playlist(index, playlist):
    """Keep the original stream URL for a local file that may later disappear."""
    for item in playlist:
        stream_url = item.get("url", "")
        selected_url = local_or_stream(index, item.get("history"), stream_url)
        if selected_url != stream_url:
            item["stream_url"] = stream_url
            item["url"] = selected_url
