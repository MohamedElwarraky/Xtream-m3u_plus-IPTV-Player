import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PyQt5.QtWidgets import QApplication, QListWidgetItem, QMessageBox
from IPTVPlayer import IPTVPlayerApp
from iptv_player.ui.downloads import DownloadsDialog
from iptv_player.storage.downloads import (
    account_download_index_file, claim_download_name, delete_download_file, load_download_index, local_or_stream,
    prefer_local_playlist, remember_download, scan_download_folder,
)


class DownloadLibraryTests(unittest.TestCase):
    def test_library_includes_copied_videos_and_excludes_partial_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "Series" / "Show"
            folder.mkdir(parents=True)
            video = folder / "S1 E2 - Pilot.mp4"
            video.write_bytes(b"video")
            (folder / "S1 E3 - Next.mp4.part").write_bytes(b"partial")
            (root / "notes.txt").write_text("not a video")
            entries = scan_download_folder(directory)["library"]
            self.assertEqual(len(entries), 1)
            self.assertEqual(Path(entries[0]["path"]), video)
            self.assertEqual(entries[0]["size"], 5)
            self.assertEqual(Path(entries[0]["relative"]), Path("Series") / "Show" / video.name)

    def test_delete_is_limited_to_regular_videos_in_selected_folder(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as other:
            movie = Path(directory) / "movie.mkv"
            outside = Path(other) / "other.mkv"
            partial = Path(directory) / "incomplete.mp4.part"
            for file in (movie, outside, partial):
                file.write_bytes(b"video")
            with self.assertRaises(ValueError):
                delete_download_file(directory, str(outside))
            with self.assertRaises(ValueError):
                delete_download_file(directory, str(partial))
            with patch("iptv_player.storage.downloads.os.path.islink", return_value=True):
                with self.assertRaises(ValueError):
                    delete_download_file(directory, str(movie))
            delete_download_file(directory, str(movie))
            self.assertFalse(movie.exists())
            self.assertTrue(outside.exists())
            self.assertTrue(partial.exists())

    def test_scans_tagged_files_for_matching_provider_and_ignores_partials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            movies = root / "Movies"
            movies.mkdir()
            movie = movies / "Movie [movie-123-4ce6a24d].mkv"
            movie.write_bytes(b"video")
            (movies / "Other [movie-124-4ce6a24d].mp4.part").write_bytes(b"partial")
            other = movies / "Plain Movie.mp4"
            other.write_bytes(b"video")
            scan = scan_download_folder(directory)
            entry = {"type": "Movies", "stream_id": "123", "title": "Movie"}
            self.assertEqual(local_or_stream({}, entry, "http://example.com:8080/a", scan), str(movie))
            self.assertEqual(local_or_stream({}, entry, "http://other.example/a", scan),
                             "http://other.example/a")
            entry = {"type": "Movies", "stream_id": "124", "title": "Plain Movie"}
            self.assertEqual(local_or_stream({}, entry, "http://example.com:8080/a", scan), str(other))
            entry["type"] = "Series"
            self.assertEqual(local_or_stream({}, entry, "http://example.com:8080/a", scan),
                             "http://example.com:8080/a")

    def test_scan_skips_ambiguous_names_and_files_beyond_four_levels(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for subfolder in ("one", "two"):
                folder = root / "Movies" / subfolder
                folder.mkdir(parents=True)
                (folder / "Same [movie-1-4ce6a24d].mp4").write_bytes(b"video")
            deep = root / "Series" / "show" / "one" / "two" / "three"
            deep.mkdir(parents=True)
            (deep / "Episode [series-2-4ce6a24d].mp4").write_bytes(b"video")
            scan = scan_download_folder(directory)
            self.assertIsNone(scan["tagged"]["movie-1-4ce6a24d"])
            self.assertNotIn("series-2-4ce6a24d", scan["tagged"])

    def test_old_files_lose_the_id_and_stay_recognised(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            movies = root / "Movies"
            movies.mkdir()
            names = str(root / "streamnator-0a.json")
            (movies / "Film [movie-1-4ce6a24d].mkv").write_bytes(b"one")
            (movies / "Film [movie-2-4ce6a24d].mkv").write_bytes(b"two")
            (movies / "Half [movie-3-4ce6a24d].mp4.part").write_bytes(b"part")
            scan_download_folder(directory, names)
            self.assertEqual(
                sorted(path.name for path in movies.iterdir()),
                ["Film (2).mkv", "Film.mkv", "Half.mp4.part"],
            )
            scan = scan_download_folder(directory, names)
            for stream_id, content in (("1", b"one"), ("2", b"two")):
                found = local_or_stream(
                    {}, {"type": "Movies", "stream_id": stream_id, "title": "Film"},
                    "http://example.com:8080/a", scan,
                )
                self.assertEqual(Path(found).read_bytes(), content)
            self.assertEqual(claim_download_name(
                names, directory, str(movies), "Half.mp4", "movie-3-4ce6a24d"), "Half.mp4")

    def test_same_title_gets_a_number_and_unrecorded_episodes_match_by_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            season = root / "Series" / "Show"
            season.mkdir(parents=True)
            names = str(root / "streamnator-0a.json")

            def claim(tag):
                return claim_download_name(names, directory, str(season), "S1 E2 - Pilot.mp4", tag)

            self.assertEqual(claim("series-5-a"), "S1 E2 - Pilot.mp4")
            (season / "S1 E2 - Pilot.mp4.part").write_bytes(b"part")
            self.assertEqual(claim("series-6-a"), "S1 E2 - Pilot (2).mp4")
            self.assertEqual(claim("series-5-a"), "S1 E2 - Pilot.mp4")

            (season / "S1 E3 - Next.mp4").write_bytes(b"copied")
            entry = {"type": "Series", "stream_id": "9", "title": "Next",
                     "series_title": "Show", "season": "1"}
            stream = "http://example.com/a"
            scan = scan_download_folder(directory, names)
            self.assertEqual(local_or_stream({}, entry, stream, scan),
                             str(season / "S1 E3 - Next.mp4"))
            entry["season"] = "2"
            self.assertEqual(local_or_stream({}, entry, stream, scan), stream)

    def test_reads_lists_copied_from_other_devices_without_changing_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            movies = root / "Movies"
            movies.mkdir()
            (movies / "Film.mkv").write_bytes(b"phone")
            phone = root / "streamnator-ab12.json"
            phone.write_text(json.dumps({"items": {"movie-7-4ce6a24d": "Movies/Film.mkv"}}))
            (root / "streamnator-ff.json").write_text("half copied")
            own = str(root / "streamnator-cd34.json")
            entry = {"type": "Movies", "stream_id": "7", "title": "Renamed by provider"}
            scan = scan_download_folder(directory, own)
            self.assertEqual(local_or_stream({}, entry, "http://example.com:8080/a", scan),
                             str(movies / "Film.mkv"))
            self.assertEqual(claim_download_name(
                own, directory, str(movies), "Film.mkv", "movie-7-4ce6a24d"), "Film.mkv")
            self.assertEqual(claim_download_name(
                own, directory, str(movies), "Film.mkv", "movie-8-4ce6a24d"), "Film (2).mkv")
            self.assertEqual(json.loads(phone.read_text())["items"],
                             {"movie-7-4ce6a24d": "Movies/Film.mkv"})

    def test_completed_downloads_are_scoped_by_account_and_type(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            index_a = account_download_index_file(root / "downloads.json", "account-a")
            index_b = account_download_index_file(root / "downloads.json", "account-b")
            media = root / "episode.mp4"
            media.write_bytes(b"video")
            remember_download(index_a, "Series", "42", str(media))

            episode = {"type": "Series", "stream_id": "42"}
            movie = {"type": "Movies", "stream_id": "42"}
            stream = "https://provider.test/episode"
            self.assertEqual(local_or_stream(load_download_index(index_a), episode, stream), str(media))
            self.assertEqual(local_or_stream(load_download_index(index_a), movie, stream), stream)
            self.assertEqual(local_or_stream(load_download_index(index_b), episode, stream), stream)
            self.assertNotIn("https:", Path(index_a).read_text(encoding="utf-8"))
            media.unlink()
            self.assertEqual(local_or_stream(load_download_index(index_a), episode, stream), stream)

    def test_corrupt_index_is_not_silently_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "downloads.json"
            filename.write_text("{", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                remember_download(filename, "Movies", "1", "movie.mp4")
            self.assertEqual(filename.read_text(encoding="utf-8"), "{")

    def test_playlist_prefers_downloads_and_keeps_stream_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            media = Path(directory) / "movie.mp4"
            media.write_bytes(b"video")
            playlist = [
                {"url": "https://provider.test/movie",
                 "history": {"type": "Movies", "stream_id": "1"}},
                {"url": "https://provider.test/live",
                 "history": {"type": "LIVE", "stream_id": "2"}},
            ]
            prefer_local_playlist({"Movies:1": str(media)}, playlist)
            self.assertEqual(playlist[0]["url"], str(media))
            self.assertEqual(playlist[0]["stream_url"], "https://provider.test/movie")
            self.assertEqual(playlist[1]["url"], "https://provider.test/live")
            self.assertNotIn("stream_url", playlist[1])

    def test_external_playback_prefers_completed_file_and_falls_back(self):
        class PlaybackHarness:
            play_item = IPTVPlayerApp.play_item
            _load_download_index = IPTVPlayerApp._load_download_index
            _remember_download = IPTVPlayerApp._remember_download

            def __init__(self, base):
                self.download_index_base_file = str(base)
                self.active_account_id = "account"
                self.external_player_command = "player"
                self.current_user_agent = "agent"
                self._embedded_player_command_queue = None
                self._start_download_scan = Mock()
                self._process_embedded_player_events = Mock()
                self._history_with_saved_progress = lambda entry: entry
                self._record_history_access = lambda entry: entry
                self._parental_entry_requires = lambda kind, entry: False
                self.animate_progress = Mock()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "movie.mp4"
            media.write_bytes(b"video")
            window = PlaybackHarness(root / "downloads.json")
            entry = {"type": "Movies", "stream_id": "42"}
            stream = "https://provider.test/movie"
            window._remember_download("account", "Movies", "42", str(media))
            with patch("IPTVPlayer.launch_external_player") as launch:
                window.play_item(stream, "Movie", entry)
                self.assertEqual(launch.call_args.args[1], str(media))
                window.play_item("", "Movie", entry)
                self.assertEqual(launch.call_args.args[1], str(media))
                media.unlink()
                window.play_item(stream, "Movie", entry)
                self.assertEqual(launch.call_args.args[1], stream)

    def test_embedded_player_preserves_selected_index_and_local_playlist(self):
        class EmbeddedHarness:
            _play_embedded = IPTVPlayerApp._play_embedded
            _load_download_index = IPTVPlayerApp._load_download_index
            _parental_playlist = IPTVPlayerApp._parental_playlist

            def __init__(self, base, playlist):
                self.download_index_base_file = str(base)
                self.active_account_id = "account"
                self.server = self.username = self.password = ""
                self.current_user_agent = ""
                self.epg_offset_minutes = 0
                self.history_file = ""
                self._embedded_player_process = None
                self._embedded_player_command_queue = Mock()
                self.keep_on_top_checkbox = Mock()
                self._get_programme_service = Mock()
                self._collect_visible_playlist = Mock(return_value=(playlist, 1, "Second"))
                self._ensure_embedded_player_process = Mock()
                self._parental_entry_requires = lambda kind, entry: False
                self.animate_progress = Mock()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "episode.mp4"
            media.write_bytes(b"video")
            base = root / "downloads.json"
            index_file = account_download_index_file(base, "account")
            remember_download(index_file, "Series", "2", str(media))
            history = {"type": "Series", "stream_id": "2"}
            playlist = [
                {"name": "First", "url": "https://provider.test/1",
                 "history": {"type": "Series", "stream_id": "1"}},
                {"name": "Second", "url": "https://provider.test/2", "history": history},
            ]
            window = EmbeddedHarness(base, playlist)
            window._play_embedded("https://provider.test/2", history)
            payload = window._embedded_player_command_queue.put.call_args.args[0]
            self.assertEqual(payload["index"], 1)
            self.assertEqual(payload["url"], str(media))
            self.assertEqual(payload["playlist"][1]["stream_url"], "https://provider.test/2")

    def test_download_button_reopens_minimized_or_closed_queue(self):
        window = Mock()
        window.downloads_dialog.isMinimized.return_value = True
        IPTVPlayerApp._show_downloads(window)
        window.downloads_dialog.showNormal.assert_called_once()
        window.downloads_dialog.raise_.assert_called_once()
        window.downloads_dialog.activateWindow.assert_called_once()

        window.reset_mock()
        window.downloads_dialog.isMinimized.return_value = False
        IPTVPlayerApp._show_downloads(window)
        window.downloads_dialog.show.assert_called_once()


class DownloadLibraryUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_sorting_and_playback_use_only_siblings_in_episode_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in (Path("Series") / "Show" / "S1 E10 - Ten.mp4",
                         Path("Series") / "Show" / "S1 E2 - Two.mp4",
                         Path("Movies") / "Another.mp4"):
                video = root / name
                video.parent.mkdir(parents=True, exist_ok=True)
                video.write_bytes(b"video")
            dialog = DownloadsDialog()
            self.addCleanup(dialog.close)
            dialog.set_library(directory, scan_download_folder(directory)["library"])
            received = []
            dialog.play_requested.connect(lambda filename, title, items: received.append((filename, title, items)))
            self.assertIn("S1 E2 - Two", dialog.library_list.item(1).text())
            self.assertIn("S1 E10 - Ten", dialog.library_list.item(2).text())
            dialog.library_list.setCurrentRow(2)
            dialog.play_selected_file()
            self.assertEqual(received[0][1], "S1 E10 - Ten")
            self.assertEqual([item["name"] for item in received[0][2]],
                             ["S1 E2 - Two", "S1 E10 - Ten"])
            dialog.library_sort.setCurrentIndex(dialog.library_sort.findData("name_desc"))
            self.assertIn("S1 E10 - Ten", dialog.library_list.item(0).text())

    def test_delete_confirmation_and_refresh_remove_completed_job(self):
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "movie.mp4"
            video.write_bytes(b"video")
            dialog = DownloadsDialog()
            self.addCleanup(dialog.close)
            dialog.set_library(directory, scan_download_folder(directory)["library"])
            queue_item = QListWidgetItem("Movie - Completed")
            dialog.list.addItem(queue_item)
            dialog.jobs.append({"state": "Completed", "destination": str(video), "item": queue_item})
            dialog.library_list.setCurrentRow(0)
            with patch("iptv_player.ui.downloads.QMessageBox.question", return_value=QMessageBox.No):
                dialog.delete_selected_file()
            self.assertTrue(video.exists())
            self.assertIsNone(dialog.library_worker)

            dialog.refresh_requested.connect(
                lambda: dialog.set_library(directory, scan_download_folder(directory)["library"]))
            with patch("iptv_player.ui.downloads.QMessageBox.question", return_value=QMessageBox.Yes):
                dialog.delete_selected_file()
                deadline = time.monotonic() + 5
                while dialog.library_worker is not None and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(0.01)
                self.assertIsNone(dialog.library_worker)
            dialog.library_pool.waitForDone(5000)
            self.assertFalse(video.exists())
            self.assertEqual(dialog.library_list.count(), 0)
            self.assertEqual(dialog.jobs, [])
            self.assertEqual(dialog.list.count(), 0)

    def test_main_window_plays_downloaded_sibling_queue_and_clears_override(self):
        playlist = [{"name": "First", "url": "first.mp4"}, {"name": "Second", "url": "second.mp4"}]
        window = SimpleNamespace(_browse_playback_queue=None)
        seen = []
        window.play_item = lambda filename, title: seen.append((filename, title, window._browse_playback_queue))
        IPTVPlayerApp._play_downloaded_file(window, "second.mp4", "Second", playlist)
        self.assertEqual(seen, [("second.mp4", "Second", (playlist, 1, "Second"))])
        self.assertIsNone(window._browse_playback_queue)

    def test_delete_stale_file_reports_error_and_refreshes(self):
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "movie.mp4"
            video.write_bytes(b"video")
            dialog = DownloadsDialog()
            self.addCleanup(dialog.close)
            dialog.set_library(directory, scan_download_folder(directory)["library"])
            dialog.library_list.setCurrentRow(0)
            video.unlink()
            refreshed = []
            dialog.refresh_requested.connect(lambda: refreshed.append(True))
            with patch("iptv_player.ui.downloads.QMessageBox.question", return_value=QMessageBox.Yes), \
                 patch("iptv_player.ui.downloads.QMessageBox.warning") as warning:
                dialog.delete_selected_file()
                deadline = time.monotonic() + 5
                while dialog.library_worker is not None and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(0.01)
                self.assertIsNone(dialog.library_worker)
                warning.assert_called_once()
            dialog.library_pool.waitForDone(5000)
            self.assertEqual(refreshed, [True])
            self.assertTrue(dialog.delete_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
