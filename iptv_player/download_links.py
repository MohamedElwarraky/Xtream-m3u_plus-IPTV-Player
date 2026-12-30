"""Helpers for exporting direct VOD download links."""

import re
from urllib.parse import urlsplit


def java_hash(text):
    value = 0
    data = text.encode("utf-16-be")
    for i in range(0, len(data), 2):
        value = (value * 31 + int.from_bytes(data[i:i + 2], "big")) & 0xFFFFFFFF
    return format(value, "x")


def clean(name):
    name = "".join(" " if c in '\\/:*?"<>|[]' or ord(c) < 32 or 127 <= ord(c) < 160 else c for c in name)
    return re.sub(r"\s+", " ", name)[:80].strip(" .") or "Untitled"


def download_tag(kind, stream_id, server_url):
    """Identify one movie or episode; the same value as the Android app."""
    server = urlsplit(server_url).netloc.rsplit("@", 1)[-1].lower()
    return f"{kind}-{stream_id}-{java_hash(server)}"


def download_name(title, extension):
    return f"{clean(title)}.{extension}"


def flatten_series_episodes(episodes_by_season):
    """Return every episode in natural season order and provider episode order."""
    if not isinstance(episodes_by_season, dict):
        return []

    def season_key(value):
        try:
            return 0, int(value)
        except (TypeError, ValueError):
            return 1, str(value).casefold()

    episodes = []
    for season in sorted(episodes_by_season, key=season_key):
        season_episodes = episodes_by_season.get(season, [])
        if isinstance(season_episodes, list):
            for episode in season_episodes:
                if isinstance(episode, dict):
                    exported_episode = dict(episode)
                    exported_episode["_export_season"] = season
                    episodes.append(exported_episode)
    return episodes


def safe_download_filename(title, fallback="download-links", extension=".txt"):
    """Create a portable text filename from a provider title."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(title or "")).strip()
    cleaned = cleaned.rstrip(". ")
    return f"{cleaned or fallback}{extension}"


def episode_download_title(series_title, season, episode):
    """Include series and season context in a downloaded episode's filename."""
    parts = [str(series_title or "").strip()]
    if season not in (None, ""):
        parts.append(_season_label(season))
    number = (
        episode.get("episode_num")
        or episode.get("episode_number")
        or episode.get("episode")
    )
    if number not in (None, ""):
        parts.append(f"Episode {_number_label(number)}")
    parts.append(str(episode.get("title") or episode.get("name") or "Episode").strip())
    return " - ".join(part for part in parts if part)


def download_link_text(urls):
    """Serialize valid URLs as one link per line."""
    return "\n".join(str(url).strip() for url in urls if str(url).strip())


def export_restriction(
    requests,
    includes_all,
    allow_all_category_exports,
    max_series_per_export,
):
    """Return the safety restriction and complete-series count for an export."""
    series_count = sum(
        1 for request in requests if request.get("scope") == "series"
    )
    if includes_all and not allow_all_category_exports:
        return "all_disabled", series_count
    if series_count > max_series_per_export:
        return "series_limit", series_count
    return None, series_count


def m3u_playlist_text(records):
    """Serialize named stream records as an extended UTF-8 M3U playlist."""
    lines = ["#EXTM3U"]
    for record in records:
        url = str(record.get("url") or "").strip()
        if not url:
            continue
        title = re.sub(
            r"[\r\n]+", " ", str(record.get("title") or url)
        ).strip()
        group_title = re.sub(
            r"[\r\n]+", " ", str(record.get("group_title") or "")
        ).strip().replace('"', "'")
        group_attribute = (
            f' group-title="{group_title}"' if group_title else ""
        )
        lines.extend([
            f"#EXTINF:-1{group_attribute},{title}",
            url,
        ])
    return "\n".join(lines) + "\n"


def structured_download_text(title, records):
    """Format named VOD links as a readable movie, episode, or series document."""
    lines = [str(title or "Download links").strip(), ""]
    current_group = None
    current_season = None
    season_episode_index = 0
    for record in records:
        url = str(record.get("url", "")).strip()
        if not url:
            continue
        group_title = str(record.get("group_title") or "").strip()
        if group_title and group_title != current_group:
            if lines[-1] != "":
                lines.append("")
            lines.extend([group_title, ""])
            current_group = group_title
            current_season = None
            season_episode_index = 0
        season = record.get("season")
        if season != current_season and season not in (None, ""):
            if current_season is not None and lines[-1] != "":
                lines.append("")
            lines.extend([_season_label(season), ""])
            current_season = season
            season_episode_index = 0

        season_episode_index += 1
        episode_number = record.get("episode_number") or season_episode_index
        episode_title = str(record.get("title", "")).strip()
        if season not in (None, ""):
            label = f"Episode {_number_label(episode_number)}"
            if episode_title:
                label += f" - {episode_title}"
            lines.extend([label, url, ""])
        elif episode_title and episode_title != str(title or "").strip():
            lines.extend([episode_title, url, ""])
        else:
            lines.extend([url, ""])
    return "\n".join(lines).rstrip() + "\n"


def _season_label(season):
    """Return a readable season heading with padded numeric values."""
    text = str(season).strip().removeprefix("Season ").strip()
    return f"Season {_number_label(text)}"


def _number_label(value):
    """Pad numeric season and episode labels while preserving provider text."""
    try:
        return f"{int(value):02d}"
    except (TypeError, ValueError):
        return str(value)
