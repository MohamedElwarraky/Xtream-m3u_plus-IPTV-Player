"""Exercise bulk preparation without constructing the main application window."""

import ast
from os import path
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from iptv_player.download_links import (
    episode_download_title, export_restriction, flatten_series_episodes,
)
from iptv_player.provider.series import episodes_by_season


def download_methods():
    source = Path(__file__).resolve().parents[1] / "IPTVPlayer.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    app_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "IPTVPlayerApp"
    )
    names = {
        "_export_download_requests", "_download_record",
        "_append_download_export_record", "_append_prepared_download",
        "_series_download_export_finished", "_finish_download_export",
        "_queue_media_downloads",
    }
    namespace = {
        "episode_download_title": episode_download_title,
        "export_restriction": export_restriction,
        "flatten_series_episodes": flatten_series_episodes,
        "episodes_by_season": episodes_by_season,
        "QMessageBox": Mock(),
        "QFileDialog": Mock(),
        "path": path,
    }
    module = ast.Module(
        body=[node for node in app_class.body
              if isinstance(node, ast.FunctionDef) and node.name in names],
        type_ignores=[],
    )
    exec(compile(module, str(source), "exec"), namespace)
    return (
        {name: namespace[name] for name in names},
        namespace["QMessageBox"], namespace["QFileDialog"],
    )


