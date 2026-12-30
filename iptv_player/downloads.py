"""Download individual provider media files without overwriting existing files."""

import os
import re
from urllib.parse import urlsplit

import requests

from iptv_player.download_links import clean, download_name, safe_download_filename
from iptv_player.provider.client import provider_headers


class DownloadCancelled(Exception):
    """A download was cancelled by the user."""


class _IncompleteDownload(Exception):
    pass


def filesystem_path(filename, *, force=False):
    """Use the Windows extended path form when normal paths may be too long."""
    if os.name != "nt":
        return filename
    absolute = os.path.abspath(filename)
    if (len(absolute) < 248 and not force) or absolute.startswith("\\\\?\\"):
        return filename
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def media_download_target(root, url, title, content_type, stream_id, metadata):
    """Build Android-compatible paths without putting credentials in a filename."""
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Only HTTP and HTTPS media URLs are supported.")
    if not re.fullmatch(r"[0-9]+", str(stream_id)):
        raise ValueError("A numeric movie or episode ID is required.")
    extension = os.path.splitext(parsed.path)[1].lower().lstrip(".")
    if extension == "m3u8":
        raise ValueError("HLS playlists cannot be downloaded as media files.")
    if not re.fullmatch(r"[a-z0-9]{1,8}", extension):
        extension = "mp4"
    if content_type == "Movies":
        folder = os.path.join(root, "Movies")
    elif content_type == "Series":
        series_title = str(metadata.get("series_title") or "").strip()
        season_value = metadata.get("season")
        episode_value = metadata.get("episode_number")
        season = str(season_value if season_value is not None else "").strip()
        season = season.removeprefix("Season ").strip()
        episode = str(episode_value if episode_value is not None else "").strip()
        if not series_title or not season or not episode:
            raise ValueError("The series title, season and episode number are required.")
        name = clean(series_title)
        if re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name):
            name = "_" + name
        folder = os.path.join(root, "Series", name)
        title = f"S{season} E{episode} - {title}"
    else:
        raise ValueError("Only movies and series episodes can be downloaded.")
    return folder, download_name(title, extension)


def _finish_partial(partial, destination):
    if os.name == "nt":
        os.rename(partial, destination)
    else:
        os.link(partial, destination)
        os.unlink(partial)


def _transfer(url, partial, user_agent, cancelled, progress):
    start = os.path.getsize(partial) if os.path.exists(partial) else 0
    headers = provider_headers(user_agent)
    headers["Accept-Encoding"] = "identity"
    if start:
        headers["Range"] = f"bytes={start}-"
    with requests.get(url, headers=headers, stream=True, timeout=(5, 5)) as response:
        if response.status_code == 416 and start:
            match = re.fullmatch(r"bytes \*/(\d+)", response.headers.get("Content-Range", ""))
            if match and int(match.group(1)) == start:
                progress(start, start)
                return
            os.remove(partial)
            raise _IncompleteDownload("Partial file did not match the provider.")
        response.raise_for_status()
        if response.status_code not in (200, 206):
            raise ValueError("The provider returned an unexpected response.")
        content_type = response.headers.get("Content-Type", "").lower().split(";", 1)[0].strip()
        if (content_type.startswith("text/") or "mpegurl" in content_type
                or content_type == "application/json" or content_type.endswith("+json")):
            raise ValueError("The provider did not return a media file.")
        if urlsplit(response.url).path.lower().endswith(".m3u8"):
            raise ValueError("HLS playlists cannot be downloaded as media files.")
        encoding = response.headers.get("Content-Encoding", "").lower()
        length = response.headers.get("Content-Length", "")
        total = 0
        if response.status_code == 206:
            match = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+|\*)", response.headers.get("Content-Range", "")
            )
            if (not match or int(match.group(1)) != start
                    or int(match.group(2)) < start
                    or match.group(3) == "*"
                    or int(match.group(3)) <= int(match.group(2))
                    or encoding not in ("", "identity")):
                raise ValueError("The provider returned an invalid content range.")
            if length.isdigit() and int(length) != int(match.group(2)) - start + 1:
                raise ValueError("The provider returned an invalid content range length.")
            total = int(match.group(3)) if match.group(3) != "*" else 0
        else:
            start = 0
            if length.isdigit() and encoding in ("", "identity"):
                total = int(length)
        progress(start, total)
        chunks = iter(response.iter_content(chunk_size=64 * 1024))
        first = next((chunk for chunk in chunks if chunk), b"")
        if cancelled.is_set():
            raise DownloadCancelled()
        if not start and first.lstrip().startswith(b"#EXTM3U"):
            raise ValueError("HLS playlists cannot be downloaded as media files.")
        if not first:
            raise _IncompleteDownload("The provider returned an incomplete media file.")
        written = start
        with open(partial, "ab" if start else "wb") as output:
            output.write(first)
            written += len(first)
            progress(written, total)
            for chunk in chunks:
                if cancelled.is_set():
                    raise DownloadCancelled()
                if chunk:
                    output.write(chunk)
                    written += len(chunk)
                    progress(written, total)
        if cancelled.is_set():
            raise DownloadCancelled()
        if total and written != total:
            raise _IncompleteDownload("The provider returned an incomplete media file.")


def download_media(url, title, directory, user_agent, cancelled, progress, *, filename=None,
                   preserve_partial=None):
    """Download one media file, retaining resumable partial data on failure."""
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Only HTTP and HTTPS media URLs are supported.")
    extension = os.path.splitext(parsed.path)[1].lower()
    if extension == ".m3u8":
        raise ValueError("HLS playlists cannot be downloaded as media files.")
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", extension):
        extension = ".mp4"
    if filename is None:
        name = safe_download_filename(title, fallback="video", extension="")
        name = name[:180].rstrip(". ") or "video"
        if re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name):
            name = f"_{name}"
        filename = name + extension
    if not filename or os.path.basename(filename) != filename or filename in (".", ".."):
        raise ValueError("Invalid download filename.")
    destination = filesystem_path(os.path.join(directory, filename))
    partial = destination + ".part"
    if os.path.islink(destination) or os.path.islink(partial):
        raise ValueError("Download paths cannot be symbolic links.")
    try:
        if cancelled.is_set():
            raise DownloadCancelled()
        if os.path.isfile(destination):
            size = os.path.getsize(destination)
            if not size:
                raise ValueError("An empty file already exists at the download destination.")
            progress(size, size)
            return destination
        attempts = 0
        while True:
            before = os.path.getsize(partial) if os.path.exists(partial) else 0
            try:
                _transfer(url, partial, user_agent, cancelled, progress)
                if cancelled.is_set():
                    raise DownloadCancelled()
                _finish_partial(partial, destination)
                return destination
            except (requests.ConnectionError, requests.Timeout,
                    requests.exceptions.ChunkedEncodingError, _IncompleteDownload) as error:
                if cancelled.is_set():
                    raise DownloadCancelled() from None
                after = os.path.getsize(partial) if os.path.exists(partial) else 0
                attempts = 0 if after > before else attempts + 1
                if attempts >= 4:
                    raise OSError("The download is incomplete after connection retries.") from error
                if cancelled.wait(5 * max(1, attempts)):
                    raise DownloadCancelled() from None
    except DownloadCancelled:
        if preserve_partial is None or not preserve_partial.is_set():
            try:
                os.remove(partial)
            except FileNotFoundError:
                pass
        raise
