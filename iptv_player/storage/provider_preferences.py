"""Per-account category preference persistence."""

import json
from pathlib import Path

from iptv_player.storage.json_file import read_json_mapping, write_json_file
from iptv_player.utils.sorting import BROWSE_SORT_MODES


def provider_preferences_file(base_filename, account_id):
    """Return the category-preference filename for one IPTV account."""
    base_path = Path(base_filename)
    return base_path.with_name(
        f"{base_path.stem}.{account_id}{base_path.suffix}"
    )


def load_provider_preferences(filename):
    """Return validated category preferences with safe empty defaults."""
    data = read_json_mapping(filename)
    hidden_categories = data.get("hidden_categories", {})
    category_sorting = data.get("category_sorting", {})
    content_enabled = data.get("content_enabled", {})
    tab_visibility = data.get("tab_visibility", {})
    if not isinstance(tab_visibility, dict):
        tab_visibility = {}
    tab_order = data.get("tab_order", [])
    default_tab = data.get("default_tab", "History")
    last_selected_tab = data.get("last_selected_tab", "History")
    browse_sort = data.get("browse_sort", "disabled")
    return {
        "hidden_categories": (
            hidden_categories if isinstance(hidden_categories, dict) else {}
        ),
        "category_sorting": (
            category_sorting if isinstance(category_sorting, dict) else {}
        ),
        "content_enabled": (
            content_enabled if isinstance(content_enabled, dict) else {}
        ),
        "tab_visibility": {
            key: tab_visibility.get(key, True)
            if isinstance(tab_visibility.get(key, True), bool) else True
            for key in ("History", "Info")
        },
        "tab_order": (
            [str(tab) for tab in tab_order]
            if isinstance(tab_order, list) else []
        ),
        "default_tab": (
            default_tab if isinstance(default_tab, str) else "History"
        ),
        "last_selected_tab": (
            last_selected_tab
            if isinstance(last_selected_tab, str) else "History"
        ),
        "browse_sort": browse_sort if browse_sort in BROWSE_SORT_MODES else "disabled",
    }


def save_provider_preferences(
    filename, hidden_categories, category_sorting, content_enabled=None,
    tab_order=None, default_tab=None, last_selected_tab=None, tab_visibility=None
):
    """Atomically persist all category preferences for one IPTV account."""
    existing = read_json_mapping(filename)
    write_json_file(filename, {
        "hidden_categories": hidden_categories,
        "category_sorting": category_sorting,
        "content_enabled": content_enabled or {},
        "tab_visibility": (
            tab_visibility if tab_visibility is not None
            else existing.get("tab_visibility", {})
        ),
        "tab_order": (
            tab_order if tab_order is not None else existing.get("tab_order", [])
        ),
        "default_tab": (
            default_tab
            if default_tab is not None
            else existing.get("default_tab", "History")
        ),
        "last_selected_tab": (
            last_selected_tab
            if last_selected_tab is not None
            else existing.get("last_selected_tab", "History")
        ),
        "browse_sort": existing.get("browse_sort", "disabled"),
    })


def save_browse_sort_preference(filename, preference):
    """Save a Browse order without overwriting unreadable account preferences."""
    if preference not in BROWSE_SORT_MODES:
        raise ValueError("Invalid Browse sorting preference")
    try:
        with open(filename, "r") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("Account preferences must contain a JSON object")
    data["browse_sort"] = preference
    write_json_file(filename, data)
