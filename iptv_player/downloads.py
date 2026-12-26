"""Download individual provider media files without overwriting existing files."""

import os
import re
from urllib.parse import urlsplit

import requests

from iptv_player.download_links import safe_download_filename
from iptv_player.provider.client import provider_headers


class DownloadCancelled(Exception):
    """A download was cancelled by the user."""


def download_media(url, title, directory, user_agent, cancelled, progress):
    """Stream one HTTP media file, removing incomplete output on failure."""
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Only HTTP and HTTPS media URLs are supported.")
    extension = os.path.splitext(parsed.path)[1].lower()
    if extension == ".m3u8":
        raise ValueError("HLS playlists cannot be downloaded as media files.")
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", extension):
        extension = ".mp4"
    filename = safe_download_filename(title, fallback="video", extension="")
    filename = filename[:180].rstrip(". ") or "video"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", filename):
        filename = f"_{filename}"
    headers = provider_headers(user_agent)
    headers["Accept-Encoding"] = "identity"
    output_path = None
    try:
        if cancelled.is_set():
            raise DownloadCancelled()
        with requests.get(
            url, headers=headers, stream=True, timeout=(5, 5)
        ) as response:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").lower()
            if any(value in content_type for value in (
                "mpegurl", "text/html", "application/json",
            )):
                raise ValueError("The provider did not return a media file.")
            if urlsplit(response.url).path.lower().endswith(".m3u8"):
                raise ValueError("HLS playlists cannot be downloaded as media files.")
            length = response.headers.get("Content-Length", "")
            encoding = response.headers.get("Content-Encoding", "").lower()
            total = (
                int(length)
                if length.isdigit() and encoding in ("", "identity")
                else 0
            )
            progress(0, total)
            for index in range(10000):
                suffix = f" ({index})" if index else ""
                candidate = os.path.join(directory, f"{filename}{suffix}{extension}")
                try:
                    output = open(candidate, "xb")
                    output_path = candidate
                    break
                except FileExistsError:
                    continue
            else:
                raise OSError("Could not find an available filename.")
            written = 0
            with output:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if cancelled.is_set():
                        raise DownloadCancelled()
                    if not chunk:
                        continue
                    if written == 0 and chunk.lstrip().startswith(b"#EXTM3U"):
                        raise ValueError("HLS playlists cannot be downloaded as media files.")
                    output.write(chunk)
                    written += len(chunk)
                    progress(written, total)
            if cancelled.is_set():
                raise DownloadCancelled()
            if not written or (total and written != total):
                raise ValueError("The provider returned an incomplete media file.")
        return output_path
    except (requests.RequestException, OSError, ValueError, DownloadCancelled):
        if output_path is not None:
            try:
                os.remove(output_path)
            except OSError:
                raise OSError(f"Could not remove incomplete file: {output_path}")
        raise
