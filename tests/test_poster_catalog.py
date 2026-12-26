import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QByteArray, QBuffer, QIODevice, QSize, Qt
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QApplication, QListWidget, QListWidgetItem

from iptv_player.ui.poster_catalog import (
    PosterCache, PosterDelegate, _ArtworkRequest, poster_url,
)


class PosterCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_selects_provider_artwork_without_treating_local_paths_as_urls(self):
        self.assertEqual(poster_url({"stream_icon": "https://example.test/cover.jpg"}),
                         "https://example.test/cover.jpg")
        self.assertEqual(poster_url({"info": {"movie_image": "https://example.test/ep.jpg"}}),
                         "https://example.test/ep.jpg")
        self.assertEqual(poster_url({"tvg-logo": "https://example.test/channel.png"}),
                         "https://example.test/channel.png")
        self.assertEqual(poster_url({"cover": "C:\\private.jpg"}), "")

    def test_visible_requests_are_bounded_and_failures_are_cached(self):
        cache = PosterCache(lambda: "player")
        cache._pool = Mock()
        urls = [f"https://example.test/{number}.jpg" for number in range(6)]
        for url in urls:
            self.assertIsNone(cache.image(url))
        self.assertEqual(cache._pool.start.call_count, 4)
        cache._finished(urls[0], QImage())
        self.assertIsNone(cache.image(urls[0]))
        self.assertEqual(cache._pool.start.call_count, 4)
        cache.image(urls[4])
        self.assertEqual(cache._pool.start.call_count, 5)

    @patch("iptv_player.ui.poster_catalog.requests.get")
    def test_artwork_is_decoded_and_downscaled(self, get):
        image = QImage(600, 900, QImage.Format_RGB32)
        image.fill(Qt.red)
        data = QByteArray()
        buffer = QBuffer(data)
        self.assertTrue(buffer.open(QIODevice.WriteOnly))
        self.assertTrue(image.save(buffer, "PNG"))
        response = get.return_value.__enter__.return_value
        response.iter_content.return_value = [bytes(data)]
        request = _ArtworkRequest("https://example.test/image.png", "player")
        result = []
        request.signals.finished.connect(lambda _url, decoded: result.append(decoded))
        request.run()
        self.assertEqual(result[0].size(), QSize(288, 432))

    def test_missing_artwork_paints_a_fixed_size_fallback(self):
        cache = PosterCache(lambda: "player")
        widget = QListWidget()
        delegate = PosterDelegate(cache, widget)
        widget.setItemDelegate(delegate)
        item = QListWidgetItem("Example movie")
        item.setData(Qt.UserRole, {})
        widget.addItem(item)
        widget.resize(200, 300)
        widget.show()
        self.app.processEvents()
        image = QImage(widget.size(), QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        widget.render(image)
        self.assertEqual(widget.sizeHintForRow(0), 270)
        self.assertNotEqual(image.pixelColor(20, 20).alpha(), 0)
        widget.close()


if __name__ == "__main__":
    unittest.main()
