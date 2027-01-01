from contextlib import ExitStack, chdir
from dataclasses import replace
import json
import beta_attempt as beta
import github_release as github
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from rolling import RollingRelease, FEED, NS
from storage import publish_update
from support import SAMPLE
from versions import select_rolling


class RollingTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(chdir(stack.enter_context(tempfile.TemporaryDirectory())))
        stack.enter_context(patch.dict(os.environ, {}, clear=True))
        self.project = replace(SAMPLE, version="1.0.0", workflow="rolling", standalone_beta=True)
        self.release = RollingRelease(self.project)
        self.published = Path("published.xml")
        FEED.parent.mkdir(parents=True)

    def feed(self, path, *items):
        root = ET.Element("rss")
        channel = ET.SubElement(root, "channel")
        for version, build, kind in items:
            item = ET.SubElement(channel, "item")
            ET.SubElement(item, NS + "version").text = str(build)
            ET.SubElement(item, NS + "shortVersionString").text = version
            if kind:
                ET.SubElement(item, NS + "channel").text = kind
            ET.SubElement(item, "enclosure").set(NS + "edSignature", "signature")
        ET.ElementTree(root).write(path)

    def test_inventory_local_archives_and_remote_promotions_reserve_builds(self):
        self.feed(FEED, ("1.0.0", 2, "beta"), ("1.0.1-staging.2", 5, "staging"))
        self.feed(self.published, ("1.0.0", 2, None), ("1.0.1-beta.1", 4, "beta"))
        (FEED.parent / "Example-1.0.1-beta.3.dmg").touch()
        info = self.project.app / "Contents/Info.plist"
        info.parent.mkdir(parents=True)
        info.write_bytes(plistlib.dumps({"CFBundleVersion": "8"}))
        inventory = [{"version": "1.0.1-beta.2", "build": "7"}]
        self.assertEqual(select_rolling(self.project, "beta", self.published, inventory),
                         ("1.0.1-beta.4", 9, False))
        self.assertEqual(select_rolling(self.project, "release", self.published, inventory),
                         ("1.0.1", 9, False))
        items = ET.parse(FEED).findall("./channel/item")
        self.assertEqual([i.findtext(NS + "version") for i in items], ["5", "4", "2"])
        self.assertIsNone(items[-1].find(NS + "channel"))

    def test_rollback_rejected_but_matching_retry_and_numeric_promotion_allowed(self):
        def guard(channel):
            self.release.guard_feed(self.published, "1.0.0", "3", channel, "signature")

        with patch("rolling.fetch_feed"):
            self.feed(self.published, ("1.0.0", 3, "beta"))
            guard("beta")
            guard("release")
            self.feed(self.published, ("1.0.0", 3, None))
            with self.assertRaisesRegex(SystemExit, "conflicts"):
                guard("beta")
            self.feed(self.published, ("1.0.1", 4, None))
            with self.assertRaisesRegex(SystemExit, "newer"):
                guard("release")

    def test_standalone_must_match_update_source_before_publication(self):
        archive = FEED.parent / "Example-1.0.0-beta.1.dmg"
        source = {"build": "2", "version": "1.0.0-beta.1", "commit": "a" * 40}
        archive.with_suffix(".source.json").write_text(json.dumps(source))
        standalone = Path("dist/standalone/Example-Beta-1.0.0-beta.1.source.json")
        standalone.parent.mkdir()
        standalone.write_text(json.dumps(dict(source, commit="b" * 40)))
        with self.assertRaisesRegex(SystemExit, "standalone Beta"):
            self.release.github_assets("beta", source["version"], "2", archive)

    def test_never_publishes_feed_after_corrupted_r2_upload(self):
        image = Path("Example-1.0.0.dmg")
        image.write_bytes(b"signed")
        FEED.write_bytes(b"feed")
        writes = []

        def wrangler(*args):
            if "put" in args:
                writes.append(args[3])
            if "get" in args:
                Path("received.dmg").write_bytes(b"corrupt")

        with patch("storage.wrangler", wrangler), self.assertRaisesRegex(SystemExit, "R2 download"):
            publish_update(self.project, image, FEED, Path("."), guard=lambda _: None)
        self.assertEqual(writes, ["example-updates/updates/Example-1.0.0.dmg"])

    def test_beta_builds_both_installers_but_advertises_only_the_update(self):
        tools = Path("Sparkle/SourcePackages/artifacts/sparkle/Sparkle/bin")
        tools.mkdir(parents=True)
        os.environ["EXAMPLE_DERIVED_DATA"] = "Sparkle"
        for tool in ("generate_keys", "generate_appcast", "sign_update"):
            (tools / tool).touch(mode=0o755)
        self.feed(self.published, ("1.0.0", 2, None))
        builds = []

        def build(*command, env=None):
            if command == ("make", "distribution"):
                builds.append(env["CONFIGURATION"])
                beta = builds[-1] == "beta"
                app = "Example Beta" if beta else "Example"
                contents = Path(f"dist/{app}.app/Contents")
                contents.mkdir(parents=True)
                (contents / "Info.plist").write_bytes(plistlib.dumps({
                    "CFBundleShortVersionString": env["EXAMPLE_VERSION"],
                    "CFBundleVersion": env["EXAMPLE_BUILD_NUMBER"],
                    "CFBundleIdentifier": "org.example.App.beta" if beta else "org.example.App",
                    **({} if beta else {"SUFeedURL": env["EXAMPLE_SPARKLE_FEED_URL"],
                                        "SUPublicEDKey": env["EXAMPLE_SPARKLE_PUBLIC_ED_KEY"]}),
                }))
                record = "beta-release-source.json" if beta else "release-source.json"
                Path("dist", record).write_text(json.dumps({
                    "version": env["EXAMPLE_VERSION"], "build": env["EXAMPLE_BUILD_NUMBER"], "commit": "a" * 40,
                }))

        def package(app, image):
            image.parent.mkdir(exist_ok=True)
            image.write_bytes(app.stem.encode())

        def generate(channel, build, feed, folder):
            self.assertEqual([p.name for p in folder.glob("*.dmg")], ["Example-1.0.1-beta.1.dmg"])
            self.feed(feed, ("1.0.1-beta.1", build, channel))
            tree = ET.parse(feed)
            tree.find("./channel/item/enclosure").attrib.update(
                length="7", url="https://example.org/updates/Example-1.0.1-beta.1.dmg")
            tree.write(feed)

        Path("website").mkdir()
        Path("website/wrangler.jsonc").write_text('{"routes":[{"pattern":"example.org"}]}')
        with ExitStack() as stack:
            for name in ("check_credentials", "notarize", "verify_signature"):
                stack.enter_context(patch.object(self.release, name))
            stack.enter_context(patch.object(self.release, "generate_feed", generate))
            stack.enter_context(patch.object(self.release, "make_image", package))
            stack.enter_context(patch("rolling.run", build))
            stack.enter_context(patch("rolling.fetch_feed", lambda _, path: path.write_bytes(self.published.read_bytes())))
            for name in ("check_website", "github.check_access", "github.inventory"):
                stack.enter_context(patch("rolling." + name, return_value=[]))
            stored = stack.enter_context(patch("rolling.publish_update"))
            published = stack.enter_context(patch("rolling.github.publish"))
            self.release.start("beta")
            self.assertEqual(builds, ["release", "beta"])
            self.assertEqual(stored.call_args.args[1].name, "Example-1.0.1-beta.1.dmg")
            self.assertEqual([p.name for p in published.call_args.args[4]], [
                "Example-1.0.1-beta.1.dmg", "Example-Beta-1.0.1-beta.1.dmg", "SHA256SUMS.txt",
                "Example-1.0.1-beta.1.source.json",
            ])

            with patch.dict(os.environ, MACOS_RELEASE_BETA_SHA="a" * 40, MACOS_RELEASE_BETA_RESULT="result"):
                original = FEED.read_bytes()
                with patch("beta_attempt.output", side_effect=["", "a" * 40]), \
                        patch("github_release.remote_ref", return_value="b" * 40), beta.hosted():
                    self.release.prepare("beta")
                self.assertEqual(json.loads(Path("result").read_text()), {"result": "superseded"})
                self.assertEqual(FEED.read_bytes(), original)
                published.side_effect = github.GitHubUnavailable("timeout")
                with patch("github_release.time.sleep"), self.assertRaises(github.GitHubUnavailable), beta.hosted():
                    self.release.publish("beta")
                receipt = json.loads(Path("result").read_text())
                os.environ["MACOS_RELEASE_BETA_RESUME"] = json.dumps(receipt["prepared"])
                published.side_effect = None
                with self.assertRaisesRegex(SystemExit, "appcast changed"):
                    self.release.publish("beta")
                self.published.write_bytes(FEED.read_bytes())
                self.release.publish("beta")
                self.assertEqual(stored.call_count, 2)  # No R2 writes during either recovery.
                self.assertEqual(builds, ["release", "beta"])
