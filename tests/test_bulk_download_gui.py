"""Verify a whole series reaches the queue and local-playback index."""

import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from iptv_player.storage.downloads import account_download_index_file, load_download_index
from iptv_player.config.preferences import load_download_directory, save_download_directory


class _MediaHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"synthetic video"
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class _Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, *args):
        for callback in self.callbacks:
            callback(*args)


class BulkDownloadGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_complete_series_downloads_and_indexes_each_episode(self):
        from IPTVPlayer import IPTVPlayerApp

        server = HTTPServer(("127.0.0.1", 0), _MediaHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        base_url = f"http://127.0.0.1:{server.server_port}"

        class FakeFetcher:
            def __init__(self, *_args, **_kwargs):
                self.signals = type("Signals", (), {})()
                self.signals.finished = _Signal()
                self.signals.error = _Signal()

            def run(self):
                self.signals.finished.emit({"episodes": {"1": [
                    {"id": 11, "title": "Pilot", "episode_num": 1,
                     "url": f"{base_url}/11.mp4"},
                    {"id": 12, "title": "Next", "episode_num": 2,
                     "url": f"{base_url}/12.mp4"},
                ]}}, False)

        class FakePool:
            def start(self, worker):
                worker.run()

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch("IPTVPlayer.SeriesInfoFetcher", FakeFetcher), \
             patch("IPTVPlayer.QFileDialog.getExistingDirectory", return_value=directory) as chooser, \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"):
            config = os.path.join(directory, "userdata.ini")
            save_download_directory(config, directory)
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            window.active_account_id = "test-account"
            with patch.object(window, "threadpool", FakePool()):
                window._export_download_requests(
                    [{"scope": "series", "title": "Show",
                      "data": {"series_id": 7}}], "Show", "download",
                )
            deadline = time.monotonic() + 10
            while window.downloads_dialog.has_active_downloads() and time.monotonic() < deadline:
                QTest.qWait(20)
            self.assertEqual(
                [job["state"] for job in window.downloads_dialog.jobs],
                ["Completed", "Completed"],
            )
            index_path = account_download_index_file(
                window.download_index_base_file, "test-account"
            )
            index = load_download_index(index_path)
            self.assertEqual(set(index), {"Series:11", "Series:12"})
            chooser.assert_not_called()
            for filename in index.values():
                self.assertEqual(os.path.dirname(filename),
                                 os.path.join(directory, "Series", "Show"))
                self.assertNotIn("[series-", os.path.basename(filename))
                with open(filename, "rb") as media:
                    self.assertEqual(media.read(), b"synthetic video")
            window.close()

    def test_first_selection_is_saved_and_save_errors_are_reported(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch("IPTVPlayer.QFileDialog.getExistingDirectory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"):
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            self.assertTrue(window._choose_download_directory())
            self.assertEqual(load_download_directory(window.user_data_file), directory)
            with patch("IPTVPlayer.save_download_directory", side_effect=OSError("disk full")), \
                 patch("IPTVPlayer.QMessageBox.warning") as warning:
                self.assertFalse(window._choose_download_directory())
                warning.assert_called_once()
                self.assertEqual(window.download_directory, directory)
            window.close()


if __name__ == "__main__":
    unittest.main()
