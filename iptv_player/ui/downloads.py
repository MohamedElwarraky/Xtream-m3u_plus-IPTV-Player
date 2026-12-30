"""Non-blocking, sequential media download queue."""

import configparser
import errno
import json
import math
import os
import re
import threading
import time
from urllib.parse import urlsplit

import requests
from PyQt5.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QProgressBar, QVBoxLayout,
)

from iptv_player.config.preferences import load_download_sort, save_download_sort
from iptv_player.download_links import download_tag
from iptv_player.downloads import (
    DownloadCancelled, download_media, filesystem_path, media_download_target,
)
from iptv_player.storage.downloads import claim_download_name, delete_download_file, scan_download_folder
from iptv_player.storage.json_file import write_json_file
from iptv_player.utils.search import normalize_search_text


_LIBRARY_SORTS = (
    ("Folder", "folder"), ("Name (A-Z)", "name_asc"), ("Name (Z-A)", "name_desc"),
    ("Newest first", "newest"), ("Oldest first", "oldest"), ("Largest first", "largest"),
)


def _library_name(entry):
    stem = os.path.splitext(os.path.basename(entry["path"]))[0]
    return re.sub(r"\s*\[(?:movie|series)-\d+-[0-9a-f]+\]", "", stem).strip()


def _natural_name(name):
    return re.sub(r"\d+", lambda match: match.group().zfill(8), normalize_search_text(name))


def _sort_library(entries, mode):
    by_folder = sorted(entries, key=lambda entry: (
        _natural_name(os.path.dirname(entry["relative"])), _natural_name(_library_name(entry))
    ))
    if mode in ("name_asc", "name_desc"):
        return sorted(by_folder, key=lambda entry: _natural_name(_library_name(entry)),
                      reverse=mode == "name_desc")
    if mode in ("newest", "oldest"):
        return sorted(by_folder, key=lambda entry: entry["modified"], reverse=mode == "newest")
    if mode == "largest":
        return sorted(by_folder, key=lambda entry: entry["size"], reverse=True)
    return by_folder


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
    resumed = pyqtSignal(object)
    finished = pyqtSignal(str, str)


class ScanSignals(QObject):
    finished = pyqtSignal(str, object, str)


class DownloadScanWorker(QRunnable):
    def __init__(self, directory, names_file=None, old_names_file=None):
        super().__init__()
        self.directory = directory
        self.names_file = names_file
        self.old_names_file = old_names_file
        self.signals = ScanSignals()

    @pyqtSlot()
    def run(self):
        try:
            result = scan_download_folder(self.directory, self.names_file, self.old_names_file)
        except (OSError, ValueError):
            self.signals.finished.emit(self.directory, None, "The download folder could not be scanned.")
        else:
            self.signals.finished.emit(self.directory, result, "")


class DeleteSignals(QObject):
    finished = pyqtSignal(str, str)


