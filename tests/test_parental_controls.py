import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from iptv_player.storage.parental import ParentalCatalog, ParentalControls, ParentalSettingsError


class ParentalControlsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.filename = Path(temporary.name) / "parental.json"
        self.controls = ParentalControls(self.filename)

    def test_device_local_pin_and_category_policy_survive_restart_locked(self):
        self.controls.create_pin("1357")
        self.controls.set_categories("account-a", "Movies", {"10"})
        self.controls.lock()
        self.assertTrue(self.controls.requires_pin("account-a", "Movies", "10", verified=True))
        self.assertFalse(self.controls.requires_pin("account-a", "Movies", "11", verified=True))
        self.assertFalse(self.controls.requires_pin("account-b", "Movies", "10", verified=True))
        for account, kind, category, verified in (
            ("account-a", "Movies", None, True),
            ("account-a", "Movies", "11", False),
            ("", "Movies", "11", True),
            ("account-a", "unknown", "11", True),
            ("account-a", [], "11", True),
        ):
            self.assertTrue(self.controls.requires_pin(account, kind, category, verified=verified))
        reopened = ParentalControls(self.filename)
        self.assertTrue(reopened.requires_pin("account-a", "Movies", "10", verified=True))
        self.assertFalse(reopened.unlock("2468"))
        self.assertTrue(reopened.unlock("1357"))
        self.assertFalse(reopened.requires_pin("account-a", "Movies", None, verified=False))
        self.assertNotIn("1357", self.filename.read_text(encoding="utf-8"))

    def test_changes_require_unlock_and_pin_change_requires_old_pin(self):
        self.controls.create_pin("1357")
        with self.assertRaises(ParentalSettingsError):
            self.controls.create_pin("2468")
        self.controls.lock()
        with self.assertRaises(ParentalSettingsError):
            self.controls.set_categories("account-a", "Series", {"3"})
        with self.assertRaises(ParentalSettingsError):
            self.controls.change_pin("2468", "9876")
        self.controls.change_pin("1357", "9876")
        self.controls.lock()
        self.assertFalse(self.controls.unlock("1357"))
        self.assertTrue(self.controls.unlock("9876"))

    def test_reading_protected_categories_requires_unlock_and_returns_a_copy(self):
        self.controls.create_pin("1357")
        self.controls.set_categories("account-a", "Movies", {"10"})
        categories = self.controls.categories("account-a", "Movies")
        categories.add("11")
        self.assertEqual(self.controls.categories("account-a", "Movies"), {"10"})
        self.assertEqual(self.controls.categories("account-b", "Movies"), set())
        self.controls.lock()
        with self.assertRaises(ParentalSettingsError):
            self.controls.categories("account-a", "Movies")
        self.assertFalse(self.controls.unlocked)

    def test_malformed_settings_fail_closed(self):
        for contents in ("{", "{}", json.dumps({"version": 1, "categories": {}})):
            self.filename.write_text(contents, encoding="utf-8")
            with self.assertRaises(ParentalSettingsError):
                ParentalControls(self.filename)

    def test_failed_write_does_not_change_live_policy(self):
        self.controls.create_pin("1357")
        with patch("iptv_player.storage.parental.write_json_file", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.controls.set_categories("account-a", "Movies", {"10"})
        self.controls.lock()
        self.assertFalse(self.controls.requires_pin("account-a", "Movies", "10", verified=True))

    def test_rejects_invalid_pin_and_categories(self):
        for pin in ("123", "123456789", "12a4", "١٢٣٤"):
            with self.assertRaises(ValueError):
                self.controls.create_pin(pin)
        self.controls.create_pin("1357")
        for account, kind, categories in (("", "Movies", {"1"}), ("a", "Invalid", {"1"}),
                                          ("a", "Movies", {""})):
            with self.assertRaises(ValueError):
                self.controls.set_categories(account, kind, categories)


class ParentalCatalogTests(unittest.TestCase):
    def test_only_current_unambiguous_catalog_membership_is_trusted(self):
        catalog = ParentalCatalog(
            "account-a",
            {"Movies": [{"category_id": "10"}, {"category_id": "11"}],
             "Series": [{"category_id": "20"}]},
            {"Movies": [
                {"stream_id": 1, "category_id": "10"},
                {"stream_id": 2, "category_id": "10"},
                {"stream_id": 2, "category_id": "11"},
                {"stream_id": 2, "category_id": "10"},
                {"stream_id": 3, "category_id": "deleted"},
            ], "Series": [{"series_id": 5, "category_id": "20"}]},
        )
        self.assertEqual(catalog.category_for(
            "account-a", "Movies", {"stream_id": 1, "provider_category_id": "11"}), "10")
        self.assertEqual(catalog.category_for(
            "account-a", "Series", {"series_id": 5, "stream_id": 99}), "20")
        self.assertTrue(catalog.contains_category("account-a", "Movies", "10"))
        self.assertFalse(catalog.contains_category("account-a", "Movies", "deleted"))
        self.assertFalse(catalog.contains_category("account-b", "Movies", "10"))
        for account, kind, entry in (
            ("account-b", "Movies", {"stream_id": 1}),
            ("account-a", "Movies", {"stream_id": 1, "account_id": "account-b"}),
            ("account-a", "Movies", {"stream_id": 2}),
            ("account-a", "Movies", {"stream_id": 3}),
            ("account-a", "Movies", {"stream_id": 4, "provider_category_id": "10"}),
            ("account-a", "Series", {"stream_id": 99}),
            ("account-a", [], {"stream_id": 1}),
        ):
            self.assertIsNone(catalog.category_for(account, kind, entry))


class DesktopParentalIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_locked_views_and_player_queue_exclude_protected_and_unknown_items(self):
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
            window.parental.set_categories("account-a", "Movies", {"2"})
            categories = {"LIVE": [], "Series": [], "Movies": [
                {"category_id": "1", "category_name": "Family"},
                {"category_id": "2", "category_name": "Protected"}]}
            movies = [
                {"stream_id": 1, "category_id": "1", "name": "Allowed",
                 "stream_type": "movie", "url": "https://example.test/1"},
                {"stream_id": 2, "category_id": "2", "name": "Restricted",
                 "stream_type": "movie", "url": "https://example.test/2"},
            ]
            window.process_data({}, categories, {"LIVE": [], "Series": [], "Movies": movies})
            window._lock_parental()
            self.assertTrue(window._parental_category_requires("Movies", "deleted"))
            self.assertEqual(
                [item["category_id"] for item in window._visible_categories("Movies")], ["1"]
            )
            with patch.object(window, "_favorites_in_user_order", return_value=movies):
                self.assertEqual(
                    [item["stream_id"] for item in window._raw_entries_for_category(
                        "Movies", window.fav_categories_text)], [1]
                )
            with patch.object(window, "_custom_category_entries", return_value=movies):
                self.assertEqual(
                    [item["stream_id"] for item in window._raw_entries_for_category(
                        "Movies", "Custom", "custom:test")], [1]
                )
            self.assertEqual(
                [item[0]["stream_id"] for group in window.browse_catalog._groups
                 for item in group["items"]], [1]
            )
            history = [
                {"type": "Movies", "stream_id": 1, "key": "Movies:1", "title": "Allowed"},
                {"type": "Movies", "stream_id": 2, "key": "Movies:2", "title": "Restricted"},
                {"type": "Movies", "stream_id": 3, "key": "Movies:3", "title": "Unknown"},
            ]
            window.history_file = "unused-test-history"
            with patch("IPTVPlayer.load_history", return_value=history):
                window.refresh_history_tab()
            self.assertEqual(window.history_widgets["Movies"].topLevelItemCount(), 1)

            playlist = [{"url": str(i), "history": entry} for i, entry in enumerate(history)]
            allowed, selected = window._parental_playlist(playlist, 0, "0", "Allowed", history[0])
            self.assertEqual([item["url"] for item in allowed], ["0"])
            self.assertEqual(selected, 0)
            with patch.object(window, "_parental_unlock", return_value=False) as unlock, \
                 patch.object(window, "_process_embedded_player_events") as events:
                window.play_item("unused", "Restricted", history[1])
                unlock.assert_called_once()
                events.assert_not_called()
            with patch.object(window, "_parental_unlock", return_value=False), \
                 patch.object(window, "_start_download_scan") as scan:
                window._show_downloads()
                scan.assert_not_called()
                window._export_download_requests([], "Export", "copy")
                self.assertIsNone(window._download_export_batch)
            self.assertTrue(window.parental.unlock("1357"))
            window._refresh_parental_views()
            self.assertEqual(len(window._visible_categories("Movies")), 2)
            window.history_file = ""
            window.close()

    def test_damaged_settings_lock_content_instead_of_disabling_policy(self):
        from IPTVPlayer import IPTVPlayerApp

        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "parental.json").write_text("{", encoding="utf-8")
            with patch("IPTVPlayer.writable_data_directory", return_value=directory), \
                 patch.object(IPTVPlayerApp, "load_default_auto_update"), \
                 patch.object(IPTVPlayerApp, "load_startup_credentials"), \
                 patch.object(IPTVPlayerApp, "load_default_theme"), \
                 patch.object(IPTVPlayerApp, "_prewarm_embedded_player"), \
                 patch("IPTVPlayer.QMessageBox.warning") as warning:
                window = IPTVPlayerApp()
                self.addCleanup(window.close)
                self.assertTrue(window._parental_entry_requires("Movies", {"stream_id": "1"}))
                self.assertFalse(window._parental_unlock())
                self.assertEqual(warning.call_count, 2)
                window.close()

    def test_settings_create_pin_and_save_category_selection(self):
        from PyQt5.QtWidgets import QDialog, QMessageBox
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
            window.categories_per_stream_type["Movies"] = [
                {"category_id": "2", "category_name": "Protected"}]
            with patch("IPTVPlayer.QMessageBox.question", return_value=QMessageBox.Yes), \
                 patch("IPTVPlayer.QInputDialog.getText",
                       side_effect=[("1357", True), ("1357", True)]), \
                 patch("IPTVPlayer.QInputDialog.getItem", side_effect=[
                     ("Choose protected categories", True), ("Movies", True)]), \
                 patch("IPTVPlayer.CategoryVisibilityDialog.exec", return_value=QDialog.Accepted), \
                 patch("IPTVPlayer.CategoryVisibilityDialog.hidden_category_ids",
                       return_value={"2"}):
                window._manage_parental_controls()
            self.assertTrue(window.parental.enabled)
            self.assertEqual(window.parental.categories("account-a", "Movies"), {"2"})
            window.close()
