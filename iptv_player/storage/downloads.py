"""Per-account index of completed media downloads."""

import json
import os
import re
import stat
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from iptv_player.download_links import clean, java_hash
from iptv_player.downloads import filesystem_path
from iptv_player.storage.json_file import read_json_mapping, write_json_file

_MEDIA_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".ts", ".webm", ".mpeg", ".mpg"}
_DOWNLOAD_TAG = re.compile(r"\[((?:movie|series)-\d+-[0-9a-f]+)\]")
_EPISODE_PREFIX = re.compile(r"S(\S+) E\S+ - ")
# Each device writes its own list in the download folder and reads all of them.
_LIST_NAME = re.compile(r"streamnator-[0-9a-f]+\.json")
# The scan and download threads both update the file-name list.
_NAMES_LOCK = threading.Lock()


def device_list_name(data_directory):
    """Return this installation's list file name, creating its ID on first use."""
    filename = os.path.join(data_directory, "download_device.json")
    device = str(read_json_mapping(filename).get("id", ""))
    if not re.fullmatch(r"[0-9a-f]{8}", device):
        device = uuid.uuid4().hex[:8]
        try:
            write_json_file(filename, {"id": device})
        except OSError:
            pass  # A new list is started next time; the old one is still read.
    return f"streamnator-{device}.json"


def _relative_key(relative):
    return relative.replace(os.sep, "/").casefold()


def _read_names(names_file):
    """Merge every device's list as path to (path, tag); this device's entries win."""
    directory, own_name = os.path.split(names_file)
    try:
        others = sorted(
            name for name in os.listdir(directory)
            if name != own_name and _LIST_NAME.fullmatch(name)
        )
    except FileNotFoundError:
        others = []
    merged = {}
    for name in others + [own_name]:
        try:
            items = load_download_index(os.path.join(directory, name))
        except (OSError, ValueError):
            if name == own_name:
                raise
            continue  # Another device's list may be half copied.
        merged.update({_relative_key(value): (value, key) for key, value in items.items()})
    return merged


def _numbered_names(filename):
    stem, extension = os.path.splitext(filename)
    yield filename
    number = 2
    while True:
        yield f"{stem} ({number}){extension}"
        number += 1


def _in_use(path):
    return os.path.exists(filesystem_path(path)) or os.path.exists(filesystem_path(path + ".part"))


def claim_download_name(names_file, root, folder, filename, tag):
    """Reserve a file name for one item, numbering it if another item owns it."""
    with _NAMES_LOCK:
        merged = _read_names(names_file)
        relative_folder = os.path.relpath(folder, root)
        for relative, key in merged.values():
            if (key == tag and _relative_key(os.path.dirname(relative))
                    == _relative_key(relative_folder)
                    and _in_use(os.path.join(root, relative))):
                return os.path.basename(relative)
        owned = {path for path, (_relative, key) in merged.items() if key != tag}
        for candidate in _numbered_names(filename):
            relative = os.path.join(relative_folder, candidate).replace(os.sep, "/")
            if _relative_key(relative) not in owned or not _in_use(os.path.join(root, relative)):
                break
        names = {key: value for key, value in load_download_index(names_file).items()
                 if _relative_key(value) != _relative_key(relative)}
        names[tag] = relative
        write_json_file(names_file, {"items": names})
        return candidate


def _remove_tag_from_name(path, tag):
    """Rename a file saved by an older version, never replacing another file."""
    directory, name = os.path.split(path)
    partial = ".part" if name.endswith(".part") else ""
    plain = name[:len(name) - len(partial)].replace(f" [{tag}]", "")
    for candidate in _numbered_names(plain):
        target = os.path.join(directory, candidate)
        if not _in_use(target):
            break
    try:
        os.rename(filesystem_path(path), filesystem_path(target + partial))
    except OSError:
        return None  # In use or read-only: it keeps its old name and still works.
    return target


def _import_private_list(root, names_file, old_file):
    """Copy entries from the list an earlier version kept outside the download folder."""
    try:
        old = load_download_index(old_file)
    except (OSError, ValueError):
        return
    with _NAMES_LOCK:
        names = load_download_index(names_file)
        moved = {
            tag: relative for tag, relative in old.items()
            if tag not in names and os.path.isfile(filesystem_path(os.path.join(root, relative)))
        }
        if moved:
            write_json_file(names_file, {"items": {**names, **moved}})