class DeleteDownloadWorker(QRunnable):
    def __init__(self, directory, filename):
        super().__init__()
        self.directory = directory
        self.filename = filename
        self.signals = DeleteSignals()

    @pyqtSlot()
    def run(self):
        try:
            delete_download_file(self.directory, self.filename)
        except (OSError, ValueError):
            self.signals.finished.emit(self.filename, "The selected file could not be deleted.")
        else:
            self.signals.finished.emit(self.filename, "")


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

        def stopped():
            return "Paused" if self.job.get("pause") and self.job["pause"].is_set() else "Cancelled"

        def report_progress(written, total):
            nonlocal last_sent_at, last_sent, latest
            latest = (written, total)
            now = time.monotonic()
            if (
                last_sent_at is None or now - last_sent_at >= 0.2
                or (total and written >= total)
            ):
                if last_sent_at is None:
                    self.signals.resumed.emit(written)
                self.signals.progress.emit(written, total)
                last_sent_at = now
                last_sent = latest

        try:
            directory = self.job["directory"]
            options = {}
            if self.job.get("pause") is not None:
                options["preserve_partial"] = self.job["pause"]
            metadata = self.job.get("metadata")
            if metadata is not None:
                if not os.path.isdir(filesystem_path(directory)):
                    raise OSError("The download folder is unavailable.")
                directory, filename = media_download_target(
                    directory, self.job["url"], metadata["title"],
                    self.job["content_type"], self.job["stream_id"], metadata,
                )
                os.makedirs(filesystem_path(directory), exist_ok=True)
                if self.job.get("names_file"):
                    tag = download_tag(
                        "movie" if self.job["content_type"] == "Movies" else "series",
                        self.job["stream_id"], self.job["url"],
                    )
                    filename = claim_download_name(
                        self.job["names_file"], self.job["directory"], directory, filename, tag,
                    )
                options["filename"] = filename
            destination = download_media(
                self.job["url"], self.job["title"], directory,
                self.job["user_agent"], self.job["cancelled"],
                report_progress, **options,
            )
        except DownloadCancelled:
            self.signals.finished.emit(stopped(), "")
        except requests.HTTPError as error:
            if self.job["cancelled"].is_set():
                self.signals.finished.emit(stopped(), "")
            else:
                status = getattr(error.response, "status_code", "unknown")
                self.signals.finished.emit("Failed", f"Provider HTTP error: {status}")
        except requests.RequestException:
            if self.job["cancelled"].is_set():
                self.signals.finished.emit(stopped(), "")
            else:
                self.signals.finished.emit("Failed", "Network error while downloading.")
        except OSError as error:
            if self.job["cancelled"].is_set():
                self.signals.finished.emit(stopped(), "")
                return
            if error.errno == errno.ENOSPC:
                message = "Storage is full."
            elif error.__cause__ is not None:
                message = "Network error while downloading; the partial file was kept."
            else:
                message = "The download folder is unavailable or could not be written."
            self.signals.finished.emit("Failed", message)
        except ValueError as error:
            self.signals.finished.emit("Failed", str(error))
        else:
            if latest is not None and latest != last_sent:
                self.signals.progress.emit(*latest)
            self.signals.finished.emit("Completed", destination)


