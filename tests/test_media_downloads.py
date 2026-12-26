import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from iptv_player.downloads import DownloadCancelled, download_media
from iptv_player.ui.downloads import DownloadsDialog, DownloadWorker


class Response:
    def __init__(self, chunks, content_type="video/mp4", length=None):
        self.chunks = chunks
        self.url = "https://provider.test/movie.mp4"
        self.headers = {"Content-Type": content_type}
        if length is not None:
            self.headers["Content-Length"] = str(length)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def raise_for_status(self):
        pass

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

    @patch("iptv_player.downloads.requests.get")
    def test_saves_bytes_without_overwriting_and_passes_user_agent(self, get):
        get.return_value = Response([b"abc", b"def"], length=6)
        first = self.download()
        self.assertEqual(self.progress[0], (0, 6))
        second = self.download()
        self.assertNotEqual(first, second)
        for destination in (first, second):
            with open(destination, "rb") as media:
                self.assertEqual(media.read(), b"abcdef")
        self.assertEqual(self.progress[-1], (6, 6))
        self.assertEqual(get.call_args.kwargs["headers"]["User-Agent"], "My player")

    @patch("iptv_player.downloads.requests.get")
    def test_cancelled_and_incomplete_downloads_remove_partial_file(self, get):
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
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.download()
        self.assertEqual(os.listdir(self.directory.name), [])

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

        def download(url, title, directory, user_agent, cancelled, progress):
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


class DownloadQueueStateTests(unittest.TestCase):
    def test_sequential_queue_skips_cancelled_items(self):
        class QueueHarness:
            add_downloads = DownloadsDialog.add_downloads
            _update_item = staticmethod(DownloadsDialog._update_item)
            _start_next = DownloadsDialog._start_next
            _finished = DownloadsDialog._finished
            _render_metrics = DownloadsDialog._render_metrics
            cancel_selected = DownloadsDialog.cancel_selected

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
            self.assertIn("Speed: 0 B/s", text)
            self.assertIn("Remaining: Unknown", text)
            h._progress(3 * 1024 ** 3, 0)
            self.assertIn("3.0 GiB / Unknown", h.metrics.setText.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
