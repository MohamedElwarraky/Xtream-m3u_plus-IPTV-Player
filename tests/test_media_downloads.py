import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch
import requests

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from iptv_player.downloads import (
    DownloadCancelled, download_media, filesystem_path, media_download_target,
)
from iptv_player.ui.downloads import DownloadsDialog, DownloadWorker


class Response:
    def __init__(self, chunks, content_type="video/mp4", length=None, status=200):
        self.chunks = chunks
        self.status_code = status
        self.url = "https://provider.test/movie.mp4"
        self.headers = {"Content-Type": content_type}
        if length is not None:
            self.headers["Content-Length"] = str(length)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def iter_content(self, chunk_size):
        yield from self.chunks


class MediaDownloadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cancelled = threading.Event()
        self.progress = []

    def download(self):
        return download_media(
            "https://provider.test/movie.mp4", "A: movie",
            self.directory.name, "My player", self.cancelled,
            lambda written, total: self.progress.append((written, total)),
        )

    def test_android_paths_use_episode_ids_and_safe_series_folders(self):
        movie_dir, movie_name = media_download_target(
            self.directory.name, "http://example.com:8080/movie/x/y/123.mkv",
            "Example: Movie (2025)", "Movies", "123", {},
        )
        self.assertEqual(os.path.basename(movie_dir), "Movies")
        self.assertEqual(movie_name, "Example Movie (2025).mkv")
        series_dir, episode_name = media_download_target(
            self.directory.name, "http://example.com:8080/series/x/y/456.mp4",
            "Pilot", "Series", "456",
            {"series_title": "CON", "season": "1", "episode_number": "2"},
        )
        self.assertEqual(os.path.basename(series_dir), "_CON")
        self.assertEqual(os.path.basename(os.path.dirname(series_dir)), "Series")
        self.assertEqual(episode_name, "S1 E2 - Pilot.mp4")

    @patch("iptv_player.downloads.requests.get")
    def test_saves_bytes_without_overwriting_and_passes_user_agent(self, get):
        get.return_value = Response([b"abc", b"def"], length=6)
        first = self.download()
        self.assertEqual(self.progress[0], (0, 6))
        second = self.download()
        self.assertEqual(first, second)
        for destination in (first, second):
            with open(destination, "rb") as media:
                self.assertEqual(media.read(), b"abcdef")
        self.assertEqual(self.progress[-1], (6, 6))
        self.assertEqual(get.call_args.kwargs["headers"]["User-Agent"], "My player")

    @patch("iptv_player.downloads.requests.get")
    def test_cancel_removes_partial_and_incomplete_download_is_retained(self, get):
        def cancelled_chunks():
            yield b"abc"
            self.cancelled.set()
            yield b"def"

        get.return_value = Response(cancelled_chunks())
        with self.assertRaises(DownloadCancelled):
            self.download()
        self.assertEqual(os.listdir(self.directory.name), [])

        self.cancelled.clear()
        get.return_value = Response([b"abc"], length=6)
        with patch.object(self.cancelled, "wait", return_value=False):
            with self.assertRaisesRegex(OSError, "incomplete"):
                self.download()
        self.assertEqual(os.listdir(self.directory.name), ["A_ movie.mp4.part"])

    @patch("iptv_player.downloads.requests.get")
    def test_pause_keeps_partial_for_restart(self, get):
        pause = threading.Event()
        pause.set()

        def chunks():
            yield b"abc"
            self.cancelled.set()
            yield b"def"

        get.return_value = Response(chunks(), length=6)
        with self.assertRaises(DownloadCancelled):
            download_media(
                "https://provider.test/movie.mp4", "A: movie",
                self.directory.name, "agent", self.cancelled,
                lambda *_: None, preserve_partial=pause,
            )
        with open(os.path.join(self.directory.name, "A_ movie.mp4.part"), "rb") as file:
            self.assertEqual(b"abc", file.read())

    @patch("iptv_player.downloads.requests.get")
    def test_resumes_valid_range_and_preserves_partial_after_connection_error(self, get):
        partial = os.path.join(self.directory.name, "A_ movie.mp4.part")
        with open(partial, "wb") as file:
            file.write(b"abc")
        response = Response([b"def"], length=3, status=206)
        response.headers["Content-Range"] = "bytes 3-5/6"
        get.return_value = response
        destination = self.download()
        with open(destination, "rb") as file:
            self.assertEqual(file.read(), b"abcdef")
        self.assertEqual(get.call_args.kwargs["headers"]["Range"], "bytes=3-")
        self.assertEqual(self.progress[0], (3, 6))
        self.assertFalse(os.path.exists(partial))

    @patch("iptv_player.downloads.requests.get")
    def test_interrupted_transfer_retries_with_a_range(self, get):
        def interrupted():
            yield b"abc"
            raise requests.ConnectionError("connection lost")

        resumed = Response([b"def"], length=3, status=206)
        resumed.headers["Content-Range"] = "bytes 3-5/6"
        get.side_effect = [Response(interrupted(), length=6), resumed]
        with patch.object(self.cancelled, "wait", return_value=False) as wait:
            destination = self.download()
        with open(destination, "rb") as file:
            self.assertEqual(file.read(), b"abcdef")
        wait.assert_called_once_with(5)
        self.assertEqual(get.call_args_list[1].kwargs["headers"]["Range"], "bytes=3-")

    @patch("iptv_player.downloads.requests.get")
    def test_cancel_during_retry_deletes_partial(self, get):
        def interrupted():
            yield b"abc"
            raise requests.ConnectionError("connection lost")

        get.return_value = Response(interrupted(), length=6)
        with patch.object(self.cancelled, "wait", return_value=True):
            with self.assertRaises(DownloadCancelled):
                self.download()
        self.assertEqual(os.listdir(self.directory.name), [])

    @patch("iptv_player.downloads.requests.get")
    def test_http_refusal_is_not_retried(self, get):
        get.return_value = Response([], status=403)
        with self.assertRaises(requests.HTTPError):
            self.download()
        get.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows extended paths")
    @patch("iptv_player.downloads.requests.get")
    def test_windows_long_download_paths(self, get):
        directories = []
        folder = self.directory.name
        try:
            for number in range(4):
                folder = os.path.join(folder, f"{number}-" + "x" * 70)
                os.mkdir(filesystem_path(folder))
                directories.append(folder)
            get.return_value = Response([b"video"], length=5)
            destination = download_media(
                "https://provider.test/movie.mp4", "Movie", folder, "agent",
                self.cancelled, lambda *_args: None,
            )
            with open(destination, "rb") as file:
                self.assertEqual(file.read(), b"video")
            os.remove(destination)
        finally:
            for directory in reversed(directories):
                os.rmdir(filesystem_path(directory))

    @patch("iptv_player.downloads.requests.get")
    def test_ignored_range_restarts_without_appending(self, get):
        partial = os.path.join(self.directory.name, "A_ movie.mp4.part")
        with open(partial, "wb") as file:
            file.write(b"old")
        get.return_value = Response([b"fresh"], length=5)
        destination = self.download()
        with open(destination, "rb") as file:
            self.assertEqual(file.read(), b"fresh")

    @patch("iptv_player.downloads.requests.get")
    def test_rejects_mismatched_content_range_without_corrupting_partial(self, get):
        partial = os.path.join(self.directory.name, "A_ movie.mp4.part")
        with open(partial, "wb") as file:
            file.write(b"abc")
        response = Response([b"def"], length=3, status=206)
        response.headers["Content-Range"] = "bytes 2-4/6"
        get.return_value = response
        with self.assertRaisesRegex(ValueError, "range"):
            self.download()
        with open(partial, "rb") as file:
            self.assertEqual(file.read(), b"abc")

    @patch("iptv_player.downloads.requests.get")
    def test_416_finalizes_complete_partial_and_restarts_mismatched_partial(self, get):
        partial = os.path.join(self.directory.name, "A_ movie.mp4.part")
        with open(partial, "wb") as file:
            file.write(b"abc")
        complete = Response([], status=416)
        complete.headers["Content-Range"] = "bytes */3"
        get.return_value = complete
        destination = self.download()
        with open(destination, "rb") as file:
            self.assertEqual(file.read(), b"abc")
        os.remove(destination)
        with open(partial, "wb") as file:
            file.write(b"abc")
        mismatch = Response([], status=416)
        mismatch.headers["Content-Range"] = "bytes */5"
        get.side_effect = [mismatch, Response([b"fresh"], length=5)]
        with patch.object(self.cancelled, "wait", return_value=False):
            destination = self.download()
        with open(destination, "rb") as file:
            self.assertEqual(file.read(), b"fresh")

    @patch("iptv_player.downloads.requests.get")
    def test_rejects_playlist_responses(self, get):
        get.return_value = Response([b"#EXTM3U\n#EXTINF:"])
        with self.assertRaisesRegex(ValueError, "HLS"):
            self.download()
        self.assertEqual(os.listdir(self.directory.name), [])

    @patch("iptv_player.downloads.requests.get")
    def test_compressed_response_does_not_compare_decoded_and_wire_sizes(self, get):
        response = Response([b"decoded media"], length=5)
        response.headers["Content-Encoding"] = "gzip"
        get.return_value = response
        destination = self.download()
        with open(destination, "rb") as media:
            self.assertEqual(media.read(), b"decoded media")
        self.assertEqual(self.progress[-1], (13, 0))

    @patch("iptv_player.ui.downloads.download_media")
    def test_worker_reports_failures_without_exposing_provider_urls(self, download):
        import requests

        download.side_effect = requests.ConnectionError("https://user:pass@provider")
        worker = DownloadWorker({
            "url": "https://provider", "title": "Movie", "directory": ".",
            "user_agent": "", "cancelled": self.cancelled,
        })
        outcomes = []
        worker.signals.finished.connect(lambda state, detail: outcomes.append((state, detail)))
        worker.run()
        self.assertEqual(outcomes, [("Failed", "Network error while downloading.")])
        self.cancelled.set()
        worker.run()
        self.assertEqual(outcomes[-1], ("Cancelled", ""))

    @patch("iptv_player.ui.downloads.time.monotonic", side_effect=[0, 0.01, 0.02])
    @patch("iptv_player.ui.downloads.download_media")
    def test_worker_limits_progress_updates_and_sends_last_unknown_size(self, download, _clock):
        def fake_download(_url, _title, _directory, _agent, _cancelled, progress):
            progress(0, 0)
            progress(1024, 0)
            progress(2048, 0)
            return "finished.mp4"

        download.side_effect = fake_download
        worker = DownloadWorker({
            "url": "https://provider", "title": "Movie", "directory": ".",
            "user_agent": "", "cancelled": self.cancelled,
        })
        updates = []
        worker.signals.progress.connect(lambda written, total: updates.append((written, total)))
        worker.run()
        self.assertEqual(updates, [(0, 0), (2048, 0)])

    def test_downloads_media_over_http(self):
        requests_seen = []

        class MediaHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests_seen.append(self.headers.get("User-Agent"))
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", "5")
                self.end_headers()
                self.wfile.write(b"video")

            def log_message(self, format, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), MediaHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            destination = download_media(
                f"http://127.0.0.1:{server.server_port}/movie.mp4",
                "Movie", self.directory.name, "test agent", self.cancelled,
                lambda *_args: None,
            )
            with open(destination, "rb") as media:
                self.assertEqual(media.read(), b"video")
            self.assertEqual(requests_seen, ["test agent"])
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


class DownloadQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_queue_is_sequential_and_cancels_waiting_item(self):
        started = threading.Event()
        release = threading.Event()
        called = []

        def download(url, title, directory, user_agent, cancelled, progress, **kwargs):
            called.append((title, user_agent))
            started.set()
            if not release.wait(5):
                raise OSError("test timed out")
            return "finished.mp4"

        dialog = DownloadsDialog()
        self.addCleanup(dialog.close)
        with patch("iptv_player.ui.downloads.download_media", side_effect=download):
            try:
                dialog.add_downloads(
                    [("First", "https://one", "Movies", "1"),
                     ("Second", "https://two", "Movies", "2")],
                    ".", "test agent", "account",
                )
                self.assertTrue(started.wait(5))
                dialog.list.item(1).setSelected(True)
                dialog.cancel_selected()
                release.set()
                deadline = time.monotonic() + 5
                while dialog.has_active_downloads() and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(0.01)
                self.assertFalse(dialog.has_active_downloads())
                self.assertEqual(called, [("First", "test agent")])
                self.assertEqual([job["state"] for job in dialog.jobs],
                                 ["Completed", "Cancelled"])
            finally:
                release.set()
                dialog.pool.waitForDone(6000)

    def test_duplicate_queue_entries_are_skipped_and_failures_can_retry(self):
        dialog = DownloadsDialog()
        self.addCleanup(dialog.close)
        records = [("Movie", "https://one", "Movies", "1")]
        with patch.object(dialog, "_start_next"):
            self.assertEqual(dialog.add_downloads(records, ".", "agent", "account"), 1)
            self.assertEqual(dialog.add_downloads(records, ".", "agent", "account"), 0)
            dialog.jobs[0]["state"] = "Failed"
            dialog.jobs[0]["cancelled"].set()
            dialog.list.item(0).setSelected(True)
            dialog.retry_selected()
            self.assertEqual(dialog.jobs[0]["state"], "Queued")
            self.assertFalse(dialog.jobs[0]["cancelled"].is_set())

    def test_saved_queue_restores_without_storing_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            filename = os.path.join(folder, "queue.json")
            url = "https://provider.test/movie/user/secret/1.mp4"
            resolve = lambda saved: (url, "agent") if saved["account_id"] == "account" else None
            first = DownloadsDialog()
            second = DownloadsDialog()
            self.addCleanup(first.close)
            self.addCleanup(second.close)
            first.configure_persistence(filename, resolve)
            with patch.object(first, "_start_next"):
                first.add_downloads(
                    [("Movie", url, "Movies", "1", {"title": "Movie"})],
                    folder, "agent", "account",
                )
                self.assertTrue(first.pause_for_exit())
            with open(filename, encoding="utf-8") as file:
                data = file.read()
            self.assertNotIn("secret", data)
            self.assertNotIn(url, data)
            second.configure_persistence(filename, resolve)
            with patch.object(second, "_start_next"):
                second.restore_account("account")
            self.assertEqual(["Queued"], [job["state"] for job in second.jobs])
            self.assertEqual(url, second.jobs[0]["url"])

    def test_pause_rejects_queue_that_cannot_be_restored(self):
        with tempfile.TemporaryDirectory() as folder:
            dialog = DownloadsDialog()
            self.addCleanup(dialog.close)
            dialog.configure_persistence(os.path.join(folder, "queue.json"), lambda _: None)
            with patch.object(dialog, "_start_next"):
                dialog.add_downloads(
                    [("Movie", "https://provider.test/custom", "Movies", "1", {"title": "Movie"})],
                    folder, "agent", "account",
                )
                self.assertFalse(dialog.pause_for_exit())
            self.assertEqual("Queued", dialog.jobs[0]["state"])

    @patch("iptv_player.downloads.requests.get")
    def test_restored_queue_resumes_partial_media(self, get):
        with tempfile.TemporaryDirectory() as folder:
            filename = os.path.join(folder, "queue.json")
            url = "https://provider.test/movie/user/secret/1.mp4"
            resolve = lambda _: (url, "agent")
            first = DownloadsDialog()
            second = DownloadsDialog()
            self.addCleanup(first.close)
            self.addCleanup(second.close)
            first.configure_persistence(filename, resolve)
            with patch.object(first, "_start_next"):
                first.add_downloads(
                    [("Movie", url, "Movies", "1", {"title": "Movie"})],
                    folder, "agent", "account",
                )
            movies = os.path.join(folder, "Movies")
            os.mkdir(movies)
            with open(os.path.join(movies, "Movie.mp4.part"), "wb") as file:
                file.write(b"abc")
            response = Response([b"def"], length=3, status=206)
            response.headers["Content-Range"] = "bytes 3-5/6"
            get.return_value = response
            second.configure_persistence(filename, resolve)
            second.restore_account("account")
            deadline = time.monotonic() + 5
            while second.has_active_downloads() and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.assertEqual("Completed", second.jobs[0]["state"])
            with open(os.path.join(movies, "Movie.mp4"), "rb") as file:
                self.assertEqual(b"abcdef", file.read())
            self.assertEqual("bytes=3-", get.call_args.kwargs["headers"]["Range"])
            second.pool.waitForDone(6000)


