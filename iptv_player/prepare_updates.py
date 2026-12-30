"""Prepare versioned update files and a manifest for manual WebDAV upload."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from iptv_player.updater import UpdateError, parse_update_manifest


def file_hash(filename):
    digest, size = hashlib.sha256(), 0
    with Path(filename).open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def prepare(output, windows=None, windows_version=None, android=None,
            android_version=None, android_version_code=None):
    output = Path(output)
    if not windows and not android:
        raise ValueError("Provide at least one update file.")
    manifest_path = output / "updates.json"
    if manifest_path.exists():
        with manifest_path.open(encoding="utf-8") as file:
            manifest = json.load(file)
        if (not isinstance(manifest, dict) or type(manifest.get("schema")) is not int
                or manifest["schema"] != 1):
            raise ValueError("The existing update manifest is invalid.")
    else:
        manifest = {"schema": 1}
    pending = []
    for platform, source, version, code, label, extension in (
        ("windows", windows, windows_version, None, "Windows", ".exe"),
        ("android", android, android_version, android_version_code, "Android", ".apk"),
    ):
        if source is None:
            continue
        if not version or (platform == "android" and
                           (isinstance(code, bool) or not isinstance(code, int) or code < 1)):
            raise ValueError(f"{label} requires a version" + (" and version code." if code is not None or platform == "android" else "."))
        source = Path(source)
        if not source.is_file():
            raise ValueError(f"The {label} update file does not exist.")
        size, digest = file_hash(source)
        filename = f"NovaIPTV-{label}-{version}{extension}"
        item = {"version": version, "filename": filename, "size": size,
                "sha256": digest}
        if platform == "android":
            item["version_code"] = code
        try:
            parse_update_manifest({"schema": 1, platform: item}, platform)
        except UpdateError as error:
            raise ValueError(f"The {label} update is invalid.") from error
        pending.append((source, output / filename, item))
        manifest[platform] = item
    for platform in ("windows", "android"):
        if platform in manifest:
            try:
                parse_update_manifest(manifest, platform)
            except UpdateError as error:
                raise ValueError("The existing update manifest is invalid.") from error
            if platform == "android":
                code = manifest[platform].get("version_code")
                if isinstance(code, bool) or not isinstance(code, int) or code < 1:
                    raise ValueError("The existing Android version code is invalid.")
    output.mkdir(parents=True, exist_ok=True)
    for source, target, item in pending:
        if target.exists():
            size, digest = file_hash(target)
            if size != item["size"] or digest != item["sha256"]:
                raise ValueError(f"{target.name} already exists with different content.")
            continue
        created = False
        try:
            with source.open("rb") as incoming, target.open("xb") as outgoing:
                created = True
                shutil.copyfileobj(incoming, outgoing)
            if file_hash(target) != (item["size"], item["sha256"]):
                raise OSError("The update file changed while it was being prepared.")
        except OSError:
            if created:
                target.unlink()
            raise
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=output,
                                         prefix=".updates-", delete=False) as file:
            temporary = file.name
            json.dump(manifest, file, indent=2)
            file.write("\n")
        os.replace(temporary, manifest_path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="Local folder for files to upload")
    parser.add_argument("--windows", help="Built Windows executable")
    parser.add_argument("--windows-version", help="Windows app version, e.g. v3.2.4")
    parser.add_argument("--android", help="Signed Android APK")
    parser.add_argument("--android-version", help="Android app version, e.g. 1.0.1")
    parser.add_argument("--android-version-code", type=int, help="Android APK versionCode")
    args = parser.parse_args()
    try:
        manifest = prepare(args.output, args.windows, args.windows_version, args.android,
                           args.android_version, args.android_version_code)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.exit(1, f"Could not prepare updates: {error}\n")
    print("Upload the versioned files first, then updates.json, to StreamNator/updates on Koofr.")
    print("Prepared platforms: " + ", ".join(sorted(set(manifest) - {"schema"})))


if __name__ == "__main__":
    main()
