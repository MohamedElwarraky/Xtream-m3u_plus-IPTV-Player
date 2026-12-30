"""Drag gestures on the video, matching the Android player's swipes."""

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtWidgets import QApplication

SWIPE_SEEK_MS = 120_000  # A drag across the whole video
DEFAULT_BRIGHTNESS = 1.0  # Shown as 0% to 200%


class VideoDragGestures:
    """Drag sideways to seek, up or down for volume (right half) and brightness (left half)."""

    def __init__(self, window):
        self.window = window
        self.brightness = DEFAULT_BRIGHTNESS
        self._origin = None
        self._mode = None
        self._start_value = 0
        self._seek_target = None

    def handle(self, event, on_video):
        """Follow a left-button drag that starts on the video. True while dragging."""
        kind = event.type()
        if kind == QEvent.MouseButtonPress:
            if on_video and event.button() == Qt.LeftButton:
                self._origin = event.globalPos()
                self._mode = None
        elif kind == QEvent.MouseMove and self._origin is not None:
            if not event.buttons() & Qt.LeftButton:
                self._origin = self._mode = None  # The release happened elsewhere
                return False
            self._move(event.globalPos())
            return self._mode is not None
        elif kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            dragged = self._mode is not None
            if self._mode == "seek" and self._seek_target is not None:
                self.window.player.set_time(self._seek_target)
            self._origin = self._mode = self._seek_target = None
            return dragged
        return False

    def _move(self, position):
        window = self.window
        dx = position.x() - self._origin.x()
        dy = position.y() - self._origin.y()
        video = window.video_frame
        if self._mode is None:
            if max(abs(dx), abs(dy)) < QApplication.startDragDistance() * 2:
                return
            if abs(dx) > abs(dy):
                self._mode = "seek"
                self._seek_target = None
                self._start_value = window.player.get_time() if window.seek_slider.isEnabled() else -1
            elif video.mapFromGlobal(self._origin).x() > video.width() / 2:
                self._mode = "volume"
                self._start_value = window.vol_slider.value()
            else:
                self._mode = "brightness"
                self._start_value = self.brightness

        amount = -dy / max(1, video.height())
        if self._mode == "seek":
            self._preview_seek(dx / max(1, video.width()))
        elif self._mode == "volume":
            window.vol_slider.setValue(max(0, min(100, round(self._start_value + amount * 100))))
            window._show_track_osd(f"Volume: {window.vol_slider.value()}%")
        else:
            self.set_brightness(self._start_value + amount * 2)
            window._show_track_osd(f"Brightness: {round(self.brightness * 100)}%")

    def _preview_seek(self, share):
        window = self.window
        length = window.player.get_length()
        if self._start_value < 0 or length <= 0:
            return
        target = max(0, min(length, int(self._start_value + share * SWIPE_SEEK_MS)))
        self._seek_target = target
        change = target - self._start_value
        sign = "-" if change < 0 else "+"
        window._show_track_osd(
            f"{sign}{window._fmt_ms(abs(change))}  •  "
            f"{window._fmt_ms(target)} / {window._fmt_ms(length)}"
        )

    def set_brightness(self, value):
        self.brightness = max(0.0, min(2.0, value))
        self.apply_brightness()

    def apply_brightness(self):
        options = self.window._vlc.VideoAdjustOption
        self.window.player.video_set_adjust_int(options.Enable, 1)
        # libVLC adds (value - 1) * 255 to every pixel, so only half its range is usable.
        self.window.player.video_set_adjust_float(options.Brightness, 0.5 + self.brightness / 2)

    def reset(self):
        self._origin = self._mode = self._seek_target = None
        if self.brightness != DEFAULT_BRIGHTNESS:
            self.set_brightness(DEFAULT_BRIGHTNESS)