class DownloadQueueStateTests(unittest.TestCase):
    def test_queue_does_not_restore_after_provider_account_changes(self):
        from IPTVPlayer import IPTVPlayerApp
        from iptv_player.sync import account_key

        window = SimpleNamespace(
            active_account_id="account", server="https://new.test", username="user",
            current_user_agent="agent", _history_entry_url=Mock(return_value="https://new.test/1.mp4"),
        )
        saved = {
            "account_id": "account", "provider_key": account_key("https://old.test", "user"),
            "stream_id": "1", "extension": "mp4", "directory": ".", "title": "Movie",
            "content_type": "Movies", "metadata": {"title": "Movie"},
        }
        self.assertIsNone(IPTVPlayerApp._resolve_saved_download(window, saved))
        window._history_entry_url.assert_not_called()

    def test_sequential_queue_skips_cancelled_items(self):
        class QueueHarness:
            add_downloads = DownloadsDialog.add_downloads
            _update_item = staticmethod(DownloadsDialog._update_item)
            _start_next = DownloadsDialog._start_next
            _finished = DownloadsDialog._finished
            _render_metrics = DownloadsDialog._render_metrics
            _resume_offset = DownloadsDialog._resume_offset
            cancel_selected = DownloadsDialog.cancel_selected
            list_name = None
            queue_resolver = None
            exiting = False

            def __init__(self):
                self.jobs = []
                self.current = None
                self.worker = None
                self.pool = Mock()
                self.list = Mock()
                self.progress = Mock()
                self.metrics = Mock()
                self.metrics_timer = Mock()
                self._progress = Mock()
                self.download_completed = Mock()
                self._save_queue = Mock()

        queue = QueueHarness()
        first, second, third = Mock(), Mock(), Mock()
        queue.list.row.return_value = 1
        queue.list.selectedItems.return_value = [second]
        with patch("iptv_player.ui.downloads.QListWidgetItem", side_effect=[first, second, third]):
            with patch("iptv_player.ui.downloads.DownloadWorker") as worker:
                queue.add_downloads(
                    [("One", "https://one", "Movies", "1"),
                     ("Two", "https://two", "Movies", "2"),
                     ("Three", "https://three", "Series", "3")],
                    ".", "agent", "account",
                )
                self.assertEqual(queue.current["title"], "One")
                queue.cancel_selected()
                queue._finished("Completed", "one.mp4")
                self.assertEqual(queue.current["title"], "Three")
                queue._finished("Completed", "three.mp4")
                self.assertIsNone(queue.current)
                self.assertEqual(
                    [job["state"] for job in queue.jobs],
                    ["Completed", "Cancelled", "Completed"],
                )
                self.assertEqual(worker.call_count, 2)
                self.assertEqual(
                    queue.download_completed.emit.call_args_list[0].args,
                    ("account", "Movies", "1", "one.mp4"),
                )

    def test_size_speed_eta_and_stalled_or_unknown_download(self):
        class MetricsHarness:
            _progress = DownloadsDialog._progress
            _sample_speed = DownloadsDialog._sample_speed
            _render_metrics = DownloadsDialog._render_metrics

            def __init__(self):
                self.current = {"written": 0, "total": 0}
                self.progress = Mock()
                self.metrics = Mock()
                self._started_at = self._last_sample_at = 10.0
                self._last_sample_bytes = 0
                self._speed = None

        h = MetricsHarness()
        with patch("iptv_player.ui.downloads.time.monotonic", side_effect=[10.1, 12.0, 13.0, 14.0]):
            h._progress(1024 * 1024, 4 * 1024 * 1024)
            self.assertIn("1.0 MiB / 4.0 MiB", h.metrics.setText.call_args.args[0])
            h._sample_speed()
            text = h.metrics.setText.call_args.args[0]
            self.assertIn("Speed: 512.0 KiB/s", text)
            self.assertIn("Remaining: 0:06", text)
            self.assertIn("Elapsed: 0:02", text)
            h._sample_speed()
            text = h.metrics.setText.call_args.args[0]
            self.assertIn("Speed: 341.3 KiB/s", text)
            self.assertIn("Remaining: 0:09", text)
            h._progress(3 * 1024 ** 3, 0)
            self.assertIn("3.0 GiB / Unknown", h.metrics.setText.call_args.args[0])

    def test_resumed_bytes_are_not_counted_as_transfer_speed(self):
        class MetricsHarness:
            _resume_offset = DownloadsDialog._resume_offset
            _sample_speed = DownloadsDialog._sample_speed
            _render_metrics = DownloadsDialog._render_metrics

            def __init__(self):
                self.current = {"written": 10 * 1024 * 1024, "total": 0}
                self.metrics = Mock()
                self._started_at = self._last_sample_at = 10.0
                self._speed = None

        h = MetricsHarness()
        h._resume_offset(h.current["written"])
        h.current["written"] += 1024
        with patch("iptv_player.ui.downloads.time.monotonic", return_value=11.0):
            h._sample_speed()
        self.assertIn("Speed: 1.0 KiB/s", h.metrics.setText.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
