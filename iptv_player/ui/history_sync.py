"""Runs the sync for the main window and provides its Settings box."""

from copy import deepcopy
import logging
import os
import threading
import time
import uuid

from PyQt5.QtCore import QObject, QTimer, pyqtSignal
from PyQt5.QtWidgets import QGridLayout, QGroupBox, QLabel, QLineEdit, QPushButton

from iptv_player import sync
from iptv_player.storage.json_file import read_json_mapping, write_json_file


CHECK_MS = 30_000
IDLE_SECONDS = 300  # How often to look for other devices' changes


class HistorySync(QObject):
    """Sync the active account. Files are only touched on the GUI thread."""

    _downloaded = pyqtSignal(object)
    _uploaded = pyqtSignal(object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.settings_file = os.path.join(window.data_directory, "sync.json")
        self.settings = read_json_mapping(self.settings_file)
        self.running = False
        self._seen = None
        self._last = 0.0
        self._downloaded.connect(self._apply)
        self._uploaded.connect(self._done)
        self.group_box = self._build_settings()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._check)
        self.timer.start(CHECK_MS)

    def _build_settings(self):
        box = QGroupBox("Sync history and favorites")
        layout = QGridLayout(box)
        self.url_edit = QLineEdit(self.settings.get("url") or sync.DEFAULT_URL)
        self.user_edit = QLineEdit(self.settings.get("user", ""))
        self.user_edit.setPlaceholderText("Koofr account email")
        self.password_edit = QLineEdit(self.settings.get("password", ""))
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("App password (not your login password)")
        for row, (label, edit) in enumerate((
                ("WebDAV address", self.url_edit), ("Email", self.user_edit),
                ("App password", self.password_edit))):
            layout.addWidget(QLabel(label), row, 0)
            layout.addWidget(edit, row, 1)
        button = QPushButton("Save && sync now")
        button.clicked.connect(self.save_and_sync)
        layout.addWidget(button, 3, 0)
        self.status = QLabel("Use the same details on every device. Leave empty to turn off.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status, 3, 1)
        layout.setColumnStretch(1, 1)
        return box

    def save_and_sync(self):
        self.settings.update(
            url=self.url_edit.text().strip() or sync.DEFAULT_URL,
            user=self.user_edit.text().strip(),
            password=self.password_edit.text().strip(),
        )
        self.settings.setdefault("device", uuid.uuid4().hex[:12])
        try:
            write_json_file(self.settings_file, self.settings)
        except OSError as error:
            logging.warning("Could not save sync settings: %s", type(error).__name__)
            self.status.setText("Sync settings could not be saved")
            return
        if not self.configured():
            self.status.setText("Sync is off")
        elif not self.sync():
            self.status.setText("Saved. Sync starts once the account has loaded")

    def configured(self):
        return all(self.settings.get(name) for name in ("url", "user", "password", "device"))

    def _ready(self):
        window = self.window
        return bool(self.configured() and window._catalog_loaded and window.history_file
                    and window.server and window.username)

    def _stamps(self):
        window = self.window
        return tuple(
            os.path.getmtime(name) if name and os.path.isfile(name) else 0
            for name in (window.history_file, window.favorites_file)
        ) + (window.history_file,)

    def _check(self):
        if self._ready() and (self._stamps() != self._seen
                              or time.monotonic() - self._last >= IDLE_SECONDS):
            self.sync()

    def _context(self, timeout=15):
        window = self.window
        account = sync.account_key(window.server, window.username)
        return {
            "account_id": window.active_account_id,
            "history_file": window.history_file,
            "favorites_file": window.favorites_file,
            "state_file": os.path.join(window.data_directory, f"sync_state.{account}.json"),
            "folder": sync.Folder(
                self.settings["url"], self.settings["user"], self.settings["password"],
                account, self.settings["device"], timeout),
        }

    def sync(self):
        """Start a background sync; return whether one is running."""
        if self.running:
            return True
        if not self._ready():
            return False
        try:
            context = self._context()
        except sync.SyncError as error:
            self.status.setText(str(error))
            return True
        self.running = True
        self.status.setText("Syncing…")
        threading.Thread(target=self._download, args=(context,), daemon=True).start()
        return True

    def _download(self, context):
        self._fetch(context)
        self._downloaded.emit(context)

    def _fetch(self, context):
        context["remote"], context["error"] = [], ""
        try:
            context["remote"] = context["folder"].download()
        except sync.SyncError as error:
            context["error"] = str(error)

    def _apply(self, context):
        data = None
        try:
            if context["account_id"] == self.window.active_account_id:
                data = self._merge(context)
            else:
                context["error"] = "Account changed; sync will retry"
        except sync.SyncError as error:
            context["error"] = str(error)
        except (OSError, ValueError, TypeError) as error:
            logging.warning("Sync failed: %s", type(error).__name__)
            context["error"] = "Sync failed: could not update the local files"
        self._last = time.monotonic()
        self._seen = self._stamps()
        if data is None or context["error"]:
            self._done(context["error"])
        else:
            threading.Thread(target=self._upload, args=(context, data), daemon=True).start()

    def _upload(self, context, data):
        try:
            context["folder"].upload(data)
            self._uploaded.emit("")
        except sync.SyncError as error:
            self._uploaded.emit(str(error))

    def _done(self, error):
        self.running = False
        if error:
            self._seen = None
        self.status.setText(error or time.strftime("Last synced at %H:%M"))

    def _catalog(self):
        catalog = {}
        for stream_type, kind in sync.KINDS.items():
            id_field = "series_id" if stream_type == "Series" else "stream_id"
            catalog[kind] = {
                str(entry.get(id_field)): {
                    "name": str(entry.get("name") or ""),
                    "image": str(entry.get("cover") or entry.get("stream_icon") or ""),
                    "ext": "" if stream_type == "Series"
                    else str(entry.get("container_extension") or ""),
                }
                for entry in self.window.entries_per_stream_type.get(stream_type, [])
            }
        return catalog

    def _merge(self, context):
        """Merge this device's files with the downloaded ones and save both."""
        window = self.window
        window._process_embedded_player_events()
        catalog = self._catalog()
        images = {(stream_type, item_id): details["image"]
                  for stream_type, kind in sync.KINDS.items()
                  for item_id, details in catalog[kind].items()}
        state = sync.load_state(context["state_file"], context["history_file"])
        sync.note_local(
            state,
            sync.history_records(context["history_file"], images),
            sync.favorite_records(
                context["favorites_file"], catalog, set(state["local_favorites"])),
            int(time.time() * 1000), window.history_size,
        )
        for remote in context["remote"]:
            sync.merge(state, remote)
        before = read_json_mapping(context["history_file"])
        state["local_history"] = sync.save_history(
            context["history_file"], state, window.history_size)
        state["local_favorites"], favorites_changed = sync.save_favorites(
            context["favorites_file"], state)
        write_json_file(context["state_file"], state)
        if favorites_changed:
            self._show_favorites()
        if before != read_json_mapping(context["history_file"]):
            window.refresh_history_tab()
        return deepcopy(sync.shared(state))

    def _show_favorites(self):
        window = self.window
        data = read_json_mapping(window.favorites_file)
        for stream_type, entries in window.entries_per_stream_type.items():
            series = stream_type == "Series"
            ids = set(data.get("series_ids" if series else "stream_ids") or [])
            for entry in entries:
                entry["favorite"] = entry.get("series_id" if series else "stream_id") in ids
            for cache in (window.category_view_cache, window.category_item_cache):
                views = cache.get(stream_type, {})
                for key in [key for key in views if key[0] == "favorites"]:
                    views.pop(key)
        if hasattr(window, "browse_catalog"):
            window._refresh_browse_catalog()

    def flush(self):
        """Upload the last changes before the window closes."""
        if self.running or not self._ready() or self._stamps() == self._seen:
            return
        try:
            context = self._context(timeout=4)
            self._fetch(context)
            data = self._merge(context)
            if not context["error"]:
                context["folder"].upload(data)
        except (OSError, ValueError, TypeError, sync.SyncError) as error:
            logging.warning("Sync on exit failed: %s", type(error).__name__)
