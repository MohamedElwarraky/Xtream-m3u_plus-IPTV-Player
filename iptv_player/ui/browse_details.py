"""Android-style details for titles opened from Browse."""

from PyQt5.QtCore import QRect, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter
from PyQt5.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMenu, QPushButton, QScrollArea, QStyledItemDelegate, QStyle, QVBoxLayout, QWidget,
)

from iptv_player.programme_info import metadata_value
from iptv_player.storage.history import continue_target
from iptv_player.ui.poster_catalog import poster_url
from iptv_player.utils.sorting import ordered_season_keys


def _progress_text(entry):
    try:
        position = max(0, int(entry.get("position_ms", 0)))
        duration = max(0, int(entry.get("duration_ms", 0)))
    except (AttributeError, TypeError, ValueError):
        return ""
    if duration and position >= duration * 0.95:
        return "Watched"
    if position < 1000:
        return ""

    def clock(value):
        hours, remainder = divmod(value // 1000, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"

    if duration:
        return f"Stopped at {clock(position)} of {clock(duration)} ({min(100, position * 100 // duration)}%)"
    return f"Stopped at {clock(position)}"


class _EpisodeDelegate(QStyledItemDelegate):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.dialog = dialog

    def sizeHint(self, option, index):
        return QSize(0, 90)

    def paint(self, painter: QPainter, option, index):
        episode = index.data(Qt.UserRole) or {}
        painter.save()
        painter.fillRect(option.rect, QColor(
            ("#404040" if self.dialog._dark else "#d5d5d5")
            if option.state & QStyle.State_Selected else
            ("#181818" if self.dialog._dark else "#f5f5f5")
        ))
        poster = QRect(option.rect.left() + 6, option.rect.top() + 5, 120, 78)
        painter.fillRect(poster, QColor("#2a2a2a" if self.dialog._dark else "#e2e2e2"))
        image = self.dialog._artwork.image(poster_url(episode))
        if image is not None:
            size = image.size().scaled(poster.size(), Qt.KeepAspectRatio)
            target = QRect(poster.center().x() - size.width() // 2,
                           poster.center().y() - size.height() // 2,
                           size.width(), size.height())
            painter.drawPixmap(target, image)
        else:
            painter.setPen(QColor("#b3b3b3" if self.dialog._dark else "#606060"))
            painter.drawText(poster, Qt.AlignCenter, "▶")
        x = poster.right() + 12
        width = max(0, option.rect.right() - x - 6)
        title_font = QFont(option.font)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor("#ffffff" if self.dialog._dark else "#181818"))
        title = str(episode.get("title") or episode.get("name") or "Episode")
        painter.drawText(QRect(x, option.rect.top() + 5, width, 25),
                         Qt.AlignVCenter, painter.fontMetrics().elidedText(title, Qt.ElideRight, width))
        painter.setFont(option.font)
        painter.setPen(QColor("#b3b3b3" if self.dialog._dark else "#606060"))
        info = episode.get("info")
        if not isinstance(info, dict):
            info = {}
        number = episode.get("episode_num") or episode.get("episode_number") or ""
        subtitle = f"S{self.dialog.season.currentData()} E{number}" if number else ""
        duration = info.get("duration") or episode.get("duration") or ""
        painter.drawText(QRect(x, option.rect.top() + 31, width, 22),
                         Qt.AlignVCenter, "  •  ".join(str(part) for part in (subtitle, duration) if part))
        painter.setPen(QColor("#e50914"))
        progress = _progress_text(self.dialog._history.get(f"Series:{episode.get('id')}", {}))
        painter.drawText(QRect(x, option.rect.top() + 55, width, 22), Qt.AlignVCenter, progress)
        painter.restore()


class _EpisodeList(QListWidget):
    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and self.currentItem() is not None:
            self.itemClicked.emit(self.currentItem())
            e.accept()
            return
        super().keyPressEvent(e)


