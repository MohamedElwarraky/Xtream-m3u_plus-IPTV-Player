import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QListView, QAbstractItemView

from iptv_player.ui.browse_catalog import BrowseCatalog
from iptv_player.ui.poster_catalog import PosterCache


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

    def test_clicking_a_card_opens_the_original_catalog_entry(self):
        selected = []
        self.browser.entry_selected.connect(lambda kind, entry: selected.append((kind, entry)))
        QTest.mouseClick(self.browser.canvas.viewport(), Qt.LeftButton, pos=QPoint(30, 50))
        self.assertEqual(selected[0][0], "Movies")
        self.assertEqual(selected[0][1]["stream_id"], 1)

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

    def test_browse_card_opens_existing_movie_details_in_main_window(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"), \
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
            self.assertIs(window.tab_widget.currentWidget(), window.movies_tab)
            self.assertEqual(window.movies_info_box.name.text(), "Film")
            self.assertEqual(window.category_list_movies.currentItem().data(Qt.UserRole)["category_id"], "1")
            self.assertEqual(window.streaming_list_movies.count(), 1)
            fetch.assert_called_once()
            with patch.object(window, "fetch_image"):
                window.process_vod_info({"cast": "Actor One"}, {})
            self.assertEqual(window.movies_info_box.cast.text(), "Cast: Actor One")
            self.assertEqual(window.movies_info_box.description.text(), "Catalog description")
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
                     "episodes": {"1": [{"id": 31}]}}, False
                )
            self.assertEqual(window.series_info_box.name.text(), "Show")
            self.assertEqual(window.series_info_box.cast.text(), "Cast: Catalog Actor")
            self.assertEqual(window.series_info_box.description.text(), "Series plot")
            window.close()

    def test_navigation_respects_hidden_pages_and_keeps_settings_accessible(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory, \
             patch("IPTVPlayer.writable_data_directory", return_value=directory), \
             patch.object(IPTVPlayerApp, "load_default_auto_update"), \
             patch.object(IPTVPlayerApp, "load_startup_credentials"):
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
             patch.object(IPTVPlayerApp, "load_startup_credentials"):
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
