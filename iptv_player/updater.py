"""GitHub release lookup and application version comparison."""

from dataclasses import dataclass
import hashlib
import json
import re
from urllib.parse import urlsplit

import requests

_PRERELEASE_SUFFIX = re.compile(
    r"(?<=\d)[-_.]?(alpha|beta|rc)(?:[-_.]?(\d+))?$", re.IGNORECASE
)
_RELEASE_STAGE = {"alpha": 0, "beta": 1, "rc": 2}


@dataclass(frozen=True)
class ReleaseInfo:
    """Describe the latest published application release."""

    version: str
    download_page: str


class UpdateError(Exception):
    """An update failure safe to display without exposing connection details."""


@dataclass(frozen=True)
class UpdateArtifact:
    version: str
    filename: str
    size: int
    sha256: str


def koofr_update_folder(url):
    if not isinstance(url, str):
        raise UpdateError("The update WebDAV address must be an HTTPS address without credentials.")
    try:
        parts = urlsplit(url)
    except ValueError as error:
        raise UpdateError("The update WebDAV address is invalid.") from error
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise UpdateError("The update WebDAV address must be an HTTPS address without credentials.")
    return url.rstrip("/") + "/StreamNator/updates/"


def parse_update_manifest(data, platform):
    """Validate a platform entry before using any server-supplied path."""
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
        raise UpdateError("The update manifest is invalid or unsupported.")
    item = data.get(platform)
    if item is None:
        raise UpdateError("No update for this device is published.")
    if not isinstance(item, dict):
        raise UpdateError("The update manifest is invalid.")
    version, filename = item.get("version"), item.get("filename")
    size, digest = item.get("size"), item.get("sha256")
    extension = {"windows": ".exe", "android": ".apk"}.get(platform)
    if (not extension or not isinstance(version, str)
            or not re.fullmatch(r"v?\d+(?:\.\d+){0,3}(?:[-_.]?(?:alpha|beta|rc)\d*)?", version, re.I)
            or not isinstance(filename, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", filename)
            or ".." in filename or not filename.lower().endswith(extension)
            or isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= 500 * 1024 * 1024
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise UpdateError("The update manifest is invalid.")
    return UpdateArtifact(version, filename, size, digest)


class KoofrUpdates:
    """Read update files only from the configured HTTPS WebDAV folder."""
    def __init__(self, url, user, password, session=None):
        if not isinstance(user, str) or not user or not isinstance(password, str) or not password:
            raise UpdateError("Configure and save the Koofr sync settings first.")
        self.folder = koofr_update_folder(url)
        self.session = session or requests.Session()
        self.session.auth = (user.encode("utf-8"), password.encode("utf-8"))

    def close(self):
        self.session.close()

    def _get(self, name):
        try:
            response = self.session.get(
                self.folder + name, timeout=(10, 30), stream=True, allow_redirects=False
            )
        except requests.RequestException as error:
            raise UpdateError("Could not connect to the update server.") from error
        if response.status_code != 200:
            response.close()
            if response.status_code in (401, 403):
                raise UpdateError("Koofr sign-in failed. Check the sync settings.")
            if response.status_code == 404:
                raise UpdateError("The update file was not found on Koofr.")
            raise UpdateError(f"The update server returned HTTP {response.status_code}.")
        return response

    def manifest(self, platform):
        try:
            with self._get("updates.json") as response:
                data = bytearray()
                for chunk in response.iter_content(8192):
                    data.extend(chunk)
                    if len(data) > 65536:
                        raise UpdateError("The update manifest is too large.")
            return parse_update_manifest(json.loads(data), platform)
        except (requests.RequestException, OSError) as error:
            raise UpdateError("Could not read the update manifest.") from error
        except (ValueError, UnicodeError) as error:
            raise UpdateError("The update manifest is invalid.") from error

    def download(self, artifact, destination):
        digest, size = hashlib.sha256(), 0
        try:
            with self._get(artifact.filename) as response, open(destination, "wb") as target:
                for chunk in response.iter_content(1024 * 1024):
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > artifact.size:
                        raise UpdateError("The update file has an unexpected size.")
                    digest.update(chunk)
                    target.write(chunk)
            if size != artifact.size or digest.hexdigest() != artifact.sha256:
                raise UpdateError("The update file failed its integrity check.")
        except requests.RequestException as error:
            raise UpdateError("The update download failed.") from error
        except OSError as error:
            raise UpdateError("Could not save the update in the application folder.") from error


def version_components(version):
    """Return the numeric components from a release tag."""
    return tuple(int(component) for component in re.findall(r"\d+", version or ""))


def is_prerelease_version(version):
    """Return whether a release tag contains a prerelease suffix."""
    return bool(_PRERELEASE_SUFFIX.search((version or "").strip()))


def is_newer_version(candidate, current):
    """Return whether a candidate tag represents a newer application version."""
    return _version_sort_key(candidate) > _version_sort_key(current)


def _version_sort_key(version):
    """Order by base version, release stage, then prerelease number."""
    version = (version or "").strip()
    suffix = _PRERELEASE_SUFFIX.search(version)
    components = version_components(version[:suffix.start()] if suffix else version)
    while components and components[-1] == 0:
        components = components[:-1]
    if suffix:
        stage, number = suffix.groups()
        return components, _RELEASE_STAGE[stage.lower()], int(number or 1)
    return components, len(_RELEASE_STAGE), 0


def fetch_latest_release(
    repository, connection_timeout, current_version="", request_get=None,
    include_prereleases=None,
):
    """Fetch the newest release available to the current release channel."""
    request_get = request_get or requests.get
    api_url = f"https://api.github.com/repos/{repository}/releases"
    response = request_get(api_url, timeout=(connection_timeout, 5))
    releases = response.json()
    if not isinstance(releases, list):
        raise ValueError("GitHub returned invalid release metadata")

    accepts_prereleases = (
        is_prerelease_version(current_version)
        if include_prereleases is None
        else bool(include_prereleases)
    )
    eligible = [
        release for release in releases
        if isinstance(release, dict)
        and not release.get("draft", False)
        and (
            accepts_prereleases
            or not (
                release.get("prerelease", False)
                or is_prerelease_version(release.get("tag_name", ""))
            )
        )
        and release.get("tag_name")
        and release.get("html_url")
    ]
    if not eligible:
        raise ValueError("No eligible GitHub release was found")
    data = max(eligible, key=lambda release: _version_sort_key(release["tag_name"]))
    return ReleaseInfo(
        version=data["tag_name"],
        download_page=data["html_url"],
    )
