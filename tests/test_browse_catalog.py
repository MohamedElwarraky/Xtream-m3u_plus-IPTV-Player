import os
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QPalette
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QLabel, QListView, QAbstractItemView, QMessageBox

from iptv_player.storage.history import continue_entries, continue_target, record_history
from iptv_player.ui.browse_catalog import BrowseCatalog
from iptv_player.ui.browse_details import BrowseDetailsDialog, _progress_text
from iptv_player.ui.poster_catalog import PosterCache
from iptv_player.download_links import download_tag


class BrowseCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.cache = PosterCache(lambda: "player")
        self.browser = BrowseCatalog(self.cache)
        self.browser.resize(900, 600)
        self.browser.set_catalog(
            {"Movies": [{"category_id": "1", "category_name": "Action"}],
             "Series": [{"category_id": "2", "category_name": "Shows"}]},
            {"Movies": [{"stream_id": 1, "category_id": "1", "name": "Café Film",
                         "favorite": True},
                        {"stream_id": 2, "category_id": "1", "name": "Other"}],
             "Series": [{"series_id": 3, "category_id": "2", "name": "First Show"}]},
        )
        self.browser.show()
        self.app.processEvents()

    def tearDown(self):
        self.browser.close()

    def test_header_shows_app_name(self):
        self.assertIn("NOVAIPTV", [label.text() for label in self.browser.findChildren(QLabel)])

    def test_search_is_debounced_and_uses_preindexed_normalized_names(self):
        self.browser.search.setText("cafe")
        self.assertEqual(len(self.browser.canvas._rows), 2)
        QTest.qWait(250)
        rows = self.browser.canvas._rows
        self.assertEqual([row["name"] for row in rows], ["Action"])
        self.assertEqual(rows[0]["items"][0][0]["name"], "Café Film")

    def test_navigation_and_category_filter_keep_only_matching_rows(self):
        self.browser._set_kind("Series")
        self.assertEqual([row["name"] for row in self.browser.canvas._rows], ["Shows"])
        self.browser._set_kind("Favorites")
        rows = self.browser.canvas._rows
        self.assertEqual([row["name"] for row in rows], ["Action"])
        self.assertEqual(len(rows[0]["items"]), 1)
        self.browser._set_kind("All")
        self.browser.category.setCurrentIndex(2)
        self.assertEqual([row["name"] for row in self.browser.canvas._rows], ["Shows"])
        self.assertTrue(self.browser.canvas._grid)

    def test_sorting_applies_to_rows_grid_search_and_default_order(self):
        entries = [
            {"stream_id": 1, "category_id": "1", "name": "Zulu", "rating": "8"},
            {"stream_id": 2, "category_id": "1", "name": "Éclair", "rating": "4"},
            {"stream_id": 3, "category_id": "1", "title": "alpha"},
            {"stream_id": 4, "category_id": "1", "name": "Beta", "rating": "8"},
        ]
        self.browser.set_catalog(
            {"Movies": [{"category_id": "1", "category_name": "Action"}]},
            {"Movies": entries},
        )

        def ids():
            return [item[0]["stream_id"] for item in self.browser.canvas._rows[0]["items"]]

        self.browser.set_sort_mode("a_z")
        self.assertEqual(ids(), [3, 4, 2, 1])
        self.browser.category.setCurrentIndex(1)
        self.browser.set_sort_mode("z_a")
        self.assertEqual(ids(), [1, 2, 4, 3])
        self.browser.set_sort_mode("rating_desc")
        self.assertEqual(ids(), [1, 4, 2, 3])
        self.browser.set_sort_mode("rating_asc")
        self.assertEqual(ids(), [2, 1, 4, 3])
        self.browser.search.setText("a")
        QTest.qWait(250)
        self.assertEqual(ids(), [2, 4, 3])
        self.browser.search.clear()
        QTest.qWait(250)
        self.browser.set_sort_mode("disabled")
        self.assertEqual(ids(), [1, 2, 3, 4])
        self.assertEqual([entry["stream_id"] for entry in entries], [1, 2, 3, 4])

    def test_sort_selector_emits_choice_and_keeps_favorites_filter(self):
        changed = []
        self.browser.sorting_changed.connect(changed.append)
        self.browser._set_kind("Favorites")
        self.browser.sort_selector.setCurrentIndex(1)
        self.assertEqual(changed, ["a_z"])
        self.assertEqual(len(self.browser.canvas._rows[0]["items"]), 1)

    def test_date_sorting_uses_provider_timestamps(self):
        self.browser.set_catalog(
            {"Movies": [{"category_id": "1", "category_name": "Action"}]},
            {"Movies": [
                {"stream_id": 1, "category_id": "1", "name": "Older", "added": "100"},
                {"stream_id": 2, "category_id": "1", "name": "Newer", "last_modified": "200"},
                {"stream_id": 3, "category_id": "1", "name": "Unknown", "added": "invalid"},
            ]},
        )
        self.browser.set_sort_mode("newest")
        self.assertEqual([item[0]["stream_id"] for item in self.browser.canvas._rows[0]["items"]], [2, 1, 3])
        self.browser.set_sort_mode("oldest")
        self.assertEqual([item[0]["stream_id"] for item in self.browser.canvas._rows[0]["items"]], [3, 1, 2])

    def test_clicking_a_card_opens_the_original_catalog_entry(self):
        selected = []
        self.browser.entry_selected.connect(lambda kind, entry: selected.append((kind, entry)))
        QTest.mouseClick(self.browser.canvas.viewport(), Qt.LeftButton, pos=QPoint(30, 50))
        self.assertEqual(selected[0][0], "Movies")
        self.assertEqual(selected[0][1]["stream_id"], 1)

    def test_watch_and_download_indicators_follow_history_and_folder_scan(self):
        canvas = self.browser.canvas
        canvas.set_indicators(
            [{"type": "Movies", "stream_id": "1", "position_ms": 50, "duration_ms": 100},
             {"type": "Series", "series_id": "3", "position_ms": 30, "duration_ms": 100}],
            {"tagged": {download_tag("movie", "1", "https://provider.test"): "movie.mp4"},
             "episodes": [("first show", "S1 E1 - Pilot", "episode.mp4")]},
            "https://provider.test",
        )
        movie = canvas._rows[0]["items"][0][0]
        series = canvas._rows[1]["items"][0][0]
        self.assertEqual((50, True), canvas._indicators("Movies", movie))
        self.assertEqual((30, True), canvas._indicators("Series", series))
        canvas.viewport().update()
        image = canvas.viewport().grab().toImage()
        self.assertEqual("#e50914", image.pixelColor(30, 38 + 204 - 2).name())
        self.assertEqual("#2e7d32", image.pixelColor(20 + 136 - 26, 38 + 6).name())

    def test_keyboard_open_retains_the_visible_row_for_playback(self):
        selected = []
        self.browser.entry_selected.connect(lambda kind, entry: selected.append((kind, entry)))
        QTest.keyClick(self.browser.canvas, Qt.Key_Return)
        kind, entry = selected[0]
        self.assertEqual(
            [item["stream_id"] for item in self.browser.selected_row_entries(kind, entry)],
            [1, 2],
        )

    def test_recent_live_row_preserves_order_search_and_playback_selection(self):
        entries = [
            {"stream_id": 1, "category_id": "1", "name": "Zulu"},
            {"stream_id": 2, "category_id": "1", "name": "Alpha"},
        ]
        self.browser.set_catalog(
            {"LIVE": [{"category_id": "1", "category_name": "Channels"}]},
            {"LIVE": entries},
        )
        self.browser.set_recent(entries)
        self.browser.set_sort_mode("a_z")
        rows = self.browser.canvas._rows
        self.assertEqual([row["name"] for row in rows], ["Recently Watched", "Channels"])
        self.assertEqual([item[0]["stream_id"] for item in rows[0]["items"]], [1, 2])
        selected = []
        self.browser.entry_selected.connect(lambda kind, entry: selected.append((kind, entry)))
        QTest.mouseClick(self.browser.canvas.viewport(), Qt.LeftButton, pos=QPoint(30, 50))
        kind, entry = selected[0]
        self.assertIs(entry, entries[0])
        self.assertEqual(self.browser.selected_row_entries(kind, entry), entries)
        self.browser.search.setText("alpha")
        QTest.qWait(250)
        self.assertEqual([item[0]["stream_id"] for item in self.browser.canvas._rows[0]["items"]], [2])
        self.browser._set_kind("Live TV")
        self.assertNotIn("Recently Watched", [row["name"] for row in self.browser.canvas._rows])

    def test_live_programme_label_is_painted_beneath_channel(self):
        entry = {"stream_id": 1, "category_id": "1", "name": "Channel"}
        self.browser.set_catalog(
            {"LIVE": [{"category_id": "1", "category_name": "Channels"}]},
            {"LIVE": [entry]},
        )
        canvas = self.browser.canvas
        painter = Mock()
        painter.fontMetrics.return_value.elidedText.side_effect = lambda text, *_: text
        painter.fontMetrics.return_value.height.return_value = 20
        canvas._paint_card(painter, canvas._rows[0], 0, 0, 20, 38)
        self.assertNotIn("Evening news", [call.args[-1] for call in painter.drawText.call_args_list])
        painter.reset_mock()
        canvas.set_programmes({"1": "Evening news"})
        canvas._paint_card(painter, canvas._rows[0], 0, 0, 20, 38)
        calls = {call.args[-1]: call.args[0] for call in painter.drawText.call_args_list}
        self.assertGreater(calls["Evening news"].y(), calls["Channel"].y())

    def test_programme_requests_cover_only_visible_live_grid_cards(self):
        entries = [{"stream_id": index, "category_id": "1", "name": str(index)}
                   for index in range(10000)]
        canvas = self.browser.canvas
        visible = []
        canvas.visible_live_changed.connect(visible.append)
        self.browser.set_catalog(
            {"LIVE": [{"category_id": "1", "category_name": "Channels"}]},
            {"LIVE": entries},
        )
        self.browser.category.setCurrentIndex(1)
        QTest.qWait(350)
        first = {entry["stream_id"] for entry in visible[-1]}
        self.assertTrue(first)
        self.assertLess(len(first), 30)
        canvas.verticalScrollBar().setValue(canvas.verticalScrollBar().maximum())
        QTest.qWait(350)
        last = {entry["stream_id"] for entry in visible[-1]}
        self.assertTrue(last)
        self.assertLess(len(last), 30)
        self.assertTrue(first.isdisjoint(last))
        self.assertIn(9999, last)

    def test_recent_live_row_uses_active_visible_catalog_and_limits_history(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
             patch.object(IPTVPlayerApp, "load_default_theme"), \
             patch.object(IPTVPlayerApp, "_prewarm_embedded_player"):
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            window.active_account_id = "account-a"
            window.parental.create_pin("1357")
            window.parental.set_categories("account-a", "LIVE", {"2"})
            entries = [{"stream_id": index, "category_id": "1", "name": f"Channel {index}"}
                       for index in range(1, 26)]
            entries += [{"stream_id": 90, "category_id": "2", "name": "Protected"},
                        {"stream_id": 91, "category_id": "3", "name": "Hidden"}]
            categories = {"LIVE": [{"category_id": str(index), "category_name": str(index)}
                                   for index in range(1, 4)], "Movies": [], "Series": []}
            window.hidden_category_ids["LIVE"].add("3")
            window.process_data({}, categories, {"LIVE": entries, "Movies": [], "Series": []})
            window._lock_parental()
            history = [
                {"type": "LIVE", "stream_id": 90},
                {"type": "LIVE", "stream_id": 91},
                {"type": "LIVE", "stream_id": 999},
                {"type": "LIVE", "stream_id": 1, "account_id": "other-account"},
            ] + [{"type": "LIVE", "stream_id": index} for index in range(25, 0, -1)]
            history.insert(5, {"type": "LIVE", "stream_id": 25})
            window._refresh_continue_watching(history)
            row = window.browse_catalog._recent[0]
            self.assertEqual([item[0]["stream_id"] for item in row["items"]],
                             list(range(25, 5, -1)))
            window.browse_catalog.canvas._selected = (0, 0)
            with patch.object(window, "_history_entry_url", return_value="local-stream"), \
                 patch.object(window, "play_item") as play:
                window._open_browse_entry("LIVE", row["items"][0][0])
            self.assertEqual(play.call_args.args[1], "Channel 25")
            self.assertEqual(play.call_args.args[2]["stream_id"], "25")
            window._reset_provider_view_state()
            self.assertFalse(window.browse_catalog._recent)

    def test_row_heading_opens_category_and_arrows_still_scroll(self):
        entries = [{"stream_id": index, "category_id": "1", "name": str(index)}
                   for index in range(50)]
        self.browser.set_catalog(
            {"Movies": [{"category_id": "1", "category_name": "Action"}]},
            {"Movies": entries},
        )
        canvas = self.browser.canvas
        QTest.mouseClick(canvas.viewport(), Qt.LeftButton,
                         pos=QPoint(canvas.viewport().width() - 30, 15))
        self.assertGreater(canvas._offsets[0], 0)
        QTest.mouseClick(self.browser.canvas.viewport(), Qt.LeftButton, pos=QPoint(30, 15))
        self.assertTrue(canvas._grid)
        self.assertEqual(len(canvas._rows[0]["items"]), 50)
        self.assertGreater(canvas.verticalScrollBar().maximum(), 0)
        self.browser.back_button.click()
        self.assertFalse(canvas._grid)

    def test_large_catalog_only_exposes_viewport_rows_to_painter(self):
        categories = [{"category_id": str(index), "category_name": str(index)}
                      for index in range(500)]
        entries = [{"stream_id": index, "category_id": str(index // 20),
                    "name": str(index)} for index in range(10000)]
        self.browser.set_catalog({"Movies": categories}, {"Movies": entries})
        canvas = self.browser.canvas
        self.assertEqual(len(canvas._rows), 500)
        self.assertLessEqual(len(canvas._visible_row_numbers()), 4)
        self.assertLessEqual(canvas._visible_card_count(canvas._rows[0]), 8)

    def test_large_category_grid_paints_only_visible_cards(self):
        entries = [{"stream_id": index, "category_id": "1", "name": str(index)}
                   for index in range(10000)]
        self.browser.set_catalog(
            {"Movies": [{"category_id": "1", "category_name": "Action"}]},
            {"Movies": entries},
        )
        self.browser.category.setCurrentIndex(1)
        self.browser.set_sort_mode("a_z")
        canvas = self.browser.canvas
        self.assertEqual(
            [item[0]["stream_id"] for item in canvas._rows[0]["items"][:3]],
            [0, 1, 10],
        )
        canvas.verticalScrollBar().setValue(canvas.verticalScrollBar().maximum())
        with patch.object(self.cache, "image", wraps=self.cache.image) as image:
            canvas.viewport().grab()
        self.assertLess(image.call_count, 50)
        self.assertGreater(image.call_count, 0)
        self.assertEqual(canvas._hit_test(QPoint(30, canvas.viewport().height() - 60))[0],
                         "card")

    def test_browse_card_opens_movie_and_series_details(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
             patch.object(IPTVPlayerApp, "load_default_theme"), \
             patch.object(IPTVPlayerApp, "_prewarm_embedded_player"), \
             patch.object(IPTVPlayerApp, "fetch_vod_info") as fetch:
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            categories = {"LIVE": [], "Movies": [
                {"category_id": "1", "category_name": "Action"},
                {"category_id": "2", "category_name": "Drama"}], "Series": [
                {"category_id": "3", "category_name": "Shows"}]}
            entries = {"LIVE": [], "Movies": [
                {"stream_id": 1, "category_id": "1", "name": "Film",
                 "stream_type": "movie", "url": "https://example.test/1.mp4",
                 "plot": "Catalog description"},
                {"stream_id": 2, "category_id": "2", "name": "Drama",
                 "stream_type": "movie", "url": "https://example.test/2.mp4"}],
                       "Series": [{"series_id": 3, "category_id": "3",
                                   "name": "Show", "stream_type": "series",
                                   "actors": "Catalog Actor"}]}
            window.process_data({}, categories, entries)
            window.tab_widget.setCurrentWidget(window.browse_tab)
            window.show()
            self.app.processEvents()
            self.assertTrue(window.tab_widget.tabBar().isHidden())
            QTest.mouseClick(window.browse_catalog.canvas.viewport(), Qt.LeftButton,
                             pos=QPoint(30, 15))
            self.assertIs(window.tab_widget.currentWidget(), window.browse_tab)
            self.assertTrue(window.browse_catalog.canvas._grid)
            fetch.assert_not_called()
            window.navigation_actions["Settings"].trigger()
            self.assertIs(window.tab_widget.currentWidget(), window.settings_tab)
            window.navigation_buttons["Browse"].click()
            self.assertIs(window.tab_widget.currentWidget(), window.browse_tab)
            QTest.mouseClick(window.browse_catalog.canvas.viewport(), Qt.LeftButton,
                             pos=QPoint(30, 50))
            self.assertIs(window.tab_widget.currentWidget(), window.browse_tab)
            movie_dialog = window._browse_details
            self.assertEqual(movie_dialog.kind, "Movies")
            self.assertEqual(window.movies_info_box.name.text(), "Film")
            self.assertEqual(window.category_list_movies.currentItem().data(Qt.UserRole)["category_id"], "1")
            self.assertEqual(window.streaming_list_movies.count(), 1)
            fetch.assert_called_once()
            with patch.object(window, "fetch_image"):
                window.process_vod_info({"cast": "Actor One"}, {})
            self.assertEqual(window.movies_info_box.cast.text(), "Cast: Actor One")
            self.assertEqual(window.movies_info_box.description.text(), "Catalog description")
            self.assertEqual(movie_dialog.cast.text(), "Actors: Actor One")
            self.assertEqual(movie_dialog.description.text(), "Catalog description")
            self.assertEqual(movie_dialog.description.textFormat(), Qt.PlainText)
            movie_dialog.set_history([{"key": "Movies:1", "position_ms": 60000,
                                       "duration_ms": 240000}])
            self.assertEqual(movie_dialog.progress.text(), "Stopped at 1:00 of 4:00 (25%)")
            with patch.object(window, "_favorite_reordering_enabled", return_value=True):
                window._update_favorite_reordering("Movies")
                self.assertEqual(window.streaming_list_movies.viewMode(), QListView.ListMode)
                self.assertEqual(window.streaming_list_movies.dragDropMode(), QAbstractItemView.InternalMove)
            with patch.object(window, "_favorite_reordering_enabled", return_value=False):
                window._update_favorite_reordering("Movies")
                self.assertEqual(window.streaming_list_movies.viewMode(), QListView.IconMode)
            with patch.object(window, "fetch_series_info"), patch.object(window, "fetch_image"):
                window._open_browse_entry("Series", entries["Series"][0])
                window.process_series_info(
                    {"info": {"description": "Series plot"},
                     "episodes": {"1": [{"id": 31, "title": "Pilot",
                                            "container_extension": "mp4"}]}}, False
                )
            series_dialog = window._browse_details
            self.assertIs(window.tab_widget.currentWidget(), window.browse_tab)
            self.assertEqual(series_dialog.season.currentText(), "Season 1 (1)")
            self.assertEqual(series_dialog.episodes.item(0).text(), "Pilot")
            self.assertEqual(window.series_info_box.name.text(), "Show")
            self.assertEqual(window.series_info_box.cast.text(), "Cast: Catalog Actor")
            self.assertEqual(window.series_info_box.description.text(), "Series plot")
            self.assertEqual(series_dialog.description.text(), "Series plot")
            window.close()

    def test_series_detail_playback_builds_episode_queue(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
             patch.object(IPTVPlayerApp, "load_default_theme"), \
             patch.object(IPTVPlayerApp, "_prewarm_embedded_player"), \
             patch.object(IPTVPlayerApp, "fetch_series_info"):
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            entry = {"series_id": 3, "category_id": "3", "name": "Show",
                     "stream_type": "series"}
            window.process_data({}, {"LIVE": [], "Movies": [], "Series": [
                {"category_id": "3", "category_name": "Shows"}]},
                {"LIVE": [], "Movies": [], "Series": [entry]})
            window.tab_widget.setCurrentWidget(window.browse_tab)
            window._open_browse_entry("Series", entry)
            dialog = window._browse_details
            dialog.show_series({}, {"1": [
                {"id": 31, "title": "Pilot", "container_extension": "mp4"},
                {"id": 32, "title": "Second", "container_extension": "mp4"},
            ]})
            queues = []
            with patch.object(window, "_episode_download_url", side_effect=lambda e: f"local-{e['id']}"), \
                 patch.object(window, "play_item", side_effect=lambda url, title, history: queues.append(
                     (url, title, history, window._collect_visible_playlist(url, history)))):
                dialog.episodes.setCurrentRow(1)
                QTest.keyClick(dialog.episodes, Qt.Key_Return)
            self.assertEqual(queues[0][0:2], ("local-32", "Second"))
            playlist, index, _ = queues[0][3]
            self.assertEqual(index, 1)
            self.assertEqual([item["name"] for item in playlist], ["Pilot", "Second"])
            self.assertEqual(playlist[1]["history"]["series_id"], "3")
            self.assertIsNone(window._browse_playback_queue)
            with patch.object(window, "favorite_button_pressed") as favorite, \
                 patch.object(window, "_refresh_browse_catalog"):
                dialog.favorite.click()
            favorite.assert_called_once_with("Series", window.info_boxes["Series"])
            with patch("IPTVPlayer.QMessageBox.question", return_value=QMessageBox.Yes), \
                 patch.object(window, "_export_download_links") as download:
                window._download_browse_detail(dialog, "1")
            self.assertEqual(download.call_args.args[0], "season")
            self.assertEqual(len(download.call_args.args[2]["episodes"]), 2)
            with patch.object(window, "_export_download_links") as download:
                dialog.episode_download_requested.emit({"id": 31, "title": "Pilot"}, "1")
            self.assertEqual(download.call_args.args[0], "episode")
            self.assertEqual(download.call_args.args[2]["_download_series_title"], "Show")

            # The Series list follows the episode being watched; the dialog still works.
            window.streaming_list_widgets["Series"].clear()
            window.series_navigation_level = 2
            window.current_series_entry = entry
            with patch.object(window, "_export_download_links") as download, \
                 patch.object(window, "favorite_button_pressed") as favorite, \
                 patch.object(window, "_refresh_browse_catalog"):
                dialog.episode_download_requested.emit({"id": 31, "title": "Pilot"}, "1")
                dialog.favorite.click()
            self.assertEqual(download.call_args.args[0], "episode")
            favorite.assert_called_once()
            window.active_account_id = "other-account"
            with patch.object(window, "_export_download_links") as download:
                dialog.episode_download_requested.emit({"id": 31, "title": "Pilot"}, "1")
            download.assert_not_called()

    def test_continue_watching_keeps_one_card_per_series_and_targets_next_episode(self):
        def seen(key, position, series_id="", finale=False):
            return {"key": key, "type": "Series" if series_id else "Movies",
                    "series_id": series_id, "finale": finale,
                    "position_ms": position, "duration_ms": 600000}

        history = [
            seen("Series:12", 0, "a"), seen("Series:11", 100000, "a"),
            seen("Series:22", 600000, "done", finale=True), seen("Series:21", 100000, "done"),
            seen("Movies:1", 600000), seen("Movies:2", 100000),
        ]
        self.assertEqual([item["key"] for item in continue_entries(history)],
                         ["Series:12", "Movies:2"])

        episodes = [("1", {"id": 21}), ("2", {"id": 22})]
        self.assertEqual(continue_target(episodes, [seen("Series:21", 100000, "done")]), (0, 0))
        self.assertEqual(continue_target(episodes, [seen("Series:21", 600000, "done")]), (0, 1))
        self.assertEqual(continue_target(episodes, history), (1, None))
        self.assertEqual(continue_target(episodes, []), (None, None))

    def test_continue_card_opens_episode_list_and_resumes_the_series(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
             patch.object(IPTVPlayerApp, "load_default_theme"), \
             patch.object(IPTVPlayerApp, "_prewarm_embedded_player"), \
             patch.object(IPTVPlayerApp, "fetch_series_info"):
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            window.history_file = os.path.join(directory, "history.json")
            record_history(window.history_file, {
                "key": "Series:32", "type": "Series", "stream_id": "32",
                "title": "Show - S02E01", "series_id": "3", "season": "2",
                "position_ms": 100000, "duration_ms": 600000,
            }, 50)
            entry = {"series_id": 3, "category_id": "3", "name": "Show",
                     "stream_type": "series"}
            window.process_data({}, {"LIVE": [], "Movies": [], "Series": [
                {"category_id": "3", "category_name": "Shows"}]},
                {"LIVE": [], "Movies": [], "Series": [entry]})
            row = window.browse_catalog.canvas._rows[0]
            self.assertEqual(row["name"], "Continue Watching · Series")
            card = row["items"][0][0]
            self.assertEqual(card["name"], "S2 E1 - Show")

            window._open_browse_entry("Series", card)
            dialog = window._browse_details
            dialog.show_series({}, {
                "1": [{"id": 31, "title": "Pilot", "episode_num": 1}],
                "2": [{"id": 32, "title": "Return", "episode_num": 1},
                      {"id": 33, "title": "End", "episode_num": 2}],
            })
            self.assertEqual(dialog.season.currentData(), "2")
            self.assertEqual(dialog.episodes.currentItem().text(), "Return")
            self.assertEqual(dialog.continue_button.text(), "▶ Continue S2 E1")

            queued = []
            with patch.object(window, "_episode_download_url",
                              side_effect=lambda e: f"local-{e['id']}"), \
                 patch.object(window, "play_item",
                              side_effect=lambda url, title, history, resume=False: queued.append(
                                  (url, history, resume,
                                   window._collect_visible_playlist(url, history)))):
                dialog.continue_button.click()
            url, history, resume, (playlist, index, _title) = queued[0]
            self.assertEqual((url, resume, index), ("local-32", True, 1))
            self.assertEqual([item["name"] for item in playlist], ["Pilot", "Return", "End"])
            self.assertEqual([item["history"]["finale"] for item in playlist],
                             [False, False, True])
            self.assertEqual([item["history"]["provider_category_id"] for item in playlist],
                             ["3", "3", "3"])

            window._remove_continue_watching(card)
            self.assertNotIn("Continue", window.browse_catalog.canvas._rows[0]["name"])
            self.assertTrue(dialog.continue_button.isHidden())

    def test_details_progress_handles_completed_and_unknown_duration(self):
        self.assertEqual(_progress_text({"position_ms": 95000, "duration_ms": 100000}),
                         "Watched")
        self.assertEqual(_progress_text({"position_ms": 65000}), "Stopped at 1:05")
        self.assertEqual(_progress_text({"position_ms": "invalid"}), "")

    def test_details_respect_light_and_dark_themes(self):
        for dark, expected in ((False, "#181818"), (True, "#ffffff")):
            dialog = BrowseDetailsDialog("Movies", {"name": "Film"}, self.cache, dark=dark)
            dialog.show()
            self.app.processEvents()
            self.assertEqual(dialog.title.palette().color(QPalette.WindowText).name(), expected)
            dialog.close()

    def test_movie_details_preserve_the_browse_row_playlist(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
             patch.object(IPTVPlayerApp, "load_default_theme"), \
             patch.object(IPTVPlayerApp, "_prewarm_embedded_player"), \
             patch.object(IPTVPlayerApp, "fetch_vod_info"):
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            movies = [
                {"stream_id": 1, "category_id": "1", "name": "First",
                 "stream_type": "movie", "url": "local-1"},
                {"stream_id": 2, "category_id": "1", "name": "Second",
                 "stream_type": "movie", "url": "local-2"},
            ]
            window.process_data({}, {"LIVE": [], "Movies": [
                {"category_id": "1", "category_name": "Action"}], "Series": []},
                {"LIVE": [], "Movies": movies, "Series": []})
            window.tab_widget.setCurrentWidget(window.browse_tab)
            canvas = window.browse_catalog.canvas
            canvas._selected = (0, 1)
            canvas._offsets[0] = 1
            entry = canvas._rows[0]["items"][1][0]
            window._open_browse_entry("Movies", entry)
            self.assertEqual(canvas._selected, (0, 1))
            self.assertEqual(canvas._offsets[0], 1)
            self.assertFalse(window._browse_details.isModal())
            queues = []
            with patch.object(window, "play_item", side_effect=lambda url, title, history: queues.append(
                    window._collect_visible_playlist(url, history))):
                window._browse_details.play_button.click()
            playlist, index, title = queues[0]
            self.assertEqual([item["name"] for item in playlist], ["First", "Second"])
            self.assertEqual((index, title), (1, "Second"))

    def test_live_card_plays_selected_channel_with_its_row(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
             patch.object(IPTVPlayerApp, "load_default_theme"), \
             patch.object(IPTVPlayerApp, "_prewarm_embedded_player"):
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            channels = [
                {"stream_id": 1, "category_id": "1", "name": "First",
                 "stream_type": "live", "url": "local-1"},
                {"stream_id": 2, "category_id": "1", "name": "Second",
                 "stream_type": "live", "url": "local-2"},
            ]
            window.process_data({}, {"LIVE": [
                {"category_id": "1", "category_name": "News"}], "Movies": [], "Series": []},
                {"LIVE": channels, "Movies": [], "Series": []})
            window.tab_widget.setCurrentWidget(window.browse_tab)
            canvas = window.browse_catalog.canvas
            canvas._selected = (0, 1)
            entry = canvas._rows[0]["items"][1][0]
            queues = []
            with patch.object(window, "play_item", side_effect=lambda url, title, history: queues.append(
                    window._collect_visible_playlist(url, history))):
                window._open_browse_entry("LIVE", entry)
            playlist, index, title = queues[0]
            self.assertEqual([item["name"] for item in playlist], ["First", "Second"])
            self.assertEqual((index, title), (1, "Second"))
            self.assertEqual(playlist[1]["history"]["source_category_name"], "News")
            self.assertIs(window.tab_widget.currentWidget(), window.browse_tab)

    def test_details_show_error_when_episode_data_is_invalid(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
             patch.object(IPTVPlayerApp, "load_default_theme"), \
             patch.object(IPTVPlayerApp, "_prewarm_embedded_player"), \
             patch.object(IPTVPlayerApp, "fetch_series_info"):
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            entry = {"series_id": 3, "category_id": "3", "name": "Show",
                     "stream_type": "series"}
            window.process_data({}, {"LIVE": [], "Movies": [], "Series": [
                {"category_id": "3", "category_name": "Shows"}]},
                {"LIVE": [], "Movies": [], "Series": [entry]})
            window._open_browse_entry("Series", entry)
            window.process_series_info({"episodes": {"1": "invalid"}}, False)
            self.assertEqual(window._browse_details.description.text(),
                             "Could not load details. Try again.")

    def test_navigation_respects_hidden_pages_and_keeps_settings_accessible(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
             patch.object(IPTVPlayerApp, "load_default_theme"):
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            window.tab_visibility["History"] = False
            window.tab_visibility["Info"] = False
            window._apply_content_visibility()
            self.assertFalse(window.navigation_actions["History"].isVisible())
            self.assertFalse(window.navigation_actions["Info"].isVisible())
            self.assertTrue(window.navigation_actions["Settings"].isVisible())
            window.content_enabled = {"LIVE": False, "Movies": False, "Series": False}
            window._apply_content_visibility()
            self.assertFalse(window.navigation_buttons["Browse"].isEnabled())
            self.assertTrue(window.navigation_actions["Settings"].isVisible())
            window.navigation_actions["Settings"].trigger()
            self.assertIs(window.tab_widget.currentWidget(), window.settings_tab)
            window.close()

    def test_sort_choice_is_restored_per_account_and_reports_save_errors(self):
        from IPTVPlayer import IPTVPlayerApp
        from iptv_player.storage.provider_preferences import load_provider_preferences

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
             patch.object(IPTVPlayerApp, "load_default_theme"):
            window = IPTVPlayerApp()
            self.addCleanup(window.close)
            first = os.path.join(directory, "first.json")
            second = os.path.join(directory, "second.json")
            window.provider_preferences_file = first
            window.browse_catalog.sort_selector.setCurrentIndex(3)
            self.assertEqual(load_provider_preferences(first)["browse_sort"], "rating_desc")
            window.provider_preferences_file = second
            window._load_account_sort_preferences()
            self.assertEqual(window.browse_catalog.sort_selector.currentData(), "disabled")
            window.browse_catalog.sort_selector.setCurrentIndex(1)
            window.provider_preferences_file = first
            window._load_account_sort_preferences()
            self.assertEqual(window.browse_catalog.sort_selector.currentData(), "rating_desc")
            with patch("IPTVPlayer.save_browse_sort_preference", side_effect=OSError("disk full")), \
                 patch("IPTVPlayer.QMessageBox.warning") as warning:
                window.browse_catalog.sort_selector.setCurrentIndex(2)
                warning.assert_called_once()
            self.assertEqual(load_provider_preferences(first)["browse_sort"], "rating_desc")
            window.close()


if __name__ == "__main__":
    unittest.main()
