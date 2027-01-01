"""Rolling update directory, per-archive signatures, staging and Beta promotion."""

import json
import os
from pathlib import Path
import plistlib
import shutil
import tempfile
import xml.etree.ElementTree as ET

from apple import Signing, keychain
import github_release as github
import beta_attempt as beta
from project import require, run, sha256
import promotion
from storage import check_website, fetch_feed, publish_update
from versions import SPARKLE, build_number, parse_version, read_feed, select_rolling

UPDATES = Path("dist/updates")
FEED = UPDATES / "appcast.xml"
NS = f"{{{SPARKLE}}}"


def staged(app, channel=None):
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    version = info["CFBundleShortVersionString"]
    _, suffix, _ = parse_version(version)
    require(not channel or not suffix or suffix == channel,
            f"Staged version {version} does not match the {channel} channel.")
    return version, str(build_number(info["CFBundleVersion"]))


def source_record(path, version, build):
    source = json.loads(path.read_text())
    require((source["version"], source["build"]) == (version, build),
            "Release source metadata does not match the staged app. Rebuild the archive.")
    return source


def check_item(feed, archive, project, channel, version, build):
    item = read_feed(feed).find("./channel/item")
    require(item is not None, "Appcast has no update item.")
    enclosure = item.find("enclosure")
    require(enclosure is not None, "Appcast has no enclosure.")
    checks = (
        (item.findtext(NS + "shortVersionString"), version, "version"),
        (item.findtext(NS + "version"), build, "build number"),
        (item.findtext(NS + "channel") or "release", channel, "channel"),
        (enclosure.get("url"), f"{project.updates}/{archive.name}", "download URL"),
        (enclosure.get("length"), str(archive.stat().st_size), "archive length"),
    )
    for actual, expected, label in checks:
        require(actual == expected, f"appcast {label} is {actual!r}, expected {expected!r}")
    signature = enclosure.get(NS + "edSignature")
    require(signature, "Unsigned update.")
    return signature


