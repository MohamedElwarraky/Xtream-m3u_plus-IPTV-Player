"""Windows in-app updates from the configured Koofr WebDAV folder."""
import base64
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import uuid

from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtWidgets import QMessageBox

from iptv_player.constants import CURRENT_VERSION
from iptv_player.sync import DEFAULT_URL
from iptv_player.updater import KoofrUpdates, UpdateError, is_newer_version


def _ps_string(value):
    return "'" + str(value).replace("'", "''") + "'"


def replacement_script(source, destination, working_directory, parent_pid, backup):
    """Wait for the app, replace its executable atomically, and restart it."""
    failed = str(backup) + ".failed"
    return f"""
$ErrorActionPreference = 'Stop'
$source = {_ps_string(source)}
$destination = {_ps_string(destination)}
$backup = {_ps_string(backup)}
$failed = {_ps_string(failed)}
try {{
    $parent = Get-Process -Id {int(parent_pid)} -ErrorAction SilentlyContinue
    if ($parent -and -not $parent.WaitForExit(30000)) {{ throw 'The application did not close.' }}
    [IO.File]::Replace($source, $destination, $backup)
    try {{
        Start-Process -FilePath $destination -WorkingDirectory {_ps_string(working_directory)}
    }} catch {{
        [IO.File]::Replace($backup, $destination, $failed)
        throw
    }}
}} catch {{
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show('The update could not be installed. The previous application was retained when possible.', 'NovaIPTV update')
}}
"""


def launch_replacement(source, destination, working_directory):
    backup = str(destination) + "." + uuid.uuid4().hex + ".backup"
    script = replacement_script(source, destination, working_directory, os.getpid(), backup)
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    powershell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return subprocess.Popen(
        [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )


class WindowsKoofrUpdater(QObject):
    _result = pyqtSignal(object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.running = False
        self._result.connect(self._receive)

    def check(self, manual=True):
        if self.running:
            if manual:
                QMessageBox.information(self.window, "Updates", "An update check is already running.")
            return
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            if manual:
                QMessageBox.information(self.window, "Updates", "Koofr updates require the packaged Windows app.")
            return
        settings = self.window.history_sync.settings
        try:
            client = KoofrUpdates(settings.get("url") or DEFAULT_URL,
                                  settings.get("user"), settings.get("password"))
        except UpdateError as error:
            if manual:
                QMessageBox.warning(self.window, "Updates", str(error))
            return
        self.running = True
        self.window.koofr_update_button.setEnabled(False)
        threading.Thread(target=self._check, args=(client, manual), daemon=True).start()

    def _check(self, client, manual):
        try:
            artifact = client.manifest("windows")
            self._result.emit(("checked", client, artifact, manual))
        except UpdateError as error:
            client.close()
            self._result.emit(("error", str(error), manual))

    def _download(self, client, artifact):
        filename = None
        try:
            destination = Path(sys.executable)
            descriptor, filename = tempfile.mkstemp(prefix=".nova-update-", suffix=".exe",
                                                    dir=str(destination.parent))
            os.close(descriptor)
            client.download(artifact, filename)
            with open(filename, "rb") as file:
                if file.read(2) != b"MZ":
                    raise UpdateError("The downloaded update is not a Windows executable.")
            self._result.emit(("downloaded", filename))
            filename = None
        except (UpdateError, OSError) as error:
            self._result.emit(("error", str(error) if isinstance(error, UpdateError)
                               else "Could not prepare the update in the application folder.", True))
        finally:
            client.close()
            if filename and os.path.exists(filename):
                try:
                    os.unlink(filename)
                except OSError:
                    logging.warning("Could not remove a failed update download.")

    def _receive(self, result):
        kind = result[0]
        if kind == "checked":
            _, client, artifact, manual = result
            if is_newer_version(artifact.version, CURRENT_VERSION):
                reply = QMessageBox.question(
                    self.window, "Update available",
                    f"Install NovaIPTV {artifact.version} from your Koofr account?\n\n"
                    "Only install files you trust. The app will close and restart.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                )
                if reply == QMessageBox.Yes:
                    threading.Thread(target=self._download, args=(client, artifact), daemon=True).start()
                    return
            elif manual:
                QMessageBox.information(self.window, "Updates", "You are using the latest version.")
            client.close()
        elif kind == "error":
            if result[2]:
                QMessageBox.warning(self.window, "Update failed", result[1])
            else:
                logging.warning("Koofr update check failed: %s", result[1])
                self.window.animate_progress(0, 100, "Koofr update check failed", "error")
        elif kind == "downloaded":
            filename = result[1]
            try:
                process = launch_replacement(filename, sys.executable, os.getcwd())
            except (OSError, KeyError):
                try:
                    os.unlink(filename)
                except OSError:
                    logging.warning("Could not remove a failed update download.")
                QMessageBox.warning(self.window, "Update failed", "Could not start the update installer.")
            else:
                self.window._update_exit_requested = True
                if not self.window.close():
                    process.terminate()
                    try:
                        os.unlink(filename)
                    except OSError:
                        logging.warning("Could not remove a cancelled update download.")
                    self.window._update_exit_requested = False
                    QMessageBox.warning(self.window, "Update cancelled", "The application did not close.")
        self.running = False
        self.window.koofr_update_button.setEnabled(True)
