"""Drag gestures on the video: seek, volume and brightness."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtWidgets import QApplication, QSlider, QWidget

from iptv_player.ui.player_gestures import VideoDragGestures


class VideoDragGestureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        video = QWidget()
        video.resize(1000, 500)
        volume = QSlider()
        volume.setRange(0, 100)
        volume.setValue(50)
        self.window = SimpleNamespace(
            video_frame=video, vol_slider=volume, player=Mock(), _vlc=Mock(),
            seek_slider=Mock(), _show_track_osd=Mock(), _fmt_ms=str)
        self.window.player.get_time.return_value = 100_000
        self.window.player.get_length.return_value = 600_000
        self.window.seek_slider.isEnabled.return_value = True
        self.gestures = VideoDragGestures(self.window)

    def event(self, kind, x, y, held=True):
        position = self.window.video_frame.mapToGlobal(QPoint(x, y))
        return SimpleNamespace(
            type=lambda: kind, globalPos=lambda: position, button=lambda: Qt.LeftButton,
            buttons=lambda: Qt.LeftButton if held else Qt.NoButton)

    def drag(self, start, end, on_video=True):
        self.gestures.handle(self.event(QEvent.MouseButtonPress, *start), on_video)
        self.gestures.handle(self.event(QEvent.MouseMove, *end), False)
        return self.gestures.handle(self.event(QEvent.MouseButtonRelease, *end), False)

    def test_sideways_drag_seeks_once_on_release(self):
        for end, target in (((750, 100), 130_000), ((250, 100), 70_000)):
            self.window.player.set_time.reset_mock()
            self.assertTrue(self.drag((500, 100), end))
            self.window.player.set_time.assert_called_once_with(target)

    def test_live_playback_does_not_seek(self):
        self.window.seek_slider.isEnabled.return_value = False
        self.drag((500, 100), (750, 100))
        self.window.player.set_time.assert_not_called()

    def test_right_half_changes_volume(self):
        self.drag((800, 300), (800, 200))
        self.assertEqual(self.window.vol_slider.value(), 70)
        self.assertEqual(self.gestures.brightness, 1.0)

    def test_left_half_changes_brightness_and_reset_restores_it(self):
        self.drag((200, 100), (200, 300))
        self.assertAlmostEqual(self.gestures.brightness, 0.2)
        self.assertEqual(self.window.vol_slider.value(), 50)
        self.gestures.reset()
        self.assertEqual(self.gestures.brightness, 1.0)

    def test_clicks_and_drags_from_controls_are_ignored(self):
        self.assertFalse(self.drag((500, 100), (502, 101)))
        self.assertFalse(self.drag((800, 300), (800, 100), on_video=False))
        self.assertEqual(self.window.vol_slider.value(), 50)
        self.window.player.set_time.assert_not_called()


if __name__ == "__main__":
    unittest.main()
