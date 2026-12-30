"""A virtualized, category-row browser backed by the existing IPTV catalog."""

from bisect import bisect_right
import os
import re

from PyQt5.QtCore import QRect, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import (
    QAbstractScrollArea, QButtonGroup, QComboBox, QHBoxLayout, QLabel,
    QLineEdit, QMenu, QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from iptv_player.ui.poster_catalog import poster_url
from iptv_player.constants import APP_DISPLAY_NAME
from iptv_player.download_links import clean, download_tag
from iptv_player.utils.search import normalize_search_text
from iptv_player.utils.sorting import BROWSE_SORT_MODES, ordered_catalog_entries, provider_added


_BACKGROUND = QColor("#141414")
_CARD_BACKGROUND = QColor("#181818")
_TEXT = QColor("#ffffff")
_ACCENT = QColor("#e50914")
_MARGIN = 20
_CARD_GAP = 10
_CONTINUE = "\x00continue"
_RECENT = "\x00recent"


class _CategoryCanvas(QAbstractScrollArea):
    """Paint only visible rows and cards instead of creating item widgets."""

    entry_selected = pyqtSignal(str, object)
    category_selected = pyqtSignal(str, str)
    entries_download_requested = pyqtSignal(str, object, str)
    continue_removal_requested = pyqtSignal(object)
    visible_live_changed = pyqtSignal(object)

    def __init__(self, artwork_cache, parent=None):
        super().__init__(parent)
        self._artwork = artwork_cache
        self._rows = []
        self._row_tops = [0]
        self._offsets = {}
        self._selected = None
        self._grid = False
        self._progress = {}
        self._downloaded_movies = set()
        self._downloaded_movie_names = set()
        self._downloaded_series = set()
        self._programmes = {}
        self._visible_live = []
        self._visible_ids = None
        self._visible_timer = QTimer(self)
        self._visible_timer.setSingleShot(True)
        self._visible_timer.setInterval(300)
        self._visible_timer.timeout.connect(
            lambda: self.visible_live_changed.emit(self._visible_live)
        )
        self.setFrameShape(QAbstractScrollArea.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.StrongFocus)
        self.viewport().setCursor(Qt.PointingHandCursor)
        self._artwork.image_ready.connect(self.viewport().update)

    def _metrics(self, row):
        if row["type"] == "LIVE":
            return 208, 117, max(193, 165 + 2 * self.fontMetrics().height())
        return 136, 204, 280

    def set_rows(self, rows, grid=False):
        self._visible_timer.stop()
        self._visible_ids = None
        self._visible_live = []
        self.visible_live_changed.emit([])
        self._rows = rows
        self._grid = grid and bool(rows)
        self._row_tops = [0]
        for row in rows:
            self._row_tops.append(self._row_tops[-1] + self._metrics(row)[2])
        self._offsets.clear()
        self._selected = None
        self.verticalScrollBar().setValue(0)
        self._update_scrollbar()
        self.viewport().update()

    def set_programmes(self, programmes):
        if self._programmes != programmes:
            self._programmes = dict(programmes)
            self.viewport().update()

    def _queue_visible_live(self, entries):
        identities = tuple(str(entry.get("stream_id")) for entry in entries)
        if identities != self._visible_ids:
            self._visible_ids = identities
            self._visible_live = entries
            self._visible_timer.start()

    def _update_scrollbar(self):
        bar = self.verticalScrollBar()
        bar.setPageStep(self.viewport().height())
        height = self._row_tops[-1]
        if self._grid:
            row = self._rows[0]
            columns = self._grid_columns(row)
            height = 38 + ((len(row["items"]) + columns - 1) // columns) * self._metrics(row)[2]
        bar.setRange(0, max(0, height - self.viewport().height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_scrollbar()

    def _visible_row_numbers(self):
        if not self._rows:
            return range(0)
        top = self.verticalScrollBar().value()
        bottom = top + self.viewport().height()
        first = max(0, bisect_right(self._row_tops, top) - 1)
        last = min(len(self._rows), bisect_right(self._row_tops, bottom))
        return range(first, last)

    def _visible_card_count(self, row):
        width, _, _ = self._metrics(row)
        return max(1, (max(0, self.viewport().width() - 2 * _MARGIN)
                       + _CARD_GAP) // (width + _CARD_GAP))

    def _grid_columns(self, row):
        return self._visible_card_count(row)

    def set_indicators(self, history, scanned, server):
        progress = {}
        for item in history:
            kind = item.get("type")
            identity = item.get("series_id") if kind == "Series" else item.get("stream_id")
            if kind not in ("Movies", "Series") or not identity:
                continue
            duration = item.get("duration_ms", 0)
            position = item.get("position_ms", 0)
            if isinstance(duration, (int, float)) and isinstance(position, (int, float)) and duration > 0:
                progress.setdefault((kind, str(identity)), max(0, min(100, int(position * 100 / duration))))
        scanned = scanned or {}
        tagged = scanned.get("tagged", {})
        suffix = download_tag("movie", "0", server).rsplit("-", 1)[-1]
        movie_ids = set()
        series = set()
        for tag, filename in tagged.items():
            if not filename:
                continue
            match = re.fullmatch(r"movie-(\d+)-([0-9a-f]+)", tag)
            if match and match.group(2) == suffix:
                movie_ids.add(match.group(1))
            if tag.startswith("series-") and tag.endswith("-" + suffix):
                series.add(os.path.basename(os.path.dirname(filename)).casefold())
        series.update(folder for folder, _stem, filename in scanned.get("episodes", []) if filename)
        self._progress = progress
        self._downloaded_movies = movie_ids
        self._downloaded_movie_names = {
            name for name, filename in scanned.get("movies", {}).items() if filename
        }
        self._downloaded_series = series
        self.viewport().update()

    def _indicators(self, kind, entry):
        identity = entry.get("series_id" if kind == "Series" else "stream_id")
        name = clean(str(entry.get("_indicator_name") or entry.get("name") or entry.get("title") or "")).casefold()
        downloaded = (
            kind == "Movies" and (str(identity) in self._downloaded_movies
                                  or name in self._downloaded_movie_names)
            or kind == "Series" and name in self._downloaded_series
        )
        return self._progress.get((kind, str(identity)), 0), bool(downloaded)

    def _paint_card(self, painter, row, row_index, index, x, y):
        width, height, row_height = self._metrics(row)
        entry = row["items"][index][0]
        poster = QRect(x, y, width, height)
        painter.fillRect(poster, _CARD_BACKGROUND)
        image = self._artwork.image(poster_url(entry))
        title = str(entry.get("name") or entry.get("title") or "Untitled")
        if image is not None:
            size = image.size().scaled(poster.size(), Qt.KeepAspectRatio)
            target = QRect(
                poster.center().x() - size.width() // 2,
                poster.center().y() - size.height() // 2,
                size.width(), size.height(),
            )
            painter.drawPixmap(target, image)
        else:
            initials = "".join(word[0] for word in title.split()[:2]).upper()
            fallback_font = QFont(self.font())
            fallback_font.setBold(True)
            fallback_font.setPointSize(max(15, fallback_font.pointSize() + 6))
            painter.setFont(fallback_font)
            painter.setPen(QColor("#aaaaaa"))
            painter.drawText(poster, Qt.AlignCenter, initials or "?")
        progress, downloaded = self._indicators(row["type"], entry)
        if progress:
            painter.fillRect(QRect(x, y + height - 4, width, 4), QColor("#555555"))
            painter.fillRect(QRect(x, y + height - 4, width * progress // 100, 4), _ACCENT)
        if downloaded:
            marker = QRect(x + width - 27, y + 5, 22, 22)
            painter.fillRect(marker, QColor("#2e7d32"))
            painter.setPen(_TEXT)
            painter.drawText(marker, Qt.AlignCenter, "✓")
        if self._selected == (row_index, index):
            painter.setPen(QPen(_ACCENT, 3))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(poster.adjusted(1, 1, -2, -2))
        painter.setFont(self.font())
        painter.setPen(_TEXT)
        text = painter.fontMetrics().elidedText(title, Qt.ElideRight, width)
        title_height = (painter.fontMetrics().height() if row["type"] == "LIVE"
                        else row_height - height - 46)
        painter.drawText(QRect(x, y + height + 5, width, title_height),
                         Qt.AlignHCenter | Qt.AlignTop, text)
        if row["type"] == "LIVE":
            programme = self._programmes.get(str(entry.get("stream_id")), "")
            if programme:
                painter.setPen(QColor("#aaaaaa"))
                text = painter.fontMetrics().elidedText(programme, Qt.ElideRight, width)
                painter.drawText(QRect(x, y + height + 7 + title_height, width, title_height),
                                 Qt.AlignHCenter | Qt.AlignTop, text)

    def paintEvent(self, event):
        painter = QPainter(self.viewport())
        painter.fillRect(event.rect(), _BACKGROUND)
        painter.setRenderHint(QPainter.Antialiasing)
        if not self._rows:
            self._queue_visible_live([])
            painter.setPen(_TEXT)
            painter.drawText(self.viewport().rect(), Qt.AlignCenter, "No matching content")
            return
        scroll = self.verticalScrollBar().value()
        visible_live = []

        def remember(row, index, x, y):
            if (row["type"] == "LIVE" and row["items"][index][0].get("stream_id") not in (None, "", 0)
                    and x < self.viewport().width() and y < self.viewport().height()
                    and y + self._metrics(row)[2] - 38 > 0):
                visible_live.append(row["items"][index][0])

        if self._grid:
            row = self._rows[0]
            width, _, row_height = self._metrics(row)
            columns = self._grid_columns(row)
            painter.setPen(_TEXT)
            font = QFont(self.font())
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(QRect(_MARGIN, 3 - scroll, self.viewport().width() - 2 * _MARGIN, 30),
                             Qt.AlignVCenter | Qt.AlignLeft, row["name"])
            first = max(0, (scroll - 38) // row_height)
            last = (scroll + self.viewport().height() - 38) // row_height + 1
            for grid_row in range(first, max(first, last)):
                for column in range(columns):
                    index = grid_row * columns + column
                    if index >= len(row["items"]):
                        break
                    x = _MARGIN + column * (width + _CARD_GAP)
                    y = 38 + grid_row * row_height - scroll
                    self._paint_card(painter, row, 0, index, x, y)
                    remember(row, index, x, y)
            self._queue_visible_live(visible_live)
            return
        for row_index in self._visible_row_numbers():
            row = self._rows[row_index]
            width, height, row_height = self._metrics(row)
            y = self._row_tops[row_index] - scroll
            painter.setPen(_TEXT)
            font = QFont(self.font())
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(QRect(_MARGIN, y + 3, max(0, self.viewport().width() - 220), 30),
                             Qt.AlignVCenter | Qt.AlignLeft, row["name"])
            painter.setPen(_ACCENT)
            painter.drawText(QRect(self.viewport().width() - 195, y + 3, 80, 30),
                             Qt.AlignRight | Qt.AlignVCenter, "View all ›")
            painter.drawText(QRect(self.viewport().width() - 105, y + 3, 85, 30),
                             Qt.AlignRight | Qt.AlignVCenter, "‹    ›")
            offset = min(self._offsets.get(row_index, 0), max(0, len(row["items"]) - 1))
            count = self._visible_card_count(row) + 1
            for index in range(offset, min(len(row["items"]), offset + count)):
                x = _MARGIN + (index - offset) * (width + _CARD_GAP)
                self._paint_card(painter, row, row_index, index, x, y + 38)
                remember(row, index, x, y + 38)
        self._queue_visible_live(visible_live)

    def _hit_test(self, point):
        absolute_y = point.y() + self.verticalScrollBar().value()
        if self._grid:
            row = self._rows[0]
            width, height, row_height = self._metrics(row)
            if absolute_y < 38 or point.x() < _MARGIN:
                return ("row", 0, None)
            grid_row, row_y = divmod(absolute_y - 38, row_height)
            column, remainder = divmod(point.x() - _MARGIN, width + _CARD_GAP)
            index = grid_row * self._grid_columns(row) + column
            card_height = row_height - 38 if row["type"] == "LIVE" else height + 24
            if (column < self._grid_columns(row) and remainder < width
                    and row_y < card_height and index < len(row["items"])):
                return ("card", 0, index)
            return ("row", 0, None)
        row_index = bisect_right(self._row_tops, absolute_y) - 1
        if row_index < 0 or row_index >= len(self._rows):
            return None
        row = self._rows[row_index]
        width, height, row_height = self._metrics(row)
        y = absolute_y - self._row_tops[row_index]
        if 3 <= y < 33 and point.x() >= self.viewport().width() - 105:
            return ("previous" if point.x() < self.viewport().width() - 62 else "next",
                    row_index, None)
        if 3 <= y < 33:
            return ("category", row_index, None)
        card_height = row_height - 38 if row["type"] == "LIVE" else height + 24
        if not (38 <= y < 38 + card_height) or point.x() < _MARGIN:
            return ("row", row_index, None)
        slot, remainder = divmod(point.x() - _MARGIN, width + _CARD_GAP)
        index = self._offsets.get(row_index, 0) + slot
        if remainder < width and index < len(row["items"]):
            return ("card", row_index, index)
        return None

    def _move_row(self, row_index, direction):
        row = self._rows[row_index]
        count = self._visible_card_count(row)
        current = self._offsets.get(row_index, 0)
        self._offsets[row_index] = max(
            0, min(max(0, len(row["items"]) - count), current + direction * count)
        )
        self.viewport().update()

    def mousePressEvent(self, event):
        hit = self._hit_test(event.pos())
        if event.button() != Qt.LeftButton or hit is None:
            return super().mousePressEvent(event)
        kind, row_index, index = hit
        if kind in ("previous", "next"):
            self._move_row(row_index, -1 if kind == "previous" else 1)
        elif kind == "category":
            row = self._rows[row_index]
            self.category_selected.emit(row["type"], row["key"][1])
        elif kind == "card":
            self._selected = (row_index, index)
            row = self._rows[row_index]
            self.entry_selected.emit(row["type"], row["items"][index][0])
        self.viewport().update()

    def contextMenuEvent(self, event):
        hit = self._hit_test(event.pos())
        if hit is None:
            return
        kind, row_index, index = hit
        row = self._rows[row_index]
        if row["key"][1] == _CONTINUE:
            if kind != "card":
                return
            menu = QMenu(self)
            action = menu.addAction("Remove from Continue Watching")
            if menu.exec_(event.globalPos()) is action:
                self.continue_removal_requested.emit(row["items"][index][0])
            return
        if row["type"] not in ("Movies", "Series"):
            return
        entries = ([row["items"][index][0]] if kind == "card"
                   else [item[0] for item in row["items"]])
        menu = QMenu(self)
        action = menu.addAction(
            "Download selected media…" if kind == "card" else "Download shown items…"
        )
        if menu.exec_(event.globalPos()) is action:
            self.entries_download_requested.emit(row["type"], entries, row["name"])

    def keyPressEvent(self, event):
        if not self._rows:
            return super().keyPressEvent(event)
        row, index = self._selected or (0, 0)
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._selected = (row, index)
            self.entry_selected.emit(self._rows[row]["type"], self._rows[row]["items"][index][0])
            return
        if self._grid and key in (Qt.Key_Up, Qt.Key_Down):
            step = self._grid_columns(self._rows[0])
            index = max(0, min(len(self._rows[0]["items"]) - 1,
                               index + (-step if key == Qt.Key_Up else step)))
        elif key == Qt.Key_Left:
            index = max(0, index - 1)
        elif key == Qt.Key_Right:
            index = min(len(self._rows[row]["items"]) - 1, index + 1)
        elif key == Qt.Key_Up:
            row = max(0, row - 1)
            index = min(index, len(self._rows[row]["items"]) - 1)
        elif key == Qt.Key_Down:
            row = min(len(self._rows) - 1, row + 1)
            index = min(index, len(self._rows[row]["items"]) - 1)
        else:
            return super().keyPressEvent(event)
        self._selected = (row, index)
        if self._grid:
            row_height = self._metrics(self._rows[0])[2]
            top = 38 + (index // self._grid_columns(self._rows[0])) * row_height
            bar = self.verticalScrollBar()
            if top < bar.value():
                bar.setValue(top)
            elif top + row_height > bar.value() + self.viewport().height():
                bar.setValue(top + row_height - self.viewport().height())
            self.viewport().update()
            return
        count = self._visible_card_count(self._rows[row])
        offset = self._offsets.get(row, 0)
        self._offsets[row] = max(0, min(index, max(offset, index - count + 1)))
        top, bottom = self._row_tops[row], self._row_tops[row + 1]
        bar = self.verticalScrollBar()
        if top < bar.value():
            bar.setValue(top)
        elif bottom > bar.value() + self.viewport().height():
            bar.setValue(bottom - self.viewport().height())
        self.viewport().update()


class BrowseCatalog(QWidget):
    """Search and filter provider category rows with a fixed-size Qt widget tree."""

    entry_selected = pyqtSignal(str, object)
    entries_download_requested = pyqtSignal(str, object, str)
    sorting_changed = pyqtSignal(str)
    continue_removal_requested = pyqtSignal(object)

    def __init__(self, artwork_cache, parent=None):
        super().__init__(parent)
        self._groups = []
        self._continue = []
        self._recent = []
        self._kind = "All"
        self._query = ""
        self.setObjectName("browseCatalog")
        self.setStyleSheet("""
            QWidget#browseCatalog { background: #141414; color: #ffffff; }
            QLineEdit, QComboBox { background: #2a2a2a; color: #ffffff;
                border: 0; border-radius: 20px; padding: 8px 14px; }
            QToolButton { background: #2a2a2a; color: #ffffff; border: 0;
                border-radius: 20px; padding: 8px 14px; }
            QToolButton::menu-indicator { image: none; }
            QPushButton { background: transparent; color: #f5f5f5; border: 0;
                border-radius: 12px; padding: 8px 14px; }
            QPushButton:checked { background: #e50914; color: white; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 8)
        header = QHBoxLayout()
        brand = QLabel(APP_DISPLAY_NAME.upper())
        brand.setStyleSheet("color: #e50914; font-size: 19px; font-weight: bold;")
        header.addWidget(brand)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search channels, movies, series")
        self.search.setClearButtonEnabled(True)
        header.addWidget(self.search, 1)
        self.menu_button = QToolButton()
        self.menu_button.setText("⋮")
        self.menu_button.setToolTip("Menu")
        self.menu_button.setPopupMode(QToolButton.InstantPopup)
        header.addWidget(self.menu_button)
        layout.addLayout(header)

        navigation = QHBoxLayout()
        self.back_button = QPushButton("‹ All categories")
        self.back_button.clicked.connect(lambda: self.category.setCurrentIndex(0))
        self.back_button.hide()
        navigation.addWidget(self.back_button)
        self._buttons = QButtonGroup(self)
        self._buttons.setExclusive(True)
        for label in ("All", "Live TV", "Movies", "Series", "Favorites"):
            button = QPushButton(label)
            button.setCheckable(True)
            button.setChecked(label == "All")
            button.clicked.connect(lambda _checked, kind=label: self._set_kind(kind))
            self._buttons.addButton(button)
            navigation.addWidget(button)
        navigation.addStretch()
        self.sort_selector = QComboBox()
        self.sort_selector.setToolTip("Sort items within each category")
        self.sort_selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.sort_selector.setMinimumContentsLength(12)
        self.sort_selector.setMaximumWidth(170)
        for label, mode in (
            ("Sort: Default order", "disabled"),
            ("Sort: A-Z", "a_z"),
            ("Sort: Z-A", "z_a"),
            ("Sort: Rating high", "rating_desc"),
            ("Sort: Rating low", "rating_asc"),
            ("Sort: Newest first", "newest"),
            ("Sort: Oldest first", "oldest"),
        ):
            self.sort_selector.addItem(label, mode)
        self.category = QComboBox()
        self.category.addItem("All categories", None)
        self.category.currentIndexChanged.connect(self._apply_filters)
        navigation.addWidget(self.category)
        navigation.addWidget(self.sort_selector)
        layout.addLayout(navigation)

        self.canvas = _CategoryCanvas(artwork_cache, self)
        self.canvas.entry_selected.connect(self.entry_selected)
        self.canvas.category_selected.connect(self._open_category)
        self.canvas.entries_download_requested.connect(self.entries_download_requested)
        self.canvas.continue_removal_requested.connect(self.continue_removal_requested)
        layout.addWidget(self.canvas, 1)
        self.sort_selector.currentIndexChanged.connect(self._sorting_selected)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._search_changed)
        self.search.textChanged.connect(lambda: self._search_timer.start())

    def set_catalog(self, categories, entries):
        groups = {}
        self._groups = []
        for kind in ("LIVE", "Movies", "Series"):
            for category in categories.get(kind, []):
                key = (kind, str(category.get("category_id", "")))
                if key in groups:
                    continue
                group = {"key": key, "type": kind,
                         "name": str(category.get("category_name") or "Other"),
                         "items": [], "ordered_items": {}}
                groups[key] = group
                self._groups.append(group)
            for entry in entries.get(kind, []):
                key = (kind, str(entry.get("category_id", "")))
                if key in groups:
                    title = entry.get("name") or entry.get("title") or ""
                    groups[key]["items"].append((entry, normalize_search_text(str(title))))
        self._groups = [group for group in self._groups if group["items"]]
        self._refresh_categories()

    def set_continue(self, entries):
        """Show (kind, entry) pairs in Continue Watching rows above the categories."""
        groups = []
        for kind in ("Movies", "Series"):
            items = [(entry, normalize_search_text(str(entry.get("name") or "")))
                     for item_kind, entry in entries if item_kind == kind]
            if items:
                groups.append({"key": (kind, _CONTINUE), "type": kind,
                               "name": f"Continue Watching · {kind}",
                               "items": items, "ordered_items": {}})

        def signature(rows):
            return [[(item[0].get("name"), item[0].get("_continue")) for item in row["items"]]
                    for row in rows]

        if signature(groups) == signature(self._continue):
            return
        position = self.save_position()
        self._continue = groups
        self._refresh_categories()
        self.restore_position(position)

    def set_recent(self, entries):
        """Show recently watched live catalog entries in their history order."""
        items = [(entry, normalize_search_text(str(entry.get("name") or entry.get("title") or "")))
                 for entry in entries]
        groups = ([{"key": ("LIVE", _RECENT), "type": "LIVE",
                    "name": "Recently Watched", "items": items, "ordered_items": {}}]
                  if items else [])
        if groups == self._recent:
            return
        position = self.save_position()
        self._recent = groups
        self._refresh_categories()
        self.restore_position(position)

    def selected_row_entries(self, kind, entry):
        selected = self.canvas._selected
        if selected is None:
            return [entry]
        row_index, index = selected
        if row_index >= len(self.canvas._rows):
            return [entry]
        row = self.canvas._rows[row_index]
        if (row["type"] != kind or index >= len(row["items"])
                or row["items"][index][0] is not entry):
            return [entry]
        return [item[0] for item in row["items"]]

    def save_position(self):
        canvas = self.canvas
        offsets = {
            canvas._rows[index]["key"]: value for index, value in canvas._offsets.items()
            if index < len(canvas._rows)
        }
        selected = None
        if canvas._selected is not None:
            row, index = canvas._selected
            if row < len(canvas._rows) and index < len(canvas._rows[row]["items"]):
                selected = (canvas._rows[row]["key"], canvas._rows[row]["items"][index][0])
        return canvas.verticalScrollBar().value(), offsets, selected

    def restore_position(self, position):
        scroll, offsets, selected = position
        canvas = self.canvas
        canvas._offsets = {
            index: min(offsets[row["key"]], max(0, len(row["items"]) - 1))
            for index, row in enumerate(canvas._rows) if row["key"] in offsets
        }
        if selected is not None:
            key, entry = selected
            for row_index, row in enumerate(canvas._rows):
                if row["key"] != key:
                    continue
                index = next((i for i, item in enumerate(row["items"]) if item[0] is entry), None)
                if index is not None:
                    canvas._selected = (row_index, index)
                break
        canvas.verticalScrollBar().setValue(scroll)
        canvas.viewport().update()

    def _set_kind(self, kind):
        self._kind = kind
        self._refresh_categories()

    def _refresh_categories(self):
        self.category.blockSignals(True)
        old_key = self.category.currentData()
        self.category.clear()
        self.category.addItem("All categories", None)
        for group in self._shown_groups():
            if self._kind not in ("All", "Favorites", group["type"]):
                if not (self._kind == "Live TV" and group["type"] == "LIVE"):
                    continue
            self.category.addItem(group["name"], group["key"])
        index = 0
        if old_key is not None:
            index = next(
                (i for i in range(1, self.category.count())
                 if tuple(self.category.itemData(i)) == tuple(old_key)),
                0,
            )
        self.category.setCurrentIndex(index)
        self.category.blockSignals(False)
        self._apply_filters()

    def _search_changed(self):
        self._query = normalize_search_text(self.search.text())
        self._apply_filters()

    def set_sort_mode(self, mode):
        if mode not in BROWSE_SORT_MODES:
            raise ValueError("Invalid Browse sorting preference")
        self.sort_selector.blockSignals(True)
        self.sort_selector.setCurrentIndex(self.sort_selector.findData(mode))
        self.sort_selector.blockSignals(False)
        self._apply_filters()

    def _sorting_selected(self):
        self._apply_filters()
        self.sorting_changed.emit(self.sort_selector.currentData())

    def _ordered_items(self, group):
        mode = self.sort_selector.currentData()
        if mode == "disabled":
            return group["items"]
        cache = group["ordered_items"]
        if mode not in cache:
            if mode in ("a_z", "z_a"):
                cache[mode] = sorted(
                    group["items"], key=lambda item: item[1], reverse=mode == "z_a"
                )
            elif mode in ("newest", "oldest"):
                cache[mode] = sorted(
                    group["items"], key=lambda item: provider_added(item[0]),
                    reverse=mode == "newest",
                )
            else:
                indexed = {id(item[0]): item for item in group["items"]}
                ordered = ordered_catalog_entries(
                    (item[0] for item in group["items"]), True,
                    rating_order=2 if mode == "rating_desc" else 3,
                )
                cache[mode] = [indexed[id(entry)] for entry in ordered]
        return cache[mode]

    def _shown_groups(self):
        """Personal rows are part of the All view only, as on Android."""
        return (self._continue + self._recent if self._kind == "All" else []) + self._groups

    def _open_category(self, kind, category_id):
        key = (kind, category_id)
        for index in range(1, self.category.count()):
            if tuple(self.category.itemData(index)) == key:
                self.category.setCurrentIndex(index)
                return

    def _apply_filters(self):
        category = self.category.currentData()
        rows = []
        for group in self._shown_groups():
            if self._kind not in ("All", "Favorites", group["type"]):
                if not (self._kind == "Live TV" and group["type"] == "LIVE"):
                    continue
            if category is not None and tuple(category) != group["key"]:
                continue
            ordered = (group["items"] if group["key"][1] in (_CONTINUE, _RECENT)
                       else self._ordered_items(group))
            items = [
                item for item in ordered
                if (not self._query or self._query in item[1])
                and (self._kind != "Favorites" or item[0].get("favorite"))
            ]
            if items:
                rows.append(dict(group, items=items))
        self.back_button.setVisible(category is not None)
        self.canvas.set_rows(rows, grid=category is not None)
