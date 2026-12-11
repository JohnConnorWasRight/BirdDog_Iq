from __future__ import annotations

import re

from bench.logic import parse_structured_text, project_from_text
from bench.models import Project, Tag
from bench.xmlutil import local, parse_xml, text_of


def parse_st_file(text: str, filename: str, vendor: str) -> Project:
    if len(text) > 1_500_000:
        raise ValueError("That file is larger than Bench will read (1.5 MB).")
    routine = re.sub(r"\.[^.]+$", "", filename) or "StructuredText"
    if routine.islower():
        routine = routine[:1].upper() + routine[1:]
    return project_from_text(text, filename, vendor, routine, routine)


_VAR_WORDS = {"VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT"}


def _declarations(block: str) -> list[Tag]:
    tags: list[Tag] = []
    for line in block.splitlines():
        comment = ""
        if "(*" in line and "*)" in line:
            comment = line.split("(*", 1)[1].split("*)", 1)[0].strip()
            line = line.split("(*", 1)[0]
        name, sep, rest = line.partition(":")
        name = name.strip()
        if not sep or not name or not (name[0].isalpha() or name[0] == "_"):
            continue
        if any(not (char.isalnum() or char == "_") for char in name):
            continue
        type_name = rest.strip().split(";", 1)[0].split()
        if not type_name:
            continue
        tags.append(Tag(name, comment, type_name[0], 0))
    return tags


def parse_exp(text: str, filename: str) -> Project:
    if len(text) > 1_500_000:
        raise ValueError("That file is larger than Bench will read (1.5 MB).")
    routine = "Program"
    tags: list[Tag] = []
    spans: list[tuple[int, int]] = []
    index = 0
    size = len(text)
    pending: int | None = None
    while index < size:
        char = text[index]
        if not (char.isalpha() or char == "_"):
            index += 1
            continue
        end = index + 1
        while end < size and (text[end].isalnum() or text[end] == "_"):
            end += 1
        word = text[index:end].upper()
        if word in {"PROGRAM", "FUNCTION_BLOCK"} and routine == "Program":
            cursor = end
            while cursor < size and text[cursor].isspace():
                cursor += 1
            name_end = cursor
            while name_end < size and (text[name_end].isalnum() or text[name_end] == "_"):
                name_end += 1
            if name_end > cursor and (text[cursor].isalpha() or text[cursor] == "_"):
                routine = text[cursor:name_end]
        if pending is None and word in _VAR_WORDS:
            pending = index
        elif pending is not None and word == "END_VAR":
            tags.extend(_declarations(text[pending:index]))
            spans.append((pending, end))
            pending = None
        index = end
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts.append(text[cursor:start])
        parts.append(" ")
        cursor = end
    parts.append(text[cursor:])
    project = project_from_text("".join(parts), filename, "codesys", routine, routine)
    if tags:
        declared = {tag.name for tag in tags}
        project.tags = tags + [tag for tag in project.tags if tag.name not in declared]
    project.name = routine
    project.controller = routine
    return project


def _collect_st(node) -> str:
    chunks: list[str] = []
    for child in node.iter():
        if local(child.tag) in {"ST", "xhtml", "p"} or child is node:
            text = text_of(child)
            if text:
                chunks.append(text)
                break
    return chunks[0] if chunks else text_of(node)


def parse_plcopen(text: str, filename: str, vendor: str = "codesys") -> Project:
    root = parse_xml(text)
    rungs = []
    tags: list[Tag] = []
    program = "Project"
    for pou in root.iter():
        if local(pou.tag) != "pou":
            continue
        program = pou.attrib.get("name", program)
        for variable in pou.iter():
            if local(variable.tag) != "variable":
                continue
            name = variable.attrib.get("name", "")
            if not name:
                continue
            datatype = "BOOL"
            description = ""
            for child in variable.iter():
                if local(child.tag) in {"BOOL", "INT", "DINT", "REAL", "WORD"}:
                    datatype = local(child.tag)
                elif local(child.tag) in {"documentation", "documentation"}:
                    description = text_of(child)
            tags.append(Tag(name, description, datatype, 0))
        for body in pou.iter():
            if local(body.tag) != "ST":
                continue
            source = text_of(body)
            rungs.extend(parse_structured_text(source, program, program))
    if not rungs:
        raise ValueError("No structured-text body was found in that PLCopen export.")
    if not tags:
        names: set[str] = set()
        for rung in rungs:
            for coil in rung.coils:
                names.add(coil.tag)
        tags = [Tag(name, "", "BOOL", 0) for name in sorted(names)]
    return Project(program, program, vendor, filename, tags, rungs)


def parse_simatic(text: str, filename: str) -> Project:
    root = parse_xml(text)
    name = "Block"
    for node in root.iter():
        if local(node.tag) == "Name" and (node.text or "").strip():
            name = node.text.strip()
            break
    tokens: list[str] = []
    for node in root.iter():
        if local(node.tag) == "Token" and "Text" in node.attrib:
            tokens.append(node.attrib["Text"])
        elif local(node.tag) == "NewLine":
            tokens.append("\n")
    source = "".join(tokens).strip()
    if not source:
        for node in root.iter():
            if local(node.tag) == "StructuredText":
                source = text_of(node)
                break
    if not source:
        raise ValueError("No SCL network was found in that SimaticML export.")
    project = project_from_text(source, filename, "siemens", name, name)
    members: list[Tag] = []
    for node in root.iter():
        if local(node.tag) != "Member" or "Name" not in node.attrib:
            continue
        comment = ""
        for child in list(node):
            if local(child.tag) == "Comment":
                comment = text_of(child)
        members.append(
            Tag(node.attrib["Name"], comment, node.attrib.get("Datatype", "Bool"), 0)
        )
    if members:
        declared = {tag.name for tag in members}
        project.tags = members + [tag for tag in project.tags if tag.name not in declared]
    project.name = name
    project.controller = name
    return project


def parse_schneider(text: str, filename: str) -> Project:
    root = parse_xml(text)
    name = "Program"
    routine = "Main"
    for node in root.iter():
        text_value = (node.text or "").strip()
        if not text_value:
            continue
        if local(node.tag) == "name" and name == "Program":
            name = text_value
        elif local(node.tag) == "identProgram":
            routine = text_value
    tags: list[Tag] = []
    for node in root.iter():
        if local(node.tag) != "variable":
            continue
        var_name = node.attrib.get("name", "")
        if not var_name:
            continue
        comment = ""
        for child in list(node):
            if local(child.tag) == "comment":
                comment = text_of(child)
        tags.append(Tag(var_name, comment, node.attrib.get("typeName", "BOOL"), 0))
    source = ""
    for node in root.iter():
        if local(node.tag) in {"STSource", "ST"} and text_of(node):
            source = text_of(node)
            break
    if not source:
        raise ValueError("No structured-text source was found in that Control Expert export.")
    project = project_from_text(source, filename, "schneider", name, routine)
    if tags:
        declared = {tag.name for tag in tags}
        project.tags = tags + [tag for tag in project.tags if tag.name not in declared]
    project.name = name
    project.controller = name
    project.vendor = "schneider"
    return project
