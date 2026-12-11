from __future__ import annotations

import xml.etree.ElementTree as ET


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_xml(text: str) -> ET.Element:
    if len(text) > 1_500_000:
        raise ValueError("That file is larger than Bench will read (1.5 MB).")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError("This export includes a document type Bench will not parse.")
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError("Bench could not read that file as XML.") from exc


def text_of(node: ET.Element | None) -> str:
    if node is None:
        return ""
    return "".join(node.itertext()).strip()
