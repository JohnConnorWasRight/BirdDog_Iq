from __future__ import annotations

import xml.etree.ElementTree as ET

from bench.drivers import safe_tag
from bench.logic import parse_neutral, parse_structured_text
from bench.models import Project, Rung, Tag
from bench.xmlutil import local, parse_xml, text_of


def _number(raw: str) -> float:
    if raw == "":
        return 0
    try:
        return float(raw)
    except ValueError:
        return 0


def parse_l5x(text: str, source_label: str) -> Project:
    root = parse_xml(text)
    controller_name = "Controller"
    for node in root.iter():
        if local(node.tag) == "Controller" and node.attrib.get("Name"):
            controller_name = node.attrib["Name"]
            break

    tags: list[Tag] = []
    seen: set[str] = set()
    for node in root.iter():
        if local(node.tag) != "Tag":
            continue
        name = node.attrib.get("Name", "")
        if not name or name in seen or not safe_tag(name):
            continue
        seen.add(name)
        description = ""
        data = ""
        for child in list(node):
            if local(child.tag) == "Description":
                description = text_of(child)
            elif local(child.tag) == "Data":
                data = text_of(child)
        tags.append(
            Tag(name, description, node.attrib.get("DataType", "BOOL"), _number(data))
        )

    rungs: list[Rung] = []
    for program in root.iter():
        if local(program.tag) != "Program":
            continue
        program_name = program.attrib.get("Name", "Program")
        for routine in program.iter():
            if local(routine.tag) != "Routine":
                continue
            routine_name = routine.attrib.get("Name", "Routine")
            routine_type = routine.attrib.get("Type", "RLL").upper()
            if routine_type == "ST" or any(local(child.tag) == "STContent" for child in routine.iter()):
                lines = [
                    text_of(node)
                    for node in routine.iter()
                    if local(node.tag) == "Line"
                ]
                source = "\n".join(line for line in lines if line)
                rungs.extend(parse_structured_text(source, program_name, routine_name))
                continue
            index = 0
            for node in routine.iter():
                if local(node.tag) != "Rung":
                    continue
                body = ""
                comment = ""
                for child in list(node):
                    if local(child.tag) == "Text":
                        body = text_of(child)
                    elif local(child.tag) == "Comment":
                        comment = text_of(child)
                if not body:
                    index += 1
                    continue
                logic, coils = parse_neutral(body)
                raw = node.attrib.get("Number")
                number = index if raw in (None, "") else int(float(raw))
                rungs.append(
                    Rung(program_name, routine_name, number, comment, body, "ladder", logic, coils)
                )
                index += 1

    if not rungs:
        raise ValueError("No ladder or structured-text routines were found in that export.")
    if len(rungs) > 8000 or len(tags) > 5000:
        raise ValueError("That export is larger than Bench will load.")
    return Project(controller_name, controller_name, "rockwell", source_label, tags, rungs)
