"""Non-blocking, sequential media download queue."""

import math
import threading
import time

import requests
from PyQt5.QtCore import QObject, QRunnable, QThreadPool, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QPushButton, QProgressBar, QVBoxLayout,
)

from iptv_player.downloads import DownloadCancelled, download_media


def _format_size(size):
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024


def _format_duration(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


class DownloadSignals(QObject):
    progress = pyqtSignal(object, object)
    finished = pyqtSignal(str, str)


class DownloadWorker(QRunnable):
    def __init__(self, job):
        super().__init__()
        self.job = job
        self.signals = DownloadSignals()

    @pyqtSlot()
    def run(self):
        last_sent_at = None
        last_sent = None
        latest = None

        def report_progress(written, total):
            nonlocal last_sent_at, last_sent, latest
            latest = (written, total)
            now = time.monotonic()
            if (
                last_sent_at is None or now - last_sent_at >= 0.2
                or (total and written >= total)
            ):
                self.signals.progress.emit(written, total)
                last_sent_at = now
                last_sent = latest

        try:
            destination = download_media(
                self.job["url"], self.job["title"], self.job["directory"],
                self.job["user_agent"], self.job["cancelled"],
                report_progress,
            )
        except DownloadCancelled:
            self.signals.finished.emit("Cancelled", "")
        except requests.HTTPError as error:
            if self.job["cancelled"].is_set():
                self.signals.finished.emit("Cancelled", "")
            else:
                status = getattr(error.response, "status_code", "unknown")
                self.signals.finished.emit("Failed", f"Provider HTTP error: {status}")
        except requests.RequestException:
            if self.job["cancelled"].is_set():
                self.signals.finished.emit("Cancelled", "")
            else:
                self.signals.finished.emit("Failed", "Network error while downloading.")
        except (OSError, ValueError) as error:
            self.signals.finished.emit("Failed", str(error))
        else:
            if latest is not None and latest != last_sent:
                self.signals.progress.emit(*latest)
            self.signals.finished.emit("Completed", destination)


class DownloadsDialog(QDialog):
    """Keep downloads available when the queue window is hidden."""

    download_completed = pyqtSignal(str, str, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Downloads")
        self.resize(620, 360)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.jobs = []
        self.current = None
        self.worker = None

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Downloads run one at a time."))
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        layout.addWidget(self.list)
        self.progress = QProgressBar()
        self.progress.setFormat("No active download")
        layout.addWidget(self.progress)
        self.metrics = QLabel("No active download")
        self.metrics.setWordWrap(True)
        layout.addWidget(self.metrics)
        self.metrics_timer = QTimer(self)
        self.metrics_timer.setInterval(1000)
        self.metrics_timer.timeout.connect(self._sample_speed)
        buttons = QHBoxLayout()
        self.cancel_button = QPushButton("Cancel selected")
        self.cancel_button.clicked.connect(self.cancel_selected)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch()
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.close)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

    def add_downloads(self, records, directory, user_agent, account_id):
        for title, url, content_type, stream_id in records:
            item = QListWidgetItem()
            job = {
                "title": title, "url": url, "directory": directory,
                "user_agent": user_agent, "cancelled": threading.Event(),
                "state": "Queued", "item": item, "written": 0, "total": 0,
                "account_id": account_id, "content_type": content_type,
                "stream_id": stream_id,
            }
            self.jobs.append(job)
            self.list.addItem(item)
            self._update_item(job)
        self._start_next()

    @staticmethod
    def _update_item(job, detail=""):
        job["item"].setText(f'{job["title"]} — {job["state"]}')
        job["item"].setToolTip(detail)

    def _start_next(self):
        if self.current is not None:
            return
        job = next((job for job in self.jobs if job["state"] == "Queued"), None)
        if job is None:
            self.metrics_timer.stop()
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.progress.setFormat("No active download")
            self.metrics.setText("No active download")
            return
        self.current = job
        job["state"] = "Downloading"
        self._update_item(job)
        self.progress.setRange(0, 0)
        self.progress.setFormat("Downloading…")
        self._started_at = self._last_sample_at = time.monotonic()
        self._last_sample_bytes = 0
        self._speed = None
        self._render_metrics(self._started_at)
        self.metrics_timer.start()
        worker = DownloadWorker(job)
        self.worker = worker
        worker.signals.progress.connect(self._progress)
        worker.signals.finished.connect(self._finished)
        self.pool.start(worker)

    @pyqtSlot(object, object)
    def _progress(self, written, total):
        self.current["written"] = written
        self.current["total"] = total
        if total:
            self.progress.setRange(0, 100)
            self.progress.setValue(min(100, int(written * 100 / total)))
            self.progress.setFormat("%p%")
        else:
            self.progress.setRange(0, 0)
            self.progress.setFormat("Downloading…")
        self._render_metrics(time.monotonic())

    def _sample_speed(self):
        if self.current is None:
            return
        now = time.monotonic()
        elapsed = now - self._last_sample_at
        if elapsed <= 0:
            return
        written = self.current["written"]
        self._speed = max(0, written - self._last_sample_bytes) / elapsed
        self._last_sample_at = now
        self._last_sample_bytes = written
        self._render_metrics(now)

    def _render_metrics(self, now):
        written = self.current["written"]
        total = self.current["total"]
        size = _format_size(total) if total else "Unknown"
        speed = f"{_format_size(self._speed)}/s" if self._speed is not None else "Calculating..."
        remaining = "Unknown"
        if total and self._speed:
            remaining = _format_duration(math.ceil(max(0, total - written) / self._speed))
        self.metrics.setText(
            f"Downloaded: {_format_size(written)} / {size}  |  Speed: {speed}"
            f"  |  Remaining: {remaining}  |  Elapsed: {_format_duration(now - self._started_at)}"
        )

    @pyqtSlot(str, str)
    def _finished(self, state, detail):
        job = self.current
        job["state"] = state
        self._update_item(job, detail)
        if state == "Failed":
            job["item"].setText(f'{job["title"]} — Failed: {detail}')
        elif state == "Completed" and job["written"]:
            job["item"].setText(
                f'{job["title"]} — Completed ({_format_size(job["written"])})'
            )
        if state == "Completed":
            self.download_completed.emit(
                job["account_id"], job["content_type"], job["stream_id"], detail
            )
        self.current = None
        self.worker = None
        self._start_next()

    def cancel_selected(self):
        selected = set(self.list.row(item) for item in self.list.selectedItems())
        for index, job in enumerate(self.jobs):
            if index in selected and job["state"] in ("Queued", "Downloading"):
                job["cancelled"].set()
                if job["state"] == "Queued":
                    job["state"] = "Cancelled"
                    self._update_item(job)
                else:
                    job["item"].setText(f'{job["title"]} — Cancelling…')
        self._start_next()

    def cancel_all(self):
        self.list.selectAll()
        self.cancel_selected()

    def has_active_downloads(self):
        return self.current is not None or any(
            job["state"] == "Queued" for job in self.jobs
        )
