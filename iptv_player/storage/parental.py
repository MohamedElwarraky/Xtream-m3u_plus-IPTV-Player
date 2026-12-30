"""Device-local parental policy and trusted catalog membership."""

import copy
import hashlib
import hmac
import json
import secrets

from iptv_player.storage.json_file import write_json_file


_KINDS = frozenset(("LIVE", "Movies", "Series"))
_ITERATIONS = 310_000


class ParentalSettingsError(Exception):
    """The settings are invalid or the requested change is not authorized."""


class ParentalCatalog:
    """Resolve items only against an account's current provider catalog."""

    def __init__(self, account, categories, entries):
        self.account = account
        self._items = {}
        self._categories = {}
        for kind in _KINDS:
            category_ids = {
                str(category["category_id"])
                for category in categories.get(kind, ())
                if isinstance(category, dict)
                and category.get("category_id") is not None
                and str(category["category_id"])
            }
            self._categories[kind] = category_ids
            field = "series_id" if kind == "Series" else "stream_id"
            index = {}
            for entry in entries.get(kind, ()):
                if not isinstance(entry, dict) or entry.get(field) is None:
                    continue
                identity = str(entry[field])
                raw_category = entry.get("category_id")
                category = str(raw_category) if raw_category is not None else ""
                category = category if category in category_ids else None
                if not identity:
                    continue
                if identity in index and index[identity] != category:
                    index[identity] = None
                else:
                    index.setdefault(identity, category)
            self._items[kind] = index

    def contains_category(self, account, kind, category):
        return (bool(account) and account == self.account and isinstance(kind, str)
                and category in self._categories.get(kind, set()))

    def category_for(self, account, kind, entry):
        if (not account or account != self.account or not isinstance(kind, str)
                or kind not in _KINDS
                or not isinstance(entry, dict)):
            return None
        if entry.get("account_id") and entry["account_id"] != account:
            return None
        field = "series_id" if kind == "Series" else "stream_id"
        identity = entry.get(field)
        if identity is None:
            return None
        return self._items[kind].get(str(identity))


def _check_pin(pin):
    if not isinstance(pin, str) or not 4 <= len(pin) <= 8 or not pin.isascii() or not pin.isdigit():
        raise ValueError("A PIN must contain 4 to 8 digits.")


def _hash_pin(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode("ascii"), salt, _ITERATIONS)


def _valid_settings(data):
    if not isinstance(data, dict) or data.get("version") != 1:
        return False
    try:
        salt = bytes.fromhex(data["salt"])
        digest = bytes.fromhex(data["pin_hash"])
        categories = data["categories"]
    except (KeyError, TypeError, ValueError):
        return False
    if len(salt) != 16 or len(digest) != 32 or not isinstance(categories, dict):
        return False
    return all(
        isinstance(account, str) and bool(account) and isinstance(kinds, dict)
        and all(
            kind in _KINDS and isinstance(values, list)
            and all(isinstance(value, str) and bool(value) for value in values)
            for kind, values in kinds.items()
        )
        for account, kinds in categories.items()
    )


class ParentalControls:
    def __init__(self, filename):
        self.filename = filename
        self._unlocked = False
        try:
            with open(filename, encoding="utf-8") as file:
                data = json.load(file)
        except FileNotFoundError:
            self._settings = None
            return
        except (OSError, UnicodeError, ValueError) as error:
            raise ParentalSettingsError("Parental settings could not be read.") from error
        if not _valid_settings(data):
            raise ParentalSettingsError("Parental settings are invalid.")
        self._settings = data

    @property
    def enabled(self):
        return self._settings is not None

    def _save(self, data):
        write_json_file(self.filename, data)
        self._settings = data

    def create_pin(self, pin):
        if self.enabled:
            raise ParentalSettingsError("A PIN has already been set.")
        _check_pin(pin)
        salt = secrets.token_bytes(16)
        self._save({
            "version": 1, "salt": salt.hex(), "pin_hash": _hash_pin(pin, salt).hex(),
            "categories": {},
        })
        self._unlocked = True

    def unlock(self, pin):
        if not self.enabled:
            raise ParentalSettingsError("A PIN has not been set.")
        _check_pin(pin)
        expected = bytes.fromhex(self._settings["pin_hash"])
        candidate = _hash_pin(pin, bytes.fromhex(self._settings["salt"]))
        if hmac.compare_digest(expected, candidate):
            self._unlocked = True
            return True
        return False

    def lock(self):
        self._unlocked = False

    @property
    def unlocked(self):
        return self._unlocked

    def categories(self, account, kind):
        if not self.enabled or not self._unlocked:
            raise ParentalSettingsError("Unlock parental settings first.")
        return set(self._settings["categories"].get(account, {}).get(kind, []))

    def change_pin(self, old_pin, new_pin):
        _check_pin(new_pin)
        if not self.unlock(old_pin):
            raise ParentalSettingsError("The current PIN is incorrect.")
        salt = secrets.token_bytes(16)
        updated = copy.deepcopy(self._settings)
        updated.update(salt=salt.hex(), pin_hash=_hash_pin(new_pin, salt).hex())
        self._save(updated)

    def set_categories(self, account, kind, categories):
        if not self.enabled or not self._unlocked:
            raise ParentalSettingsError("Unlock parental settings first.")
        if (not isinstance(account, str) or not account or not isinstance(kind, str)
                or kind not in _KINDS
                or not isinstance(categories, (set, list, tuple))
                or any(not isinstance(value, str) or not value for value in categories)):
            raise ValueError("Invalid account or categories.")
        updated = copy.deepcopy(self._settings)
        updated["categories"].setdefault(account, {})[kind] = sorted(set(categories))
        self._save(updated)

    def requires_pin(self, account, kind, category, *, verified):
        """Only mark verified when account and category match the current catalog."""
        if not self.enabled or self._unlocked:
            return False
        if (not isinstance(account, str) or not account or not isinstance(kind, str)
                or kind not in _KINDS
                or not isinstance(category, str) or not category or verified is not True):
            return True
        return category in self._settings["categories"].get(account, {}).get(kind, [])
