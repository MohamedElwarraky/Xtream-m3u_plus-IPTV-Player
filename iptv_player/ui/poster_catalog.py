"""Poster cards and bounded, asynchronous artwork loading for catalog lists."""

from collections import OrderedDict
import logging
import time

import requests
from PyQt5.QtCore import (
    QByteArray, QBuffer, QIODevice, QObject, QRunnable, QRect, QSize, Qt,
    QThreadPool, pyqtSignal, pyqtSlot,
)
from PyQt5.QtGui import QColor, QFont, QImage, QImageReader, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import QStyle, QStyledItemDelegate

from iptv_player.provider.client import provider_headers


_MAX_ARTWORK_BYTES = 3 * 1024 * 1024
_MAX_ARTWORK_SECONDS = 15
_MAX_CACHED_ARTWORK = 192
_MAX_ACTIVE_REQUESTS = 4
_CARD_SIZE = QSize(160, 270)


def poster_url(entry):
    """Return a provider poster URL for a movie, show, or episode."""
    if not isinstance(entry, dict):
        return ""
    episode_info = entry.get("info")
    sources = (entry, episode_info if isinstance(episode_info, dict) else {})
    for source in sources:
        for key in ("stream_icon", "cover", "movie_image", "tvg-logo"):
            value = source.get(key)
            if isinstance(value, str) and value.strip().lower().startswith(
                ("http://", "https://")
            ):
                return value.strip()
    return ""


class _ArtworkSignals(QObject):
    finished = pyqtSignal(str, QImage)


class _ArtworkRequest(QRunnable):
    def __init__(self, url, user_agent):
        super().__init__()
        self.url = url
        self.user_agent = user_agent
        self.signals = _ArtworkSignals()

    @pyqtSlot()
    def run(self):
        image = QImage()
        try:
            started = time.monotonic()
            with requests.get(
                self.url, headers=provider_headers(self.user_agent),
                stream=True, timeout=(3, 8),
            ) as response:
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    if time.monotonic() - started > _MAX_ARTWORK_SECONDS:
                        raise ValueError("Artwork request exceeded its time limit")
                    content.extend(chunk)
                    if len(content) > _MAX_ARTWORK_BYTES:
                        raise ValueError("Artwork exceeds the size limit")

            buffer = QBuffer()
            buffer.setData(QByteArray(bytes(content)))
            if not buffer.open(QIODevice.ReadOnly):
                raise ValueError("Artwork could not be opened")
            reader = QImageReader(buffer)
            reader.setAutoTransform(True)
            source_size = reader.size()
            if source_size.isValid():
                reader.setScaledSize(
                    source_size.scaled(QSize(288, 432), Qt.KeepAspectRatio)
                )
            image = reader.read()
            if image.isNull():
                raise ValueError("Artwork could not be decoded")
        except (requests.RequestException, OSError, ValueError) as error:
            logging.warning("Catalog artwork unavailable: %s", type(error).__name__)
        self.signals.finished.emit(self.url, image)


class PosterCache(QObject):
    """Cache decoded artwork and request at most four visible images at a time."""

    image_ready = pyqtSignal()

    def __init__(self, user_agent, parent=None):
        super().__init__(parent)
        self._user_agent = user_agent
        self._images = OrderedDict()
        self._active = {}
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(_MAX_ACTIVE_REQUESTS)

    def image(self, url):
        if not url:
            return None
        if url in self._images:
            self._images.move_to_end(url)
            return self._images[url]
        if url not in self._active and len(self._active) < _MAX_ACTIVE_REQUESTS:
            request = _ArtworkRequest(url, self._user_agent())
            request.signals.finished.connect(self._finished)
            self._active[url] = request
            self._pool.start(request)
        return None

    @pyqtSlot(str, QImage)
    def _finished(self, url, image):
        self._active.pop(url, None)
        self._images[url] = QPixmap.fromImage(image) if not image.isNull() else None
        self._images.move_to_end(url)
        while len(self._images) > _MAX_CACHED_ARTWORK:
            self._images.popitem(last=False)
        self.image_ready.emit()


class PosterDelegate(QStyledItemDelegate):
    """Paint visible catalog entries as fixed-size, accessible poster cards."""

    def __init__(self, artwork_cache, parent=None):
        super().__init__(parent)
        self._artwork_cache = artwork_cache

    def sizeHint(self, option, index):
        return QSize(_CARD_SIZE)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        card = option.rect.adjusted(4, 4, -4, -4)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        painter.setBrush(QColor("#181818"))
        painter.setPen(QPen(QColor("#E50914" if selected else "#555555" if hovered else "#181818"), 2))
        painter.drawRoundedRect(card, 5, 5)

        poster = QRect(card.left() + 4, card.top() + 4, 144, 216)
        painter.fillRect(poster, QColor("#292929"))
        entry = index.data(Qt.UserRole)
        image = self._artwork_cache.image(poster_url(entry))
        title = str(index.data(Qt.DisplayRole) or "")
        if image is not None:
            fitted = image.size().scaled(poster.size(), Qt.KeepAspectRatio)
            target = QRect(
                poster.center().x() - fitted.width() // 2,
                poster.center().y() - fitted.height() // 2,
                fitted.width(), fitted.height(),
            )
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(target, image)
        else:
            initials = "".join(word[0] for word in title.split()[:2]).upper()
            font = QFont(option.font)
            font.setPointSize(max(14, font.pointSize() + 6))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor("#AAAAAA"))
            painter.drawText(poster, Qt.AlignCenter, initials or "?")

        painter.setFont(option.font)
        painter.setPen(QColor("#FFFFFF"))
        title_rect = QRect(card.left() + 5, poster.bottom() + 4, card.width() - 10, 34)
        painter.drawText(title_rect, Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, title)
        painter.restore()