class DownloadsDialog(QDialog):
    """Keep downloads available when the queue window is hidden."""

    download_completed = pyqtSignal(str, str, str, str)
    exit_ready = pyqtSignal()
    refresh_requested = pyqtSignal()
    choose_folder_requested = pyqtSignal()
    play_requested = pyqtSignal(str, str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Downloads")
        self.resize(720, 650)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.jobs = []
        self.current = None
        self.worker = None
        self.list_name = None
        self.queue_file = None
        self.queue_resolver = None
        self.pending = []
        self.exiting = False
        self.library_pool = QThreadPool(self)
        self.library_pool.setMaxThreadCount(1)
        self.library_worker = None
        self.library_directory = ""
        self.library_entries = []
        self.library_config = getattr(parent, "user_data_file", None)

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
        self.queue_status = QLabel()
        self.queue_status.setWordWrap(True)
        layout.addWidget(self.queue_status)
        self.metrics_timer = QTimer(self)
        self.metrics_timer.setInterval(1000)
        self.metrics_timer.timeout.connect(self._sample_speed)
        buttons = QHBoxLayout()
        self.cancel_button = QPushButton("Cancel selected")
        self.cancel_button.clicked.connect(self.cancel_selected)
        buttons.addWidget(self.cancel_button)
        retry_button = QPushButton("Retry selected")
        retry_button.clicked.connect(self.retry_selected)
        buttons.addWidget(retry_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        header = QHBoxLayout()
        header.addWidget(QLabel("Downloaded files"))
        header.addStretch()
        self.library_sort = QComboBox()
        for label, mode in _LIBRARY_SORTS:
            self.library_sort.addItem(label, mode)
        sort_error = ""
        if self.library_config:
            try:
                saved_sort = load_download_sort(self.library_config)
                index = self.library_sort.findData(saved_sort)
                if index >= 0:
                    self.library_sort.setCurrentIndex(index)
            except (OSError, configparser.Error, UnicodeError):
                sort_error = "The saved download sorting could not be read."
        self.library_sort.currentIndexChanged.connect(self._library_sort_changed)
        header.addWidget(self.library_sort)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh_requested)
        header.addWidget(refresh)
        change_folder = QPushButton("Change folder")
        change_folder.clicked.connect(self.choose_folder_requested)
        header.addWidget(change_folder)
        layout.addLayout(header)
        self.library_status = QLabel(sort_error or "Choose a download folder in Settings.")
        self.library_status.setWordWrap(True)
        layout.addWidget(self.library_status)
        self.library_list = QListWidget()
        self.library_list.itemDoubleClicked.connect(lambda _item: self.play_selected_file())
        layout.addWidget(self.library_list)
        library_buttons = QHBoxLayout()
        play = QPushButton("Play selected")
        play.clicked.connect(self.play_selected_file)
        library_buttons.addWidget(play)
        self.delete_button = QPushButton("Delete selected")
        self.delete_button.clicked.connect(self.delete_selected_file)
        library_buttons.addWidget(self.delete_button)
        library_buttons.addStretch()
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.close)
        library_buttons.addWidget(close_button)
        layout.addLayout(library_buttons)

    def set_library(self, directory, entries, error=""):
        self.library_directory = directory
        self.library_entries = list(entries)
        self._render_library()
        if error:
            self.library_status.setText(error)

    def _render_library(self):
        self.library_list.clear()
        entries = _sort_library(self.library_entries, self.library_sort.currentData())
        for entry in entries:
            folder = os.path.dirname(entry["relative"]) or "."
            item = QListWidgetItem(f'{_library_name(entry)}\n{folder}  -  {_format_size(entry["size"])}')
            item.setData(Qt.UserRole, entry)
            item.setToolTip(entry["path"])
            self.library_list.addItem(item)
        self.library_status.setText(
            self.library_directory if self.library_directory else "Choose a download folder in Settings."
        )
        if self.library_directory and not entries:
            self.library_status.setText(f"{self.library_directory}\nNo videos in this folder.")

    def _library_sort_changed(self):
        self._render_library()
        if self.library_config:
            try:
                save_download_sort(self.library_config, self.library_sort.currentData())
            except (OSError, configparser.Error, UnicodeError):
                self.library_status.setText("The download sorting could not be saved.")

    def play_selected_file(self):
        item = self.library_list.currentItem()
        if item is None:
            self.library_status.setText("Select a downloaded video to play.")
            return
        selected = item.data(Qt.UserRole)
        folder = os.path.dirname(selected["relative"])
        siblings = [{"name": _library_name(entry), "url": entry["path"]}
                    for entry in _sort_library(self.library_entries, "folder")
                    if os.path.dirname(entry["relative"]) == folder]
        self.play_requested.emit(selected["path"], _library_name(selected), siblings)

    def delete_selected_file(self):
        item = self.library_list.currentItem()
        if item is None:
            self.library_status.setText("Select a downloaded video to delete.")
            return
        if self.library_worker is not None:
            return
        entry = item.data(Qt.UserRole)
        if QMessageBox.question(
            self, "Delete download?",
            f'Permanently delete "{_library_name(entry)}" from this device?',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self.delete_button.setEnabled(False)
        self.library_worker = DeleteDownloadWorker(self.library_directory, entry["path"])
        self.library_worker.signals.finished.connect(self._file_deleted)
        self.library_pool.start(self.library_worker)

    @pyqtSlot(str, str)
    def _file_deleted(self, filename, error):
        self.library_worker = None
        self.delete_button.setEnabled(True)
        if error:
            QMessageBox.warning(self, "Delete failed", error)
        else:
            for job in list(self.jobs):
                destination = job.get("destination")
                if (job.get("state") == "Completed" and destination
                        and os.path.normcase(os.path.normpath(destination))
                        == os.path.normcase(os.path.normpath(filename))):
                    row = self.jobs.index(job)
                    self.jobs.pop(row)
                    self.list.takeItem(row)
        self.refresh_requested.emit()

    def add_downloads(self, records, directory, user_agent, account_id):
        known = {
            (job["account_id"], job["content_type"], job["stream_id"])
            for job in self.jobs if job["state"] != "Cancelled"
        }
        added = 0
        for record in records:
            title, url, content_type, stream_id = record[:4]
            identity = (account_id, content_type, stream_id)
            if identity in known:
                continue
            known.add(identity)
            item = QListWidgetItem()
            job = {
                "title": title, "url": url, "directory": directory,
                "user_agent": user_agent, "cancelled": threading.Event(),
                "pause": threading.Event(),
                "state": "Queued", "item": item, "written": 0, "total": 0,
                "account_id": account_id, "content_type": content_type,
                "stream_id": stream_id,
                "names_file": os.path.join(directory, self.list_name) if self.list_name else None,
                "metadata": record[4] if len(record) > 4 else None,
            }
            extension = os.path.splitext(urlsplit(url).path)[1].lstrip(".")
            saved = {
                "title": title, "directory": directory, "account_id": account_id,
                "content_type": content_type, "stream_id": stream_id,
                "metadata": job["metadata"], "extension": extension,
            }
            resolved = self.queue_resolver(saved) if self.queue_resolver else None
            if resolved and len(resolved) > 2:
                saved["provider_key"] = resolved[2]
            job["saved"] = saved if resolved and resolved[0] == url else None
            self.jobs.append(job)
            self.list.addItem(item)
            self._update_item(job)
            added += 1
        self._save_queue()
        self._start_next()
        return added

    def configure_persistence(self, filename, resolver):
        self.queue_file = filename
        self.queue_resolver = resolver
        try:
            with open(filename, encoding="utf-8") as file:
                data = json.load(file)
        except FileNotFoundError:
            return
        except (OSError, ValueError, UnicodeError):
            self.queue_status.setText("The saved download queue could not be read.")
            self.queue_file = None
            return
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            self.queue_status.setText("The saved download queue is invalid.")
            self.queue_file = None
            return
        self.pending = data["jobs"]

    def restore_account(self, account_id):
        if not self.queue_resolver:
            return
        for saved in list(self.pending):
            if not isinstance(saved, dict) or saved.get("account_id") != account_id:
                continue
            try:
                resolved = self.queue_resolver(saved)
                if not resolved:
                    continue
                url, agent = resolved[:2]
                record = (saved["title"], url, saved["content_type"], saved["stream_id"], saved["metadata"])
                directory = saved["directory"]
            except (KeyError, TypeError, ValueError):
                continue
            self.pending.remove(saved)
            self.add_downloads([record], directory, agent, account_id)
        if self.pending:
            self.queue_status.setText("Some saved downloads are waiting for their account.")

    def _save_queue(self):
        if not self.queue_file:
            return False
        jobs = self.pending + [
            job["saved"] for job in self.jobs
            if job["state"] not in ("Completed", "Cancelled") and job.get("saved")
        ]
        try:
            write_json_file(self.queue_file, {"jobs": jobs})
        except OSError:
            self.queue_status.setText("The download queue could not be saved.")
            return False
        if any(job["state"] not in ("Completed", "Cancelled") and not job.get("saved")
               for job in self.jobs):
            self.queue_status.setText("Some downloads cannot be restored after restarting.")
            return False
        self.queue_status.clear()
        return True

    @staticmethod
    def _update_item(job, detail=""):
        job["item"].setText(f'{job["title"]} — {job["state"]}')
        job["item"].setToolTip(detail)

    def _start_next(self):
        if self.current is not None or self.exiting:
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
        worker.signals.resumed.connect(self._resume_offset)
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

    @pyqtSlot(object)
    def _resume_offset(self, written):
        self._last_sample_bytes = written

    def _sample_speed(self):
        if self.current is None:
            return
        now = time.monotonic()
        elapsed = now - self._last_sample_at
        if elapsed <= 0:
            return
        written = self.current["written"]
        current_speed = max(0, written - self._last_sample_bytes) / elapsed
        self._speed = (
            current_speed if self._speed is None
            else (self._speed * 2 + current_speed) / 3
        )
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
            job["destination"] = detail
            self.download_completed.emit(
                job["account_id"], job["content_type"], job["stream_id"], detail
            )
        self.current = None
        self.worker = None
        self._save_queue()
        if self.exiting:
            self.exit_ready.emit()
            return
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
        self._save_queue()
        self._start_next()

    def cancel_all(self):
        self.list.selectAll()
        self.cancel_selected()

    def retry_selected(self):
        selected = set(self.list.row(item) for item in self.list.selectedItems())
        for index, job in enumerate(self.jobs):
            if index in selected and job["state"] == "Failed":
                job["cancelled"].clear()
                job["state"] = "Queued"
                self._update_item(job)
        self._save_queue()
        self._start_next()

    def pause_for_exit(self):
        if not self._save_queue():
            return False
        self.exiting = True
        for job in self.jobs:
            if job["state"] == "Queued":
                job["state"] = "Paused"
            elif job["state"] == "Downloading":
                job["pause"].set()
                job["cancelled"].set()
        self._save_queue()
        if self.current is None:
            self.exit_ready.emit()
        return True

    def has_active_downloads(self):
        return self.current is not None or any(
            job["state"] == "Queued" for job in self.jobs
        )
