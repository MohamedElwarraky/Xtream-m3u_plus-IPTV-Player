"""Two-device tests of history and favorites sync."""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock

from iptv_player import sync
from iptv_player.storage.favorites import set_favorite
from iptv_player.storage.history import load_history, record_history, remove_history_entry
from iptv_player.storage.json_file import read_json_mapping, write_json_file


def watched(stream_id, position, when, stream_type="Movies"):
    return {
        "key": f"{stream_type}:{stream_id}", "type": stream_type, "stream_id": str(stream_id),
        "title": f"Title {stream_id}", "position_ms": position, "duration_ms": 100_000,
        "last_viewed": f"2024-01-01T{when}+00:00",
    }


class Device:
    def __init__(self, folder, name):
        self.history = Path(folder, f"{name}.history.json")
        self.favorites = Path(folder, f"{name}.favorites.json")
        self.state = sync.load_state(Path(folder, "missing.json"))
        self.clock = 0

    def sync(self, *others, limit=10, catalog=None):
        self.clock += 1
        sync.note_local(
            self.state, sync.history_records(self.history, {}),
            sync.favorite_records(self.favorites, catalog or {},
                                  set(self.state["local_favorites"])),
            2_000_000_000_000 + self.clock, limit,
        )
        for other in others:
            sync.merge(self.state, sync.shared(other.state))
        self.state["local_history"] = sync.save_history(self.history, self.state, limit)
        self.state["local_favorites"], _ = sync.save_favorites(self.favorites, self.state)

    def positions(self):
        return {e["key"]: e["position_ms"] for e in load_history(self.history)}


class SyncTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pc = Device(folder.name, "pc")
        self.phone = Device(folder.name, "phone")

    def test_newest_position_wins_and_removal_reaches_the_other_device(self):
        record_history(self.pc.history, watched(1, 10_000, "10:00:00"), 10)
        self.pc.sync()
        self.phone.sync(self.pc)
        self.assertEqual({"Movies:1": 10_000}, self.phone.positions())

        record_history(self.phone.history, watched(1, 50_000, "11:00:00"), 10)
        self.phone.sync()
        self.pc.sync(self.phone)
        self.assertEqual({"Movies:1": 50_000}, self.pc.positions())

        remove_history_entry(self.pc.history, "Movies:1")
        self.pc.sync(self.phone)
        self.phone.sync(self.pc)
        self.assertEqual({}, self.phone.positions())
        self.assertEqual({}, self.pc.positions())

    def test_item_dropped_by_the_history_limit_is_not_removed_elsewhere(self):
        record_history(self.pc.history, watched(1, 10_000, "10:00:00"), 1)
        self.pc.sync(limit=1)
        self.phone.sync(self.pc)
        record_history(self.pc.history, watched(2, 10_000, "11:00:00"), 1)
        self.pc.sync(limit=1)
        self.phone.sync(self.pc)
        self.assertEqual({"Movies:1", "Movies:2"}, set(self.phone.positions()))

    def test_favorites_are_added_and_removed_on_both_devices(self):
        set_favorite(self.pc.favorites, "Movies", 7, True)
        set_favorite(self.pc.favorites, "Series", 8, True)
        self.pc.sync()
        self.phone.sync(self.pc)
        data = read_json_mapping(self.phone.favorites)
        self.assertEqual(([7], [8]), (data["stream_ids"], data["series_ids"]))
        self.assertEqual(["movie:7"], data["typed_ids"])

        set_favorite(self.phone.favorites, "Movies", 7, False)
        self.phone.sync(self.pc)
        self.pc.sync(self.phone)
        self.assertEqual([], read_json_mapping(self.pc.favorites)["stream_ids"])
        self.assertEqual([8], read_json_mapping(self.pc.favorites)["series_ids"])

    def test_account_key_ignores_scheme_case_and_default_port(self):
        self.assertEqual(sync.account_key("http://Host.TV:80", "me"),
                         sync.account_key("https://host.tv/", "me"))
        self.assertNotEqual(sync.account_key("host.tv:8080", "me"),
                            sync.account_key("host.tv", "me"))
        self.assertEqual(sync.account_key("host.tv:8080", "me"),
                         sync.account_key("HTTP://HOST.TV:8080/", "me"))

    def test_pc_episode_has_the_label_android_shows(self):
        entry = dict(watched(3, 10_000, "10:00:00", "Series"), season="2", episode="5")
        record_history(self.pc.history, entry, 10)
        self.pc.sync()
        self.assertEqual("S2 E5", self.pc.state["history"]["series:3"]["subtitle"])

    def test_provider_category_round_trips_without_overwriting_source_category(self):
        entry = dict(
            watched(3, 10_000, "10:00:00"),
            source_category_id="custom:abc", provider_category_id="77",
        )
        record_history(self.pc.history, entry, 10)
        self.pc.sync()
        self.assertEqual("77", self.pc.state["history"]["movie:3"]["provider_cat"])
        self.phone.sync(self.pc)
        saved = load_history(self.phone.history)[0]
        self.assertEqual(saved["provider_category_id"], "77")
        self.assertEqual(saved["source_category_id"], "custom:abc")

    def test_readding_an_account_does_not_remove_anything(self):
        record_history(self.pc.history, watched(1, 10_000, "10:00:00"), 10)
        self.pc.sync()
        saved = self.pc.history.with_name("state.json")
        write_json_file(saved, self.pc.state)
        self.assertEqual([], sync.load_state(saved, "new history file")["local_history"])
        self.assertEqual(["movie:1"], sync.load_state(saved)["local_history"])

    def test_sync_address_must_be_https(self):
        with self.assertRaises(sync.SyncError):
            sync.Folder("http://example.com/dav", "me", "secret", "ab", "cd")

    def test_invalid_remote_file_stops_sync_instead_of_overwriting_it(self):
        folder = sync.Folder("https://example.com/dav", "me", "secret", "ab", "cd")
        listing = Mock(status_code=207, text="sync-ab-cd.json")
        invalid = Mock(status_code=200)
        invalid.json.return_value = {"v": 2, "history": {}, "favorites": {}}
        folder.session.request = Mock(side_effect=[listing, invalid])
        with self.assertRaisesRegex(sync.SyncError, "invalid or unsupported"):
            folder.download()
        self.assertEqual(["PROPFIND", "GET"],
                         [call.args[0] for call in folder.session.request.call_args_list])

    def test_two_devices_exchange_and_recover_state_through_webdav(self):
        files = {}
        folder_exists = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status, body=b""):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_PROPFIND(self):
                if not folder_exists.is_set():
                    self.reply(404)
                else:
                    self.reply(207, "\n".join(files).encode())

            def do_MKCOL(self):
                folder_exists.set()
                self.reply(201)

            def do_GET(self):
                value = files.get(self.path.rsplit("/", 1)[-1])
                self.reply(200, value) if value is not None else self.reply(404)

            def do_PUT(self):
                files[self.path.rsplit("/", 1)[-1]] = self.rfile.read(
                    int(self.headers["Content-Length"])
                )
                self.reply(201)

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        a = sync.Folder("https://example.test", "test", "test", "ab", "cd")
        b = sync.Folder("https://example.test", "test", "test", "ab", "ef")
        a.url = b.url = f"http://127.0.0.1:{server.server_port}/StreamNator/"
        self.assertEqual([], a.download())
        initial = {"v": 1, "history": {"movie:1": {"t": 5}}, "favorites": {}}
        a.upload(initial)
        self.assertEqual([initial], b.download())
        b.upload(initial)
        self.assertEqual([initial, initial], a.download())
        files.clear()
        folder_exists.clear()
        recovered = sync.Folder("https://example.test", "test", "test", "ab", "ef")
        recovered.url = b.url
        self.assertEqual([], recovered.download())
        recovered.upload(initial)
        self.assertEqual(initial, json.loads(next(iter(files.values()))))

    def test_invalid_local_state_is_not_treated_as_empty(self):
        filename = self.pc.history.with_name("bad-state.json")
        for data in ("{", '{"history":{"movie:1":{}}}', '{"local_history":"movie:1"}'):
            filename.write_text(data, encoding="utf-8")
            with self.assertRaisesRegex(sync.SyncError, "local sync state"):
                sync.load_state(filename)


if __name__ == "__main__":
    unittest.main()
