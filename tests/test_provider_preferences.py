import json
from pathlib import Path
import tempfile
import unittest

from iptv_player.storage.provider_preferences import (
    load_provider_preferences,
    provider_preferences_file,
    save_browse_sort_preference,
    save_provider_preferences,
)


class ProviderPreferencesTests(unittest.TestCase):
    def test_builds_account_specific_filename(self):
        filename = provider_preferences_file(
            Path("data") / "provider_preferences.json", "account123"
        )

        self.assertEqual(
            filename, Path("data") / "provider_preferences.account123.json"
        )

    def test_round_trip_preserves_category_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "provider_preferences.account123.json"

            save_provider_preferences(
                filename,
                {"LIVE": ["12"]},
                {"fallback": "z_a", "preferences": {"LIVE": {}}},
                {"LIVE": False, "Movies": True, "Series": True},
                ["History", "Movies", "LIVE", "Series", "Info", "Settings"],
                "Movies",
                "Series",
            )

            self.assertEqual(
                load_provider_preferences(filename),
                {
                    "hidden_categories": {"LIVE": ["12"]},
                    "category_sorting": {
                        "fallback": "z_a",
                        "preferences": {"LIVE": {}},
                    },
                    "content_enabled": {
                        "LIVE": False, "Movies": True, "Series": True,
                    },
                    "tab_visibility": {"History": True, "Info": True},
                    "tab_order": [
                        "History", "Movies", "LIVE", "Series", "Info", "Settings",
                    ],
                    "default_tab": "Movies",
                    "last_selected_tab": "Series",
                    "browse_sort": "disabled",
                },
            )

            save_provider_preferences(
                filename,
                {"LIVE": ["34"]},
                {"fallback": "a_z", "preferences": {}},
                {"LIVE": True, "Movies": True, "Series": True},
            )
            updated = load_provider_preferences(filename)
            self.assertEqual(
                updated["tab_order"],
                ["History", "Movies", "LIVE", "Series", "Info", "Settings"],
            )
            self.assertEqual(updated["default_tab"], "Movies")
            self.assertEqual(updated["last_selected_tab"], "Series")

    def test_invalid_sections_use_safe_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "provider_preferences.account123.json"
            filename.write_text(
                json.dumps({
                    "hidden_categories": [],
                    "category_sorting": "invalid",
                    "browse_sort": "not-a-mode",
                }),
                encoding="utf-8",
            )

            self.assertEqual(
                load_provider_preferences(filename),
                {
                    "hidden_categories": {},
                    "category_sorting": {},
                    "content_enabled": {},
                    "tab_visibility": {"History": True, "Info": True},
                    "tab_order": [],
                    "default_tab": "History",
                    "last_selected_tab": "History",
                    "browse_sort": "disabled",
                },
            )

    def test_visibility_survives_unrelated_preference_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / 'provider.json'
            save_provider_preferences(filename, {}, {}, {'LIVE': True},
                                      tab_visibility={'History': False, 'Info': False})
            save_provider_preferences(filename, {'LIVE': ['1']}, {'fallback': 'disabled'},
                                      {'LIVE': True})
            self.assertEqual(load_provider_preferences(filename)['tab_visibility'],
                             {'History': False, 'Info': False})

    def test_invalid_visibility_values_default_to_visible(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / 'provider.json'
            for value in (None, [], {'History': 'False', 'Info': 0}):
                filename.write_text(json.dumps({'tab_visibility': value}), encoding='utf-8')
                self.assertEqual(load_provider_preferences(filename)['tab_visibility'],
                                 {'History': True, 'Info': True})

    def test_browse_sort_survives_other_preference_writes_and_is_account_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.json"
            second = Path(directory) / "second.json"
            save_provider_preferences(first, {}, {}, {"Movies": True})
            save_browse_sort_preference(first, "rating_desc")
            save_provider_preferences(first, {"LIVE": ["1"]}, {}, {"Movies": True})
            self.assertEqual(load_provider_preferences(first)["browse_sort"], "rating_desc")
            self.assertEqual(load_provider_preferences(second)["browse_sort"], "disabled")
            for mode in ("newest", "oldest"):
                save_browse_sort_preference(first, mode)
                self.assertEqual(load_provider_preferences(first)["browse_sort"], mode)

    def test_browse_sort_does_not_overwrite_malformed_preferences(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "provider.json"
            filename.write_text("{broken", encoding="utf-8")
            with self.assertRaises(ValueError):
                save_browse_sort_preference(filename, "a_z")
            self.assertEqual(filename.read_text(encoding="utf-8"), "{broken")


if __name__ == "__main__":
    unittest.main()