class BulkDownloadTests(unittest.TestCase):
    def setUp(self):
        methods, self.message_box, self.file_dialog = download_methods()
        self.window = type("DownloadHarness", (), methods)()
        self.window._parental_entry_requires = lambda kind, entry: False
        self.window.active_account_id = "account"
        self.window.allow_all_category_exports = False
        self.window.max_series_per_export = 2
        self.window._download_export_batch = None
        self.window._history_entry_url = Mock(side_effect=lambda item: (
            f"https://provider.test/{item['stream_id']}.mp4"
            if item.get("stream_id") else ""
        ))
        self.window._episode_download_url = Mock(side_effect=lambda item: (
            f"https://provider.test/{item['id']}.mp4" if item.get("id") else ""
        ))
        self.window._queue_media_downloads = Mock()
        self.window._start_next_series_download_export = Mock()
        self.window._show_download_export_restriction = Mock()
        self.window._series_download_export_failed = Mock()
        self.window.animate_progress = Mock()

    def test_season_deduplicates_episodes_and_uses_series_names(self):
        episode = {"id": 11, "title": "Pilot", "episode_num": 1}
        request = {
            "scope": "season", "title": "Show - Season 1",
            "data": {"series_title": "Show", "season": "Season 1",
                     "episodes": [episode, episode]},
        }
        self.window._export_download_requests([request], "Show", "download")
        queued = self.window._queue_media_downloads.call_args.args[0]
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["title"], "Show - Season 01 - Episode 01 - Pilot")
        self.assertEqual(queued[0]["data"]["id"], 11)

    def test_series_episodes_are_prepared_in_season_order(self):
        request = {"scope": "series", "title": "Show", "data": {"series_id": 7}}
        self.window._export_download_requests([request], "Show", "download")
        batch = self.window._download_export_batch
        self.window._series_download_export_finished(batch, batch["series_jobs"][0], {
            "episodes": [
                {"id": 12, "season": 2, "episode_num": 1, "title": "Next"},
                {"id": 11, "season": 1, "episode_num": 1, "title": "Pilot"},
            ],
        })
        self.assertEqual([item["data"]["id"] for item in batch["media_requests"]], [11, 12])
        self.assertEqual(batch["media_requests"][0]["title"],
                         "Show - Season 01 - Episode 01 - Pilot")

    def test_missing_media_is_reported_but_valid_movies_are_queued(self):
        requests = [
            {"scope": "movie", "title": "Good", "data": {"stream_id": 1}},
            {"scope": "movie", "title": "Bad", "data": {"name": "Bad"}},
        ]
        self.window._export_download_requests(requests, "Movies", "download")
        self.message_box.warning.assert_called_once()
        queued = self.window._queue_media_downloads.call_args.args[0]
        self.assertEqual([item["title"] for item in queued], ["Good"])

    def test_shared_url_keeps_distinct_media_ids_for_local_playback(self):
        requests = [
            {"scope": "movie", "title": "First",
             "data": {"stream_id": 1, "url": "https://provider.test/shared.mp4"}},
            {"scope": "movie", "title": "Second",
             "data": {"stream_id": 2, "url": "https://provider.test/shared.mp4"}},
        ]
        self.window._export_download_requests(requests, "Movies", "download")
        queued = self.window._queue_media_downloads.call_args.args[0]
        self.assertEqual([item["data"]["stream_id"] for item in queued], [1, 2])

    def test_all_and_series_request_limits_apply_to_downloads(self):
        self.window._export_download_requests(
            [{"scope": "movie", "data": {"stream_id": 1}}],
            "All", "download", includes_all=True,
        )
        self.window._show_download_export_restriction.assert_called_with("all_disabled", 0)
        self.window._export_download_requests(
            [{"scope": "series", "data": {"series_id": number}}
             for number in range(1, 4)], "Series", "download",
        )
        self.window._show_download_export_restriction.assert_called_with("series_limit", 3)
        self.window._queue_media_downloads.assert_not_called()

    def test_account_change_prevents_prepared_series_from_being_queued(self):
        request = {"scope": "series", "title": "Show", "data": {"series_id": 7}}
        self.window._export_download_requests([request], "Show", "download")
        batch = self.window._download_export_batch
        self.window.active_account_id = "another-account"
        self.window._series_download_export_finished(batch, batch["series_jobs"][0], {
            "episodes": {"1": [{"id": 11}]},
        })
        self.assertEqual(batch["media_requests"], [])
        self.window._finish_download_export(batch)
        self.window._queue_media_downloads.assert_not_called()

    def test_invalid_series_episode_data_is_reported_as_failure(self):
        request = {"scope": "series", "title": "Show", "data": {"series_id": 7}}
        self.window._export_download_requests([request], "Show", "download")
        batch = self.window._download_export_batch
        self.window._series_download_export_finished(batch, batch["series_jobs"][0], {
            "episodes": [{"id": 11}],
        })
        self.window._series_download_export_failed.assert_called_once_with(batch)
        self.assertEqual(batch["media_requests"], [])

    def test_account_change_while_choosing_folder_cancels_queue(self):
        self.window.current_user_agent = "player"
        self.window.downloads_dialog = Mock()
        self.window._show_downloads = Mock()
        self.window.download_directory = ""

        def change_account():
            self.window.active_account_id = "another-account"
            self.window.download_directory = tempfile.gettempdir()
            return True

        self.window._choose_download_directory = Mock(side_effect=change_account)
        queue = type(self.window)._queue_media_downloads.__get__(self.window)
        queue([{"scope": "movie", "title": "Film",
                "data": {"stream_id": 1, "url": "https://provider.test/1.mp4"}}])
        self.window.downloads_dialog.add_downloads.assert_not_called()
        self.window._show_downloads.assert_not_called()

    def test_existing_folder_is_used_without_prompting(self):
        self.window.current_user_agent = "player"
        self.window.downloads_dialog = Mock()
        self.window._show_downloads = Mock()
        self.window._choose_download_directory = Mock()
        self.window.download_directory = tempfile.gettempdir()
        queue = type(self.window)._queue_media_downloads.__get__(self.window)
        queue([{"scope": "movie", "title": "Film",
                "data": {"stream_id": 1, "url": "https://provider.test/1.mp4"}}])
        self.window._choose_download_directory.assert_not_called()
        self.assertEqual(self.window.downloads_dialog.add_downloads.call_args.args[1],
                         tempfile.gettempdir())

    def test_missing_folder_is_reported_without_queueing(self):
        self.window.current_user_agent = "player"
        self.window.downloads_dialog = Mock()
        self.window._show_downloads = Mock()
        with tempfile.TemporaryDirectory() as directory:
            self.window.download_directory = str(Path(directory) / "missing")
            queue = type(self.window)._queue_media_downloads.__get__(self.window)
            queue([{"scope": "movie", "title": "Film",
                    "data": {"stream_id": 1, "url": "https://provider.test/1.mp4"}}])
        self.message_box.warning.assert_called_once()
        self.window.downloads_dialog.add_downloads.assert_not_called()


if __name__ == "__main__":
    unittest.main()