def scan_download_folder(root, names_file=None, old_file=None):
    """Scan at most four folder levels, omitting partial and ambiguous files."""
    tagged, untagged_movies, episodes, renamed, library = {}, {}, [], {}, []
    if names_file and old_file:
        _import_private_list(root, names_file, old_file)
    with _NAMES_LOCK:
        merged = _read_names(names_file) if names_file else {}
    owners = {path: tag for path, (_relative, tag) in merged.items()}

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
            partial = name.endswith(".part")
            media_name = name[:-5] if partial else name
            if os.path.islink(walked_file) or os.path.splitext(media_name)[1].lower() not in _MEDIA_EXTENSIONS:
                continue
            match = _DOWNLOAD_TAG.search(name)
            tag = match.group(1) if match else None
            if tag and names_file:
                target = _remove_tag_from_name(walked_file, tag)
                if target:
                    media_name = os.path.basename(target)
                    renamed[tag] = os.path.normpath(
                        os.path.join(relative, media_name)).replace(os.sep, "/")
            if partial:
                continue
            filename = filesystem_path(os.path.normpath(os.path.join(root, relative, media_name)))
            try:
                details = os.stat(filename, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(details.st_mode):
                continue
            library.append({
                "path": filename,
                "relative": os.path.normpath(os.path.join(relative, media_name)),
                "size": details.st_size,
                "modified": details.st_mtime,
            })
            tag = tag or owners.get(_relative_key(
                os.path.normpath(os.path.join(relative, media_name))))
            parts = relative.split(os.sep)
            stem = os.path.splitext(media_name)[0]
            if tag:
                add_unique(tagged, tag, filename)
            elif parts[0].casefold() == "movies":
                add_unique(untagged_movies, clean(stem).casefold(), filename)
            elif parts[0].casefold() == "series" and len(parts) == 2:
                episodes.append((parts[1].casefold(), stem, filename))
    if renamed:
        with _NAMES_LOCK:
            write_json_file(names_file, {"items": {**load_download_index(names_file), **renamed}})
    return {"tagged": tagged, "movies": untagged_movies, "episodes": episodes,
            "library": library}


def delete_download_file(root, filename):
    """Delete one regular video inside the selected download folder."""
    root_path = os.path.normcase(os.path.realpath(root))
    file_path = os.path.normcase(os.path.realpath(filename))
    try:
        inside_root = os.path.commonpath((root_path, file_path)) == root_path
    except ValueError:
        inside_root = False
    if (not root or not inside_root or os.path.islink(filename)
            or os.path.splitext(filename)[1].lower() not in _MEDIA_EXTENSIONS):
        raise ValueError("The selected file is not a video in the download folder.")
    if not stat.S_ISREG(os.lstat(filesystem_path(filename)).st_mode):
        raise ValueError("The selected download is not a regular file.")
    os.remove(filesystem_path(filename))


def _find_episode(episodes, entry):
    """Match an episode file that has no record by series folder, season and title."""
    series = clean(str(entry.get("series_title") or "")).casefold()
    season = str(entry.get("season") or "").removeprefix("Season ").strip()
    matches = []
    for folder, stem, filename in episodes:
        prefix = _EPISODE_PREFIX.match(stem)
        if (folder == series and prefix and prefix.group(1) == season
                and clean(prefix.group(0) + str(entry.get("title"))).casefold() == stem.casefold()):
            matches.append(filename)
    return matches[0] if len(matches) == 1 else None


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
        if not filename and entry["type"] == "Series" and entry.get("title"):
            filename = _find_episode(scanned.get("episodes", []), entry)
    return filename if filename and os.path.isfile(filename) else stream_url


def prefer_local_playlist(index, playlist, scanned=None):
    """Keep the original stream URL for a local file that may later disappear."""
    for item in playlist:
        stream_url = item.get("url", "")
        selected_url = local_or_stream(index, item.get("history"), stream_url, scanned)
        if selected_url != stream_url:
            item["stream_url"] = stream_url
            item["url"] = selected_url
