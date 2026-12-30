"""Watch history and favorites sync through a WebDAV folder.

The Android app uses the same format and rules (``sync/SyncState.kt``). Each
device writes only its own file, which holds its whole merged state, so devices
never overwrite each other and any of them can restore a lost server folder.
Nothing uploaded contains stream URLs or provider credentials.

Keys are ``live:<stream id>``, ``movie:<stream id>`` and ``series:<id>``
(an episode id in history, a series id in favorites). ``t`` is epoch ms and the
newest one wins.
"""

from datetime import datetime
import hashlib
import json
import re
from urllib.parse import urlsplit

import requests

from iptv_player.storage.history import HISTORY_TYPES, load_history
from iptv_player.storage.json_file import read_json_mapping, write_json_file


DEFAULT_URL = "https://app.koofr.net/dav/Koofr"
FOLDER = "StreamNator"
SECTIONS = ("history", "favorites")
KINDS = dict(zip(HISTORY_TYPES, ("live", "movie", "series")))
TYPES = {kind: stream_type for stream_type, kind in KINDS.items()}
# Shared record field to PC history field
FIELDS = {
    "title": "title", "ext": "container_extension", "position": "position_ms",
    "duration": "duration_ms", "cat_id": "source_category_id",
    "cat_name": "source_category_name", "series_id": "series_id",
    "series": "series_title", "series_cat": "series_category_id",
    "provider_cat": "provider_category_id",
    "season": "season", "finale": "finale", "episode": "episode",
}


class SyncError(Exception):
    """A message that is safe to show: no URL or credentials."""


def account_key(server, username):
    """Identify one provider account the same way on every device."""
    parts = urlsplit(server if "://" in server else f"http://{server}")
    host = (parts.hostname or "").lower()
    if parts.port not in (None, 80, 443):
        host = f"{host}:{parts.port}"
    return hashlib.sha256(f"{host}\0{username}".encode("utf-8")).hexdigest()[:16]


def load_state(filename, source=""):
    """The merged records, and the keys this device held after the last sync.

    ``source`` names the history file those keys were read from. A different
    one (the account was removed and added again) starts empty, which must not
    be mistaken for the user removing everything.
    """
    try:
        with open(filename, encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError, UnicodeError) as error:
        raise SyncError("Sync failed: the local sync state could not be read") from error
    if not isinstance(data, dict):
        raise SyncError("Sync failed: the local sync state is invalid")
    for name in SECTIONS:
        records = data.get(name, {})
        held = data.get(f"local_{name}", [])
        if (not isinstance(records, dict) or len(_records(records)) != len(records)
                or not isinstance(held, list) or not all(isinstance(key, str) for key in held)):
            raise SyncError("Sync failed: the local sync state is invalid")
    state = {name: _records(data.get(name)) for name in SECTIONS}
    same = data.get("source", "") == source
    for name in SECTIONS:
        state[f"local_{name}"] = list(data.get(f"local_{name}") or []) if same else []
    state["source"] = source
    return state


def _records(value):
    if not isinstance(value, dict):
        return {}
    return {key: record for key, record in value.items()
            if isinstance(record, dict) and isinstance(record.get("t"), int)}


def note_local(state, history, favorites, now, history_limit):
    """Fold what changed on this device since the last sync into the state."""
    records = state["history"]
    for key, record in history.items():
        old = records.get(key)
        if old is None or record["t"] > old["t"]:
            kept = {} if old is None or old.get("deleted") else old
            records[key] = {**kept, **record}
    for key in set(state["local_history"]) - set(history):
        old = records.get(key)
        if old is None or old.get("deleted"):
            continue
        kind = key.partition(":")[0]
        same = [item["t"] for name, item in history.items()
                if name.partition(":")[0] == kind]
        # A full list drops its oldest item by itself, which is not a removal.
        if len(same) >= history_limit and old["t"] <= min(same):
            continue
        records[key] = {"t": max(now, old["t"] + 1), "deleted": True}

    records = state["favorites"]
    previous = set(state["local_favorites"])
    for key in set(favorites) - previous:
        old = records.get(key, {})
        records[key] = {**old, **favorites[key], "on": True,
                        "t": max(now, old.get("t", 0) + 1)}
    for key in previous - set(favorites):
        old = records.get(key, {})
        records[key] = {**old, "on": False, "t": max(now, old.get("t", 0) + 1)}


def merge(state, remote):
    """Take every newer record from another device's file."""
    for name in SECTIONS:
        mine = state[name]
        for key, record in _records(remote.get(name)).items():
            old = mine.get(key)
            if old is None or old.get("deleted"):
                if old is None or record["t"] > old["t"]:
                    mine[key] = record
            elif record["t"] > old["t"]:
                mine[key] = record if record.get("deleted") else {**old, **record}
            elif not record.get("deleted"):
                mine[key] = {**record, **old}


def shared(state):
    return {"v": 1, **{name: state[name] for name in SECTIONS}}


# --- This app's files --------------------------------------------------------

def history_records(filename, images):
    """This device's history as shared records."""
    records = {}
    for entry in load_history(filename):
        stream_id = str(entry.get("stream_id", ""))
        if not stream_id:
            continue
        try:
            watched = datetime.fromisoformat(str(entry.get("last_viewed")))
        except ValueError:
            continue
        record = {name: entry[field] for name, field in FIELDS.items()
                  if entry.get(field) not in (None, "")}
        record["t"] = int(watched.timestamp() * 1000)
        if record.get("season") and record.get("episode"):
            # What the Android app shows for an episode
            record["subtitle"] = f"S{record['season']} E{record['episode']}"
        image_id = entry.get("series_id") or stream_id
        image = images.get((entry["type"], str(image_id)))
        if image:
            record["image"] = image
        records[f"{KINDS[entry['type']]}:{stream_id}"] = record
    return records


