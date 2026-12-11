from __future__ import annotations

from bench.models import Project
from bench.parsers.acd import parse_acd
from bench.parsers.iec import parse_exp, parse_plcopen, parse_schneider, parse_simatic, parse_st_file
from bench.parsers.l5x import parse_l5x

__all__ = ["parse_acd", "parse_program"]


def parse_program(filename: str, text: str) -> Project:
    lower = filename.lower()
    if len(text) > 1_500_000:
        raise ValueError("That file is larger than Bench will read (1.5 MB).")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError("This export includes a document type Bench will not parse.")
    if lower.endswith(".l5x") or "RSLogix5000Content" in text:
        return parse_l5x(text, filename)
    if "plcopen.org" in text or "<pou " in text.lower():
        vendor = "schneider" if "schneider" in lower else "codesys"
        return parse_plcopen(text, filename, vendor)
    if "SW.Blocks" in text or "siemens.com/automation" in text:
        return parse_simatic(text, filename)
    if lower.endswith((".xef", ".zef")) or "FichDesc" in text or "<STSource" in text:
        return parse_schneider(text, filename)
    if lower.endswith(".exp") or re_program(text):
        return parse_exp(text, filename)
    if lower.endswith((".st", ".scl")) or "END_IF" in text.upper():
        vendor = "siemens" if lower.endswith(".scl") else "codesys"
        return parse_st_file(text, filename, vendor)
    raise ValueError("Import an L5X, SimaticML, PLCopen, XEF, ST, SCL, or EXP export.")


def re_program(text: str) -> bool:
    upper = text.upper()
    return "END_PROGRAM" in upper or "END_FUNCTION_BLOCK" in upper
