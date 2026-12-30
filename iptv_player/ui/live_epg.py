"""Keep the main LIVE schedule current without rebuilding unchanged rows."""
from collections import OrderedDict
from datetime import datetime
import logging
import time

from PyQt5.QtCore import QObject, QTimer, Qt
from PyQt5.QtWidgets import QMenu, QMessageBox, QTreeWidgetItem

from iptv_player.programme_info import EpgRefreshState


class BrowseEpgController(QObject):
    """Fetch schedules for visible cards without flooding the provider."""
    def __init__(self, window, canvas):
        super().__init__(window)
        self.window, self.canvas = window, canvas
        self.generation = 0
        self.account = window.active_account_id
        self.visible = {}
        self.cache = OrderedDict()
        self.inflight = set()
        canvas.visible_live_changed.connect(self.set_visible)
        self.timer = QTimer(self)
        self.timer.setInterval(5000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def reset(self):
        self.generation += 1
        self.account = self.window.active_account_id
        self.visible.clear()
        self.cache.clear()
        self.canvas.set_programmes({})

    def set_visible(self, entries):
        if self.account != self.window.active_account_id:
            self.reset()
        self.visible = {
            str(entry["stream_id"]): entry for entry in entries
            if entry.get("stream_id") not in (None, "", 0)
            and entry.get("account_id") in (None, "", self.account)
            and not self.window._parental_entry_requires("LIVE", entry)
        }
        self.tick()

    def tick(self):
        window = self.window
        if self.account != window.active_account_id:
            self.reset()
            return
        if not self.canvas.isVisible() or window.isMinimized():
            self.canvas.set_programmes({})
            return
        self.visible = {
            identity: entry for identity, entry in self.visible.items()
            if not window._parental_entry_requires("LIVE", entry)
        }
        now = time.time()
        titles = {}
        for identity in self.visible:
            cached = self.cache.get(identity)
            if cached and cached[0]:
                current = next((entry for entry in cached[0].get("entries", [])
                                if entry["start"] <= now < entry["end"]), None)
                if current and current.get("title"):
                    titles[identity] = str(current["title"])
        self.canvas.set_programmes(titles)
        if not (window.server and window.username and window.password):
            return
        for identity in self.visible:
            if self.inflight:
                break
            token = (self.generation, identity)
            if token in self.inflight:
                continue
            cached = self.cache.get(identity)
            if cached is None:
                cached = (None, EpgRefreshState())
                self.cache[identity] = cached
            payload, refresh = cached
            if refresh.pending or (refresh.last_request is not None and not refresh.due(payload)):
                continue
            refresh.begin()
            self.inflight.add(token)
            service = window._get_programme_service()
            service.register(self.account, window.server, window.username, window.password,
                             window.current_user_agent, window.epg_offset_minutes)
            service.request(
                {"history": {"account_id": self.account, "type": "LIVE", "stream_id": identity}},
                callback=lambda result, request=token: self._received(request, result),
            )
        while len(self.cache) > 128:
            self.cache.popitem(last=False)

    def _received(self, token, payload):
        self.inflight.discard(token)
        generation, identity = token
        if generation == self.generation and self.account == self.window.active_account_id:
            cached = self.cache.get(identity)
            if cached is not None:
                previous, refresh = cached
                refresh.received(payload)
                if payload.get("message"):
                    logging.warning("Could not load programme information for a visible channel.")
                else:
                    previous = payload
                self.cache[identity] = (previous, refresh)
                self.cache.move_to_end(identity)
        QTimer.singleShot(0, self.tick)


class LiveEpgController(QObject):
    """Share cached provider requests with the player's Programme panel."""
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.key = None
        self.payload = None
        self.signature = None
        self.refresh = EpgRefreshState()
        self.reminders = {}
        tree = window.live_info_box.live_EPG_info
        tree.setToolTip("Right-click an upcoming programme to set or cancel a reminder.")
        tree.setContextMenuPolicy(Qt.CustomContextMenu)
        tree.customContextMenuRequested.connect(self._reminder_menu)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def current(self, key):
        window = self.window
        return (key == self.key and key[0] == window.active_account_id
                and window._is_current_info_request('LIVE', key[2]))

    def select(self, stream_id, generation=None):
        window = self.window
        generation = window._info_request_generation['LIVE'] if generation is None else generation
        self.key = (window.active_account_id, str(stream_id), generation)
        self.payload = None
        self.signature = None
        self.refresh = EpgRefreshState()
        service = window._get_programme_service()
        service.register(window.active_account_id, window.server, window.username,
                         window.password, window.current_user_agent, window.epg_offset_minutes)
        self._request()

    def _request(self):
        if self.refresh.pending:
            return
        key = self.key
        self.refresh.begin()
        self.window._get_programme_service().request({
            'generation': key[2], 'history': {'account_id': key[0], 'type': 'LIVE',
                                            'stream_id': key[1]}},
            callback=lambda payload: self._received(key, payload))

    def _received(self, key, payload):
        if not self.current(key):
            return
        self.refresh.received(payload)
        if payload.get('message'):
            # Preserve an existing schedule on a background provider failure.
            if self.payload is None:
                self.window.live_info_box.live_EPG_info.clear()
                self.window.on_epg_fetch_error('Provider EPG request failed', key[2])
            return
        initial = self.payload is None
        self.payload = payload
        self._render()
        if initial:
            self.window.set_progress_bar(100, 'Loaded EPG data' if payload.get('entries') else 'No EPG data')

    def tick(self):
        window = self.window
        self._deliver_reminders()
        if (self.key is None or not self.current(self.key)
                or not window.live_info_box.isVisible() or window.isMinimized()
                or getattr(window, '_catalog_installing', False)):
            return
        self._render()
        if self.refresh.due(self.payload):
            self._request()

    def _render(self):
        if self.payload is None:
            return
        now = time.time()
        entries = [entry for entry in self.payload.get('entries', []) if entry['end'] > now]
        signature = tuple((entry['start'], entry['end'], entry['title'], entry['summary']) for entry in entries)
        if signature == self.signature:
            return
        self.signature = signature
        tree = self.window.live_info_box.live_EPG_info
        def row_key(item):
            return tuple(item.text(column) for column in range(4))
        expanded = {row_key(tree.topLevelItem(index)) for index in range(tree.topLevelItemCount())
                    if tree.topLevelItem(index).isExpanded()}
        scroll = tree.verticalScrollBar().value()
        tree.setUpdatesEnabled(False)
        try:
            tree.clear()
            if not entries:
                tree.addTopLevelItem(QTreeWidgetItem([
                    '--/--/----', '--:--', '--:--', 'No EPG Data Available...']))
            for entry in entries:
                start, end = datetime.fromtimestamp(entry['start']), datetime.fromtimestamp(entry['end'])
                item = QTreeWidgetItem([start.strftime('%d-%m-%Y'), start.strftime('%H:%M'),
                                        end.strftime('%H:%M'), str(entry['title'])])
                item.setData(0, Qt.UserRole, entry)
                tree.addTopLevelItem(item)
                self.window.live_info_box.add_epg_description(item, entry['summary'])
                item.setExpanded(row_key(item) in expanded)
            tree.verticalScrollBar().setValue(scroll)
        finally:
            tree.setUpdatesEnabled(True)

    def _reminder_key(self, entry):
        return (self.key[0], self.key[1], entry['start'], entry['title'])

    def _reminder_menu(self, position):
        tree = self.window.live_info_box.live_EPG_info
        item = tree.itemAt(position)
        if item is None or self.key is None or not self.current(self.key):
            return
        if item.parent() is not None:
            item = item.parent()
        entry = item.data(0, Qt.UserRole)
        if not entry or entry['start'] <= time.time():
            return
        key = self._reminder_key(entry)
        channel = self.window.live_info_box.EPG_box_label.text()
        menu = QMenu(tree)
        action = menu.addAction("Cancel reminder" if key in self.reminders
                                else "Remind me when this starts (while app is open)")
        if menu.exec_(tree.viewport().mapToGlobal(position)) != action:
            return
        if key in self.reminders:
            del self.reminders[key]
        else:
            self.reminders[key] = (entry['start'], str(entry['title']), channel)

    def _deliver_reminders(self):
        now = time.time()
        due = [key for key, reminder in self.reminders.items() if reminder[0] <= now]
        for key in due:
            _, title, channel = self.reminders.pop(key)
            self._show_reminder(title, channel)

    def _show_reminder(self, title, channel):
        message = QMessageBox(QMessageBox.Information, "Programme reminder",
                              f"{title}\n{channel}", QMessageBox.Ok, self.window)
        message.setAttribute(Qt.WA_DeleteOnClose)
        message.open()
