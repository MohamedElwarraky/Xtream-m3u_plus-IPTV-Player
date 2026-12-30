import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from IPTVPlayer import IPTVPlayerApp
from iptv_player.storage.downloads import (
    account_download_index_file, claim_download_name, load_download_index, local_or_stream,
    prefer_local_playlist, remember_download, scan_download_folder,
)


class DownloadLibraryTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