class RollingRelease(Signing):
    def archive(self, edition):
        name = self.project.name
        app = self.project.app
        target = UPDATES
        record = Path("dist/release-source.json")
        suffix = ""
        if edition == "beta":
            require(self.project.standalone_beta, "Standalone Beta is disabled.")
            app = Path(f"dist/{name} Beta.app")
            name += "-Beta"
            target = Path("dist/standalone")
            record = Path("dist/beta-release-source.json")
        elif edition == "chromium":
            app = Path(f"dist/{name} Chromium.app")
            name += "-Chromium"
            suffix = "-" + os.uname().machine
            record = Path("dist/chromium-release-source.json")
        else:
            require(edition == "webkit", "Expected webkit, beta or chromium.")
        version, build = staged(app)
        expected_id = self.project.bundle_id + ("" if edition == "webkit" else "." + edition)
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        require(info.get("CFBundleIdentifier") == expected_id, "Staged bundle identifier differs from release.toml.")
        if edition == "webkit":
            require(info.get("SUFeedURL") == self.project.feed and info.get("SUPublicEDKey") == self.project.public_key,
                    "Staged app has the wrong Sparkle feed or public key.")
        else:
            require("SUFeedURL" not in info, "Standalone installers must not use the regular update feed.")
        source_record(record, version, build)
        image = target / f"{name}-{version}{suffix}.dmg"
        self.make_image(app, image)
        shutil.copyfile(record, image.with_suffix(".source.json"))
        print(f"Created {image}")
        return image

    def prepare(self, channel):
        version, build = staged(self.project.app, channel)
        archive = UPDATES / f"{self.project.name}-{version}.dmg"
        require(archive.is_file(), f"No update archive at {archive}.")
        with tempfile.TemporaryDirectory(dir=UPDATES) as tmp:
            feed = Path(tmp) / "appcast.xml"
            if FEED.exists():
                shutil.copyfile(FEED, feed)
            self.generate_feed(channel, build, feed, UPDATES)
            check_item(feed, archive, self.project, channel, version, build)
            # Leave the previous rolling feed untouched on timeout or supersession.
            if channel == "beta":
                beta.check_rolling_tip()
            feed.replace(FEED)
        print(f"Prepared {channel} appcast in {FEED}.")

    def verify_signature(self, archive, signature):
        if self.project.credentials():
            keychain("verify-sparkle", self.project.public_key, signature, archive)
        else:
            self.check_sparkle()
            self.sparkle("sign_update", "--verify", archive, signature)

    def promote_legacy(self, version, build):
        require(staged(self.project.app) == (version, str(build)) and "-" not in version,
                "Stage the matching published numeric Beta to promote it.")
        image = UPDATES / f"{self.project.name}-{version}.dmg"
        args = (image, version, str(build), self.project.updates, self.project.name)
        _, signature = promotion.validated_item(ET.parse(FEED), *args)
        self.verify_signature(image, signature)
        run("xcrun", "stapler", "validate", image)
        promotion.promote(FEED, *args)
        self.publish("release", reuse=True)

    def github_assets(self, channel, version, build, image):
        files = [image]
        source = source_record(image.with_suffix(".source.json"), version, build)
        if self.project.standalone_beta and channel == "beta" and "-beta." in version:
            standalone = Path(f"dist/standalone/{self.project.name}-Beta-{version}.dmg")
            require(json.loads(standalone.with_suffix(".source.json").read_text()) == source,
                    "The standalone Beta must match the update build and source commit.")
            run("codesign", "--verify", "--strict", standalone)
            run("xcrun", "stapler", "validate", standalone)
            files.append(standalone)
        return files, source["commit"]

    def publish_github(self, channel, version, build, image, installers, commit):
        with tempfile.TemporaryDirectory() as tmp:
            checksum = Path(tmp) / "SHA256SUMS.txt"
            checksum.write_text("".join(f"{sha256(file)}  {file.name}\n" for file in installers))
            files = [*installers, checksum, image.with_suffix(".source.json")]
            notes = Path(tmp) / "notes.md"
            name = self.project.name
            beta_note = (f"Choose `{name}-Beta-` to install {name} Beta alongside {name}. "
                         f"Download new standalone builds here. The regular installer updates {name} in place.\n\n"
                         if len(installers) > 1 else "")
            notes.write_text(
                f"{name} {version} (build {build}). Source commit `{commit}`.\n\n"
                f"{beta_note}Download the Developer ID signed, notarized DMG and drag the app to Applications. "
                f"Requires macOS {self.project.minimum_os} or later on Apple silicon. {self.project.notes}\n\n"
                "`SHA256SUMS.txt` contains the installer checksums.\n")
            github.retry_github(github.publish, self.project, channel, version, commit, files, notes)

    def guard_feed(self, path, version, build, channel, signature):
        # A publication retry may follow a partial upload or a newer release on another Mac.
        fetch_feed(self.project, path)
        if not path.exists():
            return
        for item in read_feed(path).findall("./channel/item"):
            live = build_number(item.findtext(NS + "version", ""))
            require(live <= int(build), "A newer build is live. Refusing to roll back the appcast.")
            if live == int(build):
                current = item.findtext(NS + "channel") or "release"
                promotion_allowed = channel == "release" and current == "beta" and "-" not in version
                enclosure = item.find("enclosure")
                require((current == channel or promotion_allowed) and
                        item.findtext(NS + "shortVersionString") == version and enclosure is not None and
                        enclosure.get(NS + "edSignature") == signature,
                        "The live build conflicts with the prepared update.")

    def publish(self, channel, *, reuse=False, access_checked=False):
        project = self.project
        version, build = staged(project.app, channel)
        image = UPDATES / f"{project.name}-{version}.dmg"
        config = json.loads(Path("website/wrangler.jsonc").read_text())
        require("https://" + config["routes"][0]["pattern"] == project.domain,
                "Release URL must match the Worker custom domain.")
        signature = check_item(FEED, image, project, channel, version, build)
        if channel != "staging":
            if not access_checked:
                github.retry_github(github.check_access, project.repo)
            installers, commit = self.github_assets(channel, version, build, image)
        self.verify_signature(image, signature)
        run("hdiutil", "verify", "-quiet", image)
        run("xcrun", "stapler", "validate", image)
        run("codesign", "--verify", "--deep", "--strict", project.app)
        pending = beta.resume() if channel == "beta" else None
        with tempfile.TemporaryDirectory() as tmp:
            if pending:
                require(pending == dict(commit=commit, version=version, build=int(build)),
                        "Prepared build changed during recovery.")
                live = Path(tmp) / "live.xml"
                fetch_feed(project, live)
                require(live.is_file() and sha256(live) == sha256(FEED), "Published appcast changed during recovery.")
            else:
                check_website(project)
                publish_update(project, image, FEED, Path(tmp), reuse=reuse,
                               guard=lambda path: self.guard_feed(path, version, build, channel, signature))
        if channel != "staging":
            with beta.publishing(commit, version, build):
                self.publish_github(channel, version, build, image, installers, commit)
        print(f"Published {project.name} {version} ({build}) {channel} update.")

    def start(self, channel):
        project = self.project
        if channel != "check-release-credentials":
            with tempfile.TemporaryDirectory() as tmp:
                published = Path(tmp) / "published.xml"
                fetch_feed(project, published)
                inventory = []
                if channel != "staging":
                    github.retry_github(github.check_access, project.repo)
                    inventory = github.inventory(project)
                version, build, legacy = select_rolling(project, channel, published, inventory)
                if legacy:
                    self.promote_legacy(version, build)
                    return
        tools = [project.tools / tool for tool in ("generate_keys", "generate_appcast", "sign_update")]
        if not all(os.access(tool, os.X_OK) for tool in tools):
            run(*project.setup)
            require(all(os.access(tool, os.X_OK) for tool in tools), "Setup did not resolve Sparkle tools.")
        self.check_credentials()
        if channel == "check-release-credentials":
            return
        print(f"Preparing {project.name} {version} ({build}) for {channel}.")
        check_website(project, check_bucket=True)
        env = dict(os.environ, BROWSER_ENGINE="webkit", **project.distribution_env(version, build, channel))
        editions = ["release"]
        if channel == "beta" and project.standalone_beta:
            editions.append("beta")
        for edition in editions:
            run(*project.build, env=dict(env, CONFIGURATION=edition))
            app = project.app if edition == "release" else Path(f"dist/{project.name} Beta.app")
            require(staged(app) == (version, str(build)), "Staged version differs from requested version.")
            image = self.archive("webkit" if edition == "release" else edition)
            self.notarize(image, image, image.with_suffix(".notary.json"))
        self.prepare(channel)
        self.publish(channel, access_checked=True)
