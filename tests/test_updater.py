import hashlib
import json
import os
import tempfile
import unittest
from unittest.mock import Mock

from iptv_player.updater import (
    KoofrUpdates,
    ReleaseInfo,
    UpdateError,
    fetch_latest_release,
    is_newer_version,
    parse_update_manifest,
    version_components,
)
from iptv_player.ui.koofr_update import replacement_script
from iptv_player.prepare_updates import prepare


class UpdateCheckerTests(unittest.TestCase):
    def test_extracts_numeric_version_components(self):
        self.assertEqual(version_components("v2.01.17"), (2, 1, 17))

    def test_compares_versions_with_different_component_widths(self):
        self.assertFalse(is_newer_version("V3.0", "V3.0.0"))
        self.assertTrue(is_newer_version("V3.1", "V3.0.9"))
        self.assertFalse(is_newer_version("V2.9.9", "V3.0.0"))

    def test_stable_release_replaces_same_version_beta(self):
        self.assertTrue(is_newer_version("V3.1.0", "V3.1.0-beta"))
        self.assertFalse(is_newer_version("V3.1.0-beta", "V3.1.0"))
        self.assertFalse(is_newer_version("V3.1.0-beta", "V3.1.0-beta"))

    def test_newer_beta_is_offered_to_beta_users(self):
        self.assertTrue(is_newer_version("V3.1.1-beta", "V3.1.0-beta"))

    def test_numbered_betas_sort_before_the_final_release(self):
        final = "v3.2.3"
        betas = [f"{final}-beta"] + [f"{final}-beta{i}" for i in range(2, 11)]
        for earlier, later in zip(betas, betas[1:]):
            self.assertTrue(is_newer_version(later, earlier))
            self.assertFalse(is_newer_version(earlier, later))
        for beta in betas:
            with self.subTest(beta=beta):
                self.assertTrue(is_newer_version(final, beta))
                self.assertFalse(is_newer_version(beta, final))

        response = Mock()
        versions = [final, *reversed(betas)]
        response.json.return_value = [
            {"tag_name": version, "html_url": f"https://example.com/{version}"}
            for version in versions
        ]
        request_get = Mock(return_value=response)
        for beta in betas:
            release = fetch_latest_release("example/project", 3, beta, request_get)
            self.assertEqual(release.version, final)
        response.json.return_value.pop(0)
        release = fetch_latest_release("example/project", 3, betas[0], request_get)
        self.assertEqual(release.version, betas[-1])

    def test_fetches_latest_release_with_bounded_timeouts(self):
        response = Mock()
        response.json.return_value = [{
            "tag_name": "V3.1.0",
            "html_url": "https://github.com/example/releases/tag/V3.1.0",
            "draft": False,
            "prerelease": False,
        }]
        request_get = Mock(return_value=response)

        release = fetch_latest_release(
            "example/project", 3, "V3.0.0", request_get=request_get
        )

        self.assertEqual(
            release,
            ReleaseInfo(
                version="V3.1.0",
                download_page="https://github.com/example/releases/tag/V3.1.0",
            ),
        )
        request_get.assert_called_once_with(
            "https://api.github.com/repos/example/project/releases",
            timeout=(3, 5),
        )

    def test_beta_channel_selects_newest_prerelease(self):
        response = Mock()
        response.json.return_value = [
            {
                "tag_name": "V3.1.0",
                "html_url": "https://github.com/example/releases/tag/V3.1.0",
                "draft": False,
                "prerelease": False,
            },
            {
                "tag_name": "V3.1.1-beta",
                "html_url": "https://github.com/example/releases/tag/V3.1.1-beta",
                "draft": False,
                "prerelease": False,
            },
        ]

        request_get = Mock(return_value=response)
        release = fetch_latest_release(
            "example/project", 3, "V3.1.0-beta", request_get=request_get
        )

        self.assertEqual(release.version, "V3.1.1-beta")

    def test_stable_channel_ignores_prereleases(self):
        response = Mock()
        response.json.return_value = [
            {
                "tag_name": "V3.1.1-beta",
                "html_url": "https://github.com/example/releases/tag/V3.1.1-beta",
                "draft": False,
                "prerelease": False,
            },
            {
                "tag_name": "V3.1.0",
                "html_url": "https://github.com/example/releases/tag/V3.1.0",
                "draft": False,
                "prerelease": False,
            },
        ]

        release = fetch_latest_release(
            "example/project", 3, "V3.1.0", request_get=Mock(return_value=response)
        )

        self.assertEqual(release.version, "V3.1.0")

    def test_stable_build_can_explicitly_follow_beta_channel(self):
        response = Mock()
        response.json.return_value = [
            {
                "tag_name": "v3.1.5-beta",
                "html_url": "https://github.com/example/releases/tag/v3.1.5-beta",
                "draft": False,
                "prerelease": True,
            },
            {
                "tag_name": "v3.1.4",
                "html_url": "https://github.com/example/releases/tag/v3.1.4",
                "draft": False,
                "prerelease": False,
            },
        ]

        release = fetch_latest_release(
            "example/project",
            3,
            "v3.1.4",
            request_get=Mock(return_value=response),
            include_prereleases=True,
        )

        self.assertEqual(release.version, "v3.1.5-beta")

    def test_beta_build_can_explicitly_follow_stable_channel(self):
        response = Mock()
        response.json.return_value = [
            {
                "tag_name": "v3.1.6-beta",
                "html_url": "https://github.com/example/releases/tag/v3.1.6-beta",
                "draft": False,
                "prerelease": True,
            },
            {
                "tag_name": "v3.1.5",
                "html_url": "https://github.com/example/releases/tag/v3.1.5",
                "draft": False,
                "prerelease": False,
            },
        ]

        release = fetch_latest_release(
            "example/project",
            3,
            "v3.1.5-beta",
            request_get=Mock(return_value=response),
            include_prereleases=False,
        )

        self.assertEqual(release.version, "v3.1.5")