class BrowseDetailsDialog(QDialog):
    play_requested = pyqtSignal(object, object)
    favorite_requested = pyqtSignal()
    download_requested = pyqtSignal(object)
    episode_download_requested = pyqtSignal(object, object)
    continue_requested = pyqtSignal(object, object)

    def __init__(self, kind, entry, artwork, history=(), dark=True, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.entry = entry
        self._artwork = artwork
        self._artwork_url = poster_url(entry)
        self._seasons = {}
        self._history_order = list(history)
        self._history = {item.get("key"): item for item in self._history_order}
        self._dark = dark
        self.category = ""
        self.setWindowTitle(entry.get("name") or entry.get("title") or kind)
        self.resize(820, 650)
        self.setWindowModality(Qt.NonModal)
        background, text, controls, hover, outline = (
            ("#181818", "#ffffff", "#2a2a2a", "#404040", "#ffffff") if dark else
            ("#f5f5f5", "#181818", "#e2e2e2", "#d0d0d0", "#181818")
        )
        self.setStyleSheet(f"""
            QDialog, QWidget {{ background: {background}; color: {text}; }}
            QPushButton, QComboBox {{ background: {controls}; border: 0;
                border-radius: 20px; padding: 10px 18px; }}
            QPushButton:hover, QComboBox:hover {{ background: {hover}; }}
            QPushButton:focus, QComboBox:focus, QListWidget:focus {{
                border: 2px solid {outline}; }}
            QListWidget {{ background: {background}; border: 0; }}
            QListWidget::item {{ padding: 12px; }}
            QListWidget::item:selected {{ background: {hover}; }}
        """)

        outer = QVBoxLayout(self)
        if kind == "Series":
            # Outside the scroll area, so it stays in view while episodes are scrolled.
            self._continue_target = None
            self.continue_button = QPushButton()
            self.continue_button.setStyleSheet("background: #e50914; color: white;")
            self.continue_button.setAutoDefault(False)
            self.continue_button.clicked.connect(
                lambda: self.continue_requested.emit(*self._continue_target)
            )
            self.continue_button.hide()
            outer.addWidget(self.continue_button)
        scroll = QScrollArea()
        self._scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(16, 16, 16, 16)

        self.poster = QLabel()
        self.poster.setAlignment(Qt.AlignCenter)
        self.poster.setMinimumSize(120, 180)
        self.poster.setMaximumHeight(300 if kind == "Series" else 180)
        self.title = QLabel(self.windowTitle())
        self.title.setWordWrap(True)
        self.title.setStyleSheet("font-size: 21px; font-weight: bold;")
        self.meta = QLabel()
        self.meta.setWordWrap(True)
        self.meta.setStyleSheet("color: #b3b3b3;" if dark else "color: #606060;")
        self.progress = QLabel()
        self.progress.setStyleSheet("color: #e50914;")
        self.description = QLabel("Loading…")
        self.description.setWordWrap(True)
        self.cast = QLabel()
        self.cast.setWordWrap(True)
        self.director = QLabel()
        self.director.setWordWrap(True)
        for label in (self.title, self.meta, self.description, self.cast, self.director):
            label.setTextFormat(Qt.PlainText)
        if kind == "Movies":
            top = QHBoxLayout()
            self.poster.setFixedWidth(120)
            top.addWidget(self.poster)
            heading = QVBoxLayout()
            heading.addWidget(self.title)
            heading.addWidget(self.meta)
            heading.addWidget(self.progress)
            heading.addStretch()
            top.addLayout(heading, 1)
            layout.addLayout(top)
        else:
            layout.addWidget(self.poster)
            layout.addWidget(self.title)
            layout.addWidget(self.meta)
            layout.addWidget(self.description)

        actions = QHBoxLayout()
        if kind == "Movies":
            self.play_button = QPushButton("▶ Play")
            self.play_button.setStyleSheet("background: #e50914; color: white;")
            self.play_button.clicked.connect(lambda: self.play_requested.emit(None, None))
            actions.addWidget(self.play_button)
        else:
            self.season = QComboBox()
            self.season.currentIndexChanged.connect(self._show_season)
            actions.addWidget(self.season)
        self.favorite = QPushButton()
        self.set_favorite(bool(entry.get("favorite")))
        self.favorite.clicked.connect(self.favorite_requested.emit)
        actions.addWidget(self.favorite)
        self.download = QPushButton("Download")
        if kind == "Movies":
            self.download.clicked.connect(lambda: self.download_requested.emit(None))
        else:
            menu = QMenu(self.download)
            menu.addAction("Selected season", lambda: self.download_requested.emit(self.season.currentData()))
            menu.addAction("All seasons", lambda: self.download_requested.emit(None))
            self.download.setMenu(menu)
        actions.addWidget(self.download)
        layout.addLayout(actions)
        if kind == "Movies":
            layout.addWidget(self.description)
            layout.addWidget(self.cast)
            layout.addWidget(self.director)
        if kind == "Series":
            self.episodes = _EpisodeList()
            self.episodes.setMinimumHeight(200)
            self.episodes.setItemDelegate(_EpisodeDelegate(self))
            self.episodes.itemClicked.connect(self._play_episode)
            self.episodes.setContextMenuPolicy(Qt.CustomContextMenu)
            self.episodes.customContextMenuRequested.connect(self._episode_menu)
            artwork.image_ready.connect(self.episodes.viewport().update)
            layout.addWidget(self.episodes, 1)
            layout.addWidget(self.cast)
            layout.addWidget(self.director)
        layout.addStretch()
        scroll.setWidget(body)
        outer.addWidget(scroll)
        artwork.image_ready.connect(self._update_artwork)
        self._update_artwork()
        self.set_history(history)

    def set_favorite(self, favorite):
        self.favorite.setText("✓ My List" if favorite else "+ My List")

    def set_history(self, entries):
        entries = list(entries)
        self._history = {item.get("key"): item for item in entries}
        self._history_order = entries
        if self.kind == "Movies":
            self.progress.setText(_progress_text(self._history.get(f"Movies:{self.entry.get('stream_id')}", {})))
        elif hasattr(self, "episodes"):
            self._update_continue()
            self.episodes.viewport().update()

    def all_episodes(self):
        """Return (season, episode) pairs of the whole series in viewing order."""
        return [(season, episode) for season in ordered_season_keys(self._seasons)
                for episode in self._seasons[season]]

    def _update_continue(self):
        episodes = self.all_episodes()
        _last, target = continue_target(episodes, self._history_order)
        if target is None:
            self._continue_target = None
            self.continue_button.hide()
            return
        season, episode = episodes[target]
        self._continue_target = (episode, season)
        number = episode.get("episode_num") or episode.get("episode_number")
        label = f"S{season} E{number}" if number else str(episode.get("title") or "")
        self.continue_button.setText(f"▶ Continue {label}")
        self.continue_button.show()

    def _show_watched(self):
        """Open the season watched last with that episode selected and in view."""
        episodes = self.all_episodes()
        last, target = continue_target(episodes, self._history_order)
        if last is None:
            return
        season, episode = episodes[target if target is not None else last]
        self.season.setCurrentIndex(self.season.findData(season))
        self.episodes.setCurrentRow(self._seasons[season].index(episode))
        QTimer.singleShot(0, self._scroll_to_selected)

    def _scroll_to_selected(self):
        item = self.episodes.currentItem()
        if item is None:
            return
        self.episodes.scrollToItem(item, QListWidget.PositionAtCenter)
        self._scroll.ensureWidgetVisible(self.episodes, 0, 0)
        self.continue_button.setFocus()

    def _update_artwork(self):
        image = self._artwork.image(self._artwork_url)
        if image is None:
            self.poster.setText("".join(word[0] for word in self.windowTitle().split()[:2]).upper())
        else:
            self.poster.setPixmap(image.scaled(
                self.poster.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
            ))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_artwork()

    def show_movie(self, info, data):
        sources = (info, data, self.entry)
        self._show_info(sources)

    def show_series(self, info, seasons):
        self._show_info((info, self.entry))
        self._seasons = seasons
        self.season.clear()
        for season in ordered_season_keys(seasons):
            self.season.addItem(f"Season {season} ({len(seasons[season])})", season)
        if not seasons:
            self.description.setText(self.description.text() + "\n\nNo episodes available")
        self._update_continue()
        self._show_watched()

    def show_error(self):
        self.description.setText("Could not load details. Try again.")

    def _show_info(self, sources):
        value = lambda *keys: metadata_value(sources, *keys)
        title = value("name", "title")
        if title:
            self.title.setText(str(title))
        details = [str(item) for item in (
            value("rating"), value("releasedate", "releaseDate", "release_date"),
            value("duration", "episode_run_time"), value("genre"),
        ) if item]
        if self.category:
            details.append("Category: " + self.category)
        self.meta.setText("  •  ".join(details))
        self.description.setText(str(value("description", "plot") or "Not provided by the server"))
        self.cast.setText("Actors: " + str(value("actors", "cast") or "Not provided by the server"))
        self.director.setText("Director: " + str(value("director") or "Not provided by the server"))
        artwork = value("movie_image", "cover", "stream_icon")
        if artwork:
            self._artwork_url = poster_url({"cover": str(artwork)})
            self._update_artwork()

    def _show_season(self):
        self.episodes.clear()
        season = self.season.currentData()
        for episode in self._seasons.get(season, []):
            item = QListWidgetItem(str(episode.get("title") or episode.get("name") or "Episode"))
            item.setData(Qt.UserRole, episode)
            self.episodes.addItem(item)

    def _play_episode(self, item):
        self.play_requested.emit(item.data(Qt.UserRole), self.season.currentData())

    def _episode_menu(self, position):
        item = self.episodes.itemAt(position)
        if item is None:
            return
        menu = QMenu(self)
        action = menu.addAction("Download episode")
        if menu.exec_(self.episodes.viewport().mapToGlobal(position)) is action:
            self.episode_download_requested.emit(item.data(Qt.UserRole), self.season.currentData())
