"""Promote a legacy numeric Beta without rebuilding its signed archive."""

import base64
import os
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


SPARKLE = "http://www.andymatuschak.org/xml-namespaces/sparkle"
ET.register_namespace("sparkle", SPARKLE)


def validated_item(tree: ET.ElementTree, archive: Path, version: str,
                   build: str, prefix: str, name: str) -> tuple[ET.Element, str]:
    items = tree.getroot().findall("./channel/item")
    matches = [item for item in items if item.findtext(f"{{{SPARKLE}}}shortVersionString") == version
               and item.findtext(f"{{{SPARKLE}}}version") == build]
    if len(matches) != 1:
        raise ValueError(f"expected one appcast item for {name} {version} ({build})")
    item = matches[0]
    channel = item.find(f"{{{SPARKLE}}}channel")
    if channel is not None and channel.text != "beta":
        raise ValueError("current update is not on the beta or Release channel")
    enclosure = item.find("enclosure")
    if enclosure is None:
        raise ValueError("update has no archive enclosure")
    expected_url = f"{prefix.rstrip('/')}/{name}-{version}.dmg"
    if enclosure.get("url") != expected_url:
        raise ValueError("update download URL does not match the archive")
    if enclosure.get("length") != str(archive.stat().st_size):
        raise ValueError("update archive length does not match the appcast")
    signature = enclosure.get(f"{{{SPARKLE}}}edSignature")
    if not signature:
        raise ValueError("update archive has no Sparkle signature")
    try:
        if len(base64.b64decode(signature, validate=True)) != 64:
            raise ValueError("invalid Sparkle signature length")
    except ValueError as error:
        raise ValueError("invalid Sparkle signature") from error
    return item, signature


def promote(appcast: Path, archive: Path, version: str, build: str, prefix: str, name: str) -> bool:
    tree = ET.parse(appcast)
    item, _ = validated_item(tree, archive, version, build, prefix, name)
    channel = item.find(f"{{{SPARKLE}}}channel")
    if channel is None:
        return False
    item.remove(channel)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=appcast.parent, prefix=".appcast.",
                                         suffix=".xml", delete=False) as output:
            temporary = Path(output.name)
            tree.write(output, encoding="utf-8", xml_declaration=True)
        os.replace(temporary, appcast)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True