class KoofrUpdateTests(unittest.TestCase):
    def artifact(self, data=b"MZtest"):
        return {"version": "v3.2.4", "filename": "NovaIPTV-v3.2.4.exe",
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def response(self, chunks, status=200):
        response = Mock(status_code=status)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.iter_content.return_value = iter(chunks)
        return response

    def test_manifest_rejects_path_traversal_wrong_types_and_oversized_files(self):
        manifest = {"schema": 1, "windows": self.artifact()}
        self.assertEqual(parse_update_manifest(manifest, "windows").version, "v3.2.4")
        with self.assertRaises(UpdateError):
            parse_update_manifest({"schema": True, "windows": self.artifact()}, "windows")
        for field, value in (("filename", "../update.exe"), ("filename", "update.apk"),
                             ("sha256", "z" * 64), ("size", True),
                             ("size", 501 * 1024 * 1024), ("version", "latest")):
            broken = {"schema": 1, "windows": dict(self.artifact(), **{field: value})}
            with self.subTest(field=field, value=value), self.assertRaises(UpdateError):
                parse_update_manifest(broken, "windows")

    def test_download_checks_size_and_hash_without_following_redirects(self):
        data = b"MZtest"
        session = Mock()
        session.get.return_value = self.response([data])
        client = KoofrUpdates("https://example.test/dav", "user", "password", session)
        artifact = parse_update_manifest({"schema": 1, "windows": self.artifact()}, "windows")
        with tempfile.TemporaryDirectory() as directory:
            destination = os.path.join(directory, "update.exe")
            client.download(artifact, destination)
            with open(destination, "rb") as downloaded:
                self.assertEqual(downloaded.read(), data)
            self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
            session.get.return_value = self.response([b"MZfail"])
            with self.assertRaises(UpdateError):
                client.download(artifact, destination)
            session.get.return_value = self.response([], status=302)
            with self.assertRaises(UpdateError):
                client.download(artifact, destination)

    def test_manifest_is_read_from_the_private_update_folder(self):
        session = Mock()
        data = {"schema": 1, "windows": self.artifact()}
        session.get.return_value = self.response([json.dumps(data).encode()])
        client = KoofrUpdates("https://example.test/dav", "user", "password", session)
        artifact = client.manifest("windows")
        self.assertEqual(artifact.version, "v3.2.4")
        self.assertEqual(session.get.call_args.args[0],
                         "https://example.test/dav/StreamNator/updates/updates.json")
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])

    def test_requires_https_and_rejects_embedded_credentials(self):
        for url in ("http://example.test", "https://user:pass@example.test", "https://["):
            with self.subTest(url=url), self.assertRaises(UpdateError):
                KoofrUpdates(url, "user", "password", Mock())

    def test_replacement_script_quotes_paths_and_retains_backup(self):
        script = replacement_script("C:\\O'Brien\\new.exe", "C:\\O'Brien\\app.exe",
                                    "C:\\O'Brien", 123, "C:\\O'Brien\\backup")
        self.assertIn("C:\\O''Brien\\new.exe", script)
        self.assertIn("[IO.File]::Replace($source, $destination, $backup)", script)
        self.assertIn("[IO.File]::Replace($backup, $destination, $failed)", script)
        self.assertIn("WaitForExit(30000)", script)

    def test_prepare_preserves_other_platform_and_never_overwrites_same_version(self):
        with tempfile.TemporaryDirectory() as directory:
            windows = os.path.join(directory, "app.exe")
            android = os.path.join(directory, "app.apk")
            output = os.path.join(directory, "publish")
            with open(windows, "wb") as file:
                file.write(b"MZoriginal")
            with open(android, "wb") as file:
                file.write(b"APK")
            first = prepare(output, windows, "v3.2.4")
            both = prepare(output, android=android, android_version="1.0.1",
                           android_version_code=2)
            self.assertEqual(first["windows"], both["windows"])
            self.assertEqual(both["android"]["version_code"], 2)
            with open(windows, "wb") as file:
                file.write(b"MZchanged")
            with self.assertRaises(ValueError):
                prepare(output, windows, "v3.2.4")
            with open(os.path.join(output, first["windows"]["filename"]), "rb") as file:
                self.assertEqual(file.read(), b"MZoriginal")


if __name__ == "__main__":
    unittest.main()
