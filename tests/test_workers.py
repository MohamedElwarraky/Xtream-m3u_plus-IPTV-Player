from types import SimpleNamespace
import unittest
from unittest.mock import patch

from iptv_player.provider.workers import FetchDataWorker, MovieInfoFetcher


class FetchDataWorkerTests(unittest.TestCase):
    def test_snapshots_account_files_before_provider_switch(self):
        parent = SimpleNamespace(
            current_user_agent="Original agent",
            cache_file="provider_catalog_cache.json",
            legacy_cache_file="all_cached_data.json",
            active_account_id="first-account",
            favorites_file="provider_favorites.first-account.json",
        )
        worker = FetchDataWorker(
            "http://provider.test",
            "user",
            "password",
            "live-format",
            "movie-format",
            "series-format",
            parent,
        )

        parent.current_user_agent = "New agent"
        parent.active_account_id = "second-account"
        parent.favorites_file = "provider_favorites.second-account.json"

        self.assertEqual(worker.user_agent, "Original agent")
        self.assertEqual(worker.cache_file_identifier, "first-account")
        self.assertEqual(
            worker.favorites_file,
            "provider_favorites.first-account.json",
        )

    def test_movie_details_error_does_not_expose_provider_error(self):
        worker = MovieInfoFetcher("server", "user", "password", 1, hide_error_details=True)
        errors = []
        worker.signals.error.connect(errors.append)
        with patch("iptv_player.provider.workers.XtreamClient", side_effect=RuntimeError("private")), \
             patch("builtins.print") as output:
            worker.run()
        self.assertEqual(errors, ["Provider request failed"])
        output.assert_called_once_with("Movie details request failed")


if __name__ == "__main__":
    unittest.main()