def save_history(filename, state, limit):
    """Write the merged history; return the keys this device now holds."""
    newest = sorted(
        ((key, record) for key, record in state["history"].items()
         if not record.get("deleted")),
        key=lambda pair: pair[1]["t"], reverse=True,
    )
    counts = {}
    entries = []
    keys = []
    for key, record in newest:
        kind, _, stream_id = key.partition(":")
        if kind not in TYPES or not record.get("title") or counts.get(kind, 0) >= limit:
            continue
        counts[kind] = counts.get(kind, 0) + 1
        entry = {field: record[name] for name, field in FIELDS.items() if name in record}
        season = re.match(r"S(\w+)\b", str(record.get("subtitle", "")))
        if season:
            entry.setdefault("season", season.group(1))
        entry.update(
            key=f"{TYPES[kind]}:{stream_id}", type=TYPES[kind], stream_id=stream_id,
            last_viewed=datetime.fromtimestamp(record["t"] / 1000).astimezone()
            .isoformat(timespec="seconds"),
        )
        entries.append(entry)
        keys.append(key)
    if entries != load_history(filename):
        write_json_file(filename, {"schema_version": 1, "items": entries})
    return keys


def favorite_records(filename, catalog, previous):
    """This device's favorites. ``catalog`` maps kind to {id: details}."""
    data = read_json_mapping(filename)
    typed = set(data.get("typed_ids") or [])
    records = {}
    for stream_id in data.get("stream_ids") or []:
        # LIVE and Movies share this list, so work out which one was meant.
        keys = [f"{kind}:{stream_id}" for kind in ("live", "movie")]
        keys = ([key for key in keys if key in typed or key in previous]
                or [key for key in keys if str(stream_id) in catalog.get(key.split(":")[0], {})])
        for key in keys:
            records[key] = catalog.get(key.split(":")[0], {}).get(str(stream_id), {})
    for series_id in data.get("series_ids") or []:
        records[f"series:{series_id}"] = catalog.get("series", {}).get(str(series_id), {})
    return records


def save_favorites(filename, state):
    """Write merged favorites; return (keys now held, whether the file changed)."""
    data = read_json_mapping(filename)
    before = json.dumps(data, sort_keys=True)
    on = {key for key, record in state["favorites"].items() if record.get("on")}
    off = set(state["favorites"]) - on
    for field, kinds in (("stream_ids", ("live", "movie")), ("series_ids", ("series",))):
        wanted = [_catalog_id(key) for key in sorted(on) if key.split(":")[0] in kinds]
        unwanted = {str(_catalog_id(key)) for key in off if key.split(":")[0] in kinds}
        unwanted -= {str(item) for item in wanted}
        ids = [item for item in data.get(field) or [] if str(item) not in unwanted]
        present = {str(item) for item in ids}
        for item in wanted:
            if str(item) not in present:
                ids.append(item)
                present.add(str(item))
        if ids or field in data:
            data[field] = ids
    typed = (set(data.get("typed_ids") or []) - off) | {
        key for key in on if not key.startswith("series:")}
    if typed or "typed_ids" in data:
        data["typed_ids"] = sorted(typed)
    changed = json.dumps(data, sort_keys=True) != before
    if changed:
        write_json_file(filename, data)
    return sorted(on), changed


def _catalog_id(key):
    value = key.partition(":")[2]
    return int(value) if value.isdigit() else value


# --- WebDAV ------------------------------------------------------------------

class Folder:
    """The sync files of one provider account in a WebDAV folder."""

    def __init__(self, url, user, password, account, device, timeout=15):
        if urlsplit(url).scheme != "https":
            raise SyncError("The sync address must start with https://")
        self.url = f"{url.rstrip('/')}/{FOLDER}/"
        self.account = account
        self.own = f"sync-{account}-{device}.json"
        self.timeout = timeout
        self.session = requests.Session()
        self.session.auth = (user.encode("utf-8"), password.encode("utf-8"))
        self.uploaded = None

    def _request(self, method, name="", accept=(), **kwargs):
        try:
            response = self.session.request(
                method, self.url + name, timeout=self.timeout, **kwargs)
        except requests.RequestException as error:
            raise SyncError("No connection to the sync server") from error
        if response.status_code in (401, 403):
            raise SyncError("Sign-in failed. Check the email and app password")
        if response.status_code >= 300 and response.status_code not in accept:
            raise SyncError(f"Sync server error {response.status_code}")
        return response

    def download(self):
        """Return every device's file for this account, creating the folder."""
        listing = self._request("PROPFIND", accept=(404,), headers={"Depth": "1"})
        if listing.status_code == 404:
            self._request("MKCOL", accept=(405,))
            return []
        files = []
        for name in sorted(set(re.findall(
                rf"sync-{self.account}-[0-9a-f]+\.json", listing.text))):
            response = self._request("GET", name, accept=(404,))
            if response.status_code == 404:
                continue
            try:
                data = response.json()
            except ValueError as error:
                raise SyncError("Sync failed: a server sync file is invalid") from error
            if (not isinstance(data, dict) or data.get("v") != 1
                    or any(not isinstance(data.get(section), dict)
                           or len(_records(data[section])) != len(data[section])
                           for section in SECTIONS)):
                raise SyncError("Sync failed: a server sync file is invalid or unsupported")
            files.append(data)
            if name == self.own:
                self.uploaded = data
        return files

    def upload(self, data):
        if data != self.uploaded:
            self._request("PUT", self.own,
                          data=json.dumps(data, separators=(",", ":")).encode("utf-8"))
            self.uploaded = data
