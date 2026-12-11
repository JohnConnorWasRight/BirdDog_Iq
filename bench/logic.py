from __future__ import annotations

import re

from bench.models import (
    CitedRung,
    Coil,
    Expr,
    FailedCheck,
    Finding,
    Project,
    Rung,
    TraceStep,
)

ValueFn = "callable"


def parse_neutral(text: str) -> tuple[Expr, list[Coil]]:
    source = re.sub(r";\s*$", "", text).strip()
    parser = _Neutral(source)
    items = parser.sequence(set())
    logic = items[0] if len(items) == 1 else Expr("and", items)
    return logic, parser.coils


_CALL = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\(")


class _Neutral:
    def __init__(self, source: str) -> None:
        self.source = source
        self.i = 0
        self.coils: list[Coil] = []

    def skip(self) -> None:
        while self.i < len(self.source) and self.source[self.i].isspace():
            self.i += 1

    def sequence(self, stop: set[str]) -> list[Expr]:
        items: list[Expr] = []
        while self.i < len(self.source):
            self.skip()
            if self.i >= len(self.source) or self.source[self.i] in stop:
                break
            if self.source[self.i] == "[":
                self.i += 1
                options: list[Expr] = []
                while self.i < len(self.source) and self.source[self.i] != "]":
                    self.skip()
                    if self.i < len(self.source) and self.source[self.i] == ",":
                        self.i += 1
                        continue
                    if self.i < len(self.source) and self.source[self.i] == "]":
                        break
                    before = self.i
                    sequence = self.sequence({",", "]"})
                    if self.i == before:
                        self.i += 1
                        continue
                    if len(sequence) == 1:
                        options.append(sequence[0])
                    elif sequence:
                        options.append(Expr("and", sequence))
                if self.i < len(self.source) and self.source[self.i] == "]":
                    self.i += 1
                if len(options) == 1:
                    items.append(options[0])
                elif options:
                    items.append(Expr("or", options))
                continue
            match = _CALL.match(self.source, self.i)
            if not match:
                self.i += 1
                continue
            name = match.group(1).upper()
            self.i = match.end()
            start = self.i
            depth = 1
            while self.i < len(self.source) and depth:
                if self.source[self.i] == "(":
                    depth += 1
                elif self.source[self.i] == ")":
                    depth -= 1
                if depth:
                    self.i += 1
            args = self.source[start : self.i]
            if self.i < len(self.source) and self.source[self.i] == ")":
                self.i += 1
            tag = args.split(",")[0].strip()
            if not tag:
                continue
            if name in {"OTE", "OTL", "OTU"}:
                self.coils.append(Coil(name.lower(), tag))
            elif name == "XIC":
                items.append(Expr("xic", tag=tag))
            elif name == "XIO":
                items.append(Expr("xio", tag=tag))
        return items


def _split_top(text: str, word: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for token in re.split(r"(\s+|\(|\))", text):
        if token == "(":
            depth += 1
        elif token == ")":
            depth = max(0, depth - 1)
        if depth == 0 and token.upper() == word:
            parts.append("".join(current))
            current = []
            continue
        current.append(token)
    parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


def _unwrap(text: str) -> str:
    """Drop parentheses that wrap the whole expression, in one pass."""
    value = text.strip()
    n = len(value)
    if n < 2 or value[0] != "(":
        return value
    match_close = [-1] * n
    stack: list[int] = []
    for index, char in enumerate(value):
        if char == "(":
            stack.append(index)
        elif char == ")" and stack:
            match_close[stack.pop()] = index
    start = 0
    end = n
    while True:
        while start < end and value[start].isspace():
            start += 1
        while start < end and value[end - 1].isspace():
            end -= 1
        if start < end and value[start] == "(" and match_close[start] == end - 1:
            start += 1
            end -= 1
            continue
        break
    return value[start:end].strip()


def parse_bool(text: str) -> Expr:
    branches: list[Expr] = []
    for part in _split_top(_unwrap(text), "OR"):
        items: list[Expr] = []
        for raw in _split_top(_unwrap(part), "AND"):
            term = _unwrap(raw)
            negated = bool(re.match(r"NOT\s+", term, re.I))
            tag = re.sub(r"^NOT\s+", "", term, flags=re.I).strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", tag):
                continue
            items.append(Expr("xio" if negated else "xic", tag=tag))
        if len(items) == 1:
            branches.append(items[0])
        else:
            branches.append(Expr("and", items))
    if len(branches) == 1:
        return branches[0]
    return Expr("or", branches)


def _strip_comments(source: str) -> str:
    """Drop (* *) and // comments in one forward pass."""
    parts: list[str] = []
    i = 0
    n = len(source)
    start = 0
    while i < n:
        if source.startswith("(*", i):
            parts.append(source[start:i])
            parts.append(" ")
            end = source.find("*)", i + 2)
            if end == -1:
                return "".join(parts)
            i = end + 2
            start = i
            continue
        if source.startswith("//", i):
            parts.append(source[start:i])
            end = source.find("\n", i + 2)
            if end == -1:
                return "".join(parts)
            i = end
            start = i
            continue
        i += 1
    parts.append(source[start:])
    return "".join(parts)


def _scan_st(text: str):
    """Yield keywords and assignments. Each character is visited once."""
    i = 0
    n = len(text)
    while i < n:
        char = text[i]
        if not (char.isalpha() or char == "_"):
            i += 1
            continue
        j = i + 1
        while j < n and (text[j].isalnum() or text[j] == "_"):
            j += 1
        word = text[i:j]
        upper = word.upper()
        if upper in {"IF", "THEN", "ELSE", "END_IF"}:
            yield ("kw", i, j, upper)
            i = j
            continue
        k = j
        while k < n and text[k].isspace():
            k += 1
        if text.startswith(":=", k):
            k += 2
            while k < n and text[k].isspace():
                k += 1
            value_end = k
            while value_end < n and text[value_end].isalpha():
                value_end += 1
            value = text[k:value_end].upper()
            if value in {"TRUE", "FALSE"}:
                yield ("set", i, value_end, word, value == "TRUE")
                i = value_end
                continue
        i = j


def parse_structured_text(source: str, program: str, routine: str) -> list[Rung]:
    cleaned = _strip_comments(source)
    rungs: list[Rung] = []
    number = 0
    stack: list[dict] = []
    for kind, start, end, *rest in _scan_st(cleaned):
        if kind == "kw":
            word = rest[0]
            if word == "IF":
                stack.append({"if_end": end, "then": None, "else": None, "then_sets": [], "else_sets": []})
                continue
            if not stack:
                continue
            frame = stack[-1]
            if word == "THEN" and frame["then"] is None and frame["else"] is None:
                frame["then"] = (start, end)
            elif word == "ELSE" and frame["then"] is not None and frame["else"] is None:
                frame["else"] = (start, end)
            elif word == "END_IF" and frame["then"] is not None:
                stack.pop()
                number = _emit_if(cleaned, frame, program, routine, number, rungs)
                if number > 8000:
                    break
            continue
        _tag, is_true = rest
        if not stack or stack[-1]["then"] is None:
            continue
        frame = stack[-1]
        bucket = frame["else_sets"] if frame["else"] is not None else frame["then_sets"]
        bucket.append((_tag, is_true))
    return rungs


_MAX_CONDITION = 8_000
_MAX_COILS = 64


def _emit_if(cleaned: str, frame: dict, program: str, routine: str, number: int, rungs: list[Rung]) -> int:
    then_at = frame["then"]
    if then_at is None:
        return number
    raw_condition = cleaned[frame["if_end"] : then_at[0]]
    if len(raw_condition) > _MAX_CONDITION:
        raise ValueError("That IF condition is longer than Bench will trace (8000 characters).")
    then_sets: list[tuple[str, bool]] = frame["then_sets"]
    else_sets: list[tuple[str, bool]] = frame["else_sets"]
    if len(then_sets) + len(else_sets) > _MAX_COILS:
        raise ValueError("That IF statement writes more coils than Bench will trace (64).")
    condition = " ".join(raw_condition.split())
    logic = parse_bool(condition)
    turned_on = [tag for tag, is_true in then_sets if is_true]
    else_clears = {tag for tag, is_true in else_sets if not is_true}
    preview = condition if len(condition) <= 160 else condition[:157] + "..."
    text = f"IF {preview} THEN"
    for tag in turned_on:
        kind = "ote" if tag in else_clears else "otl"
        rungs.append(Rung(program, routine, number, "", text, "st", logic, [Coil(kind, tag)]))
        number += 1
    for tag, is_true in then_sets + else_sets:
        if is_true or (tag in else_clears and tag in turned_on):
            continue
        rungs.append(Rung(program, routine, number, "", text, "st", logic, [Coil("otu", tag)]))
        number += 1
    return number


def _tags_in(expr: Expr, into: set[str]) -> None:
    if expr.op in {"xic", "xio"}:
        into.add(expr.tag)
    else:
        for item in expr.items:
            _tags_in(item, into)


def project_from_text(
    source: str,
    filename: str,
    vendor: str,
    program: str,
    routine: str,
) -> Project:
    rungs = parse_structured_text(source, program, routine)
    if not rungs:
        raise ValueError("No IF/THEN blocks were found in that export.")
    if len(rungs) > 8000:
        raise ValueError("That export has more rungs than Bench will load.")
    names: set[str] = set()
    for rung in rungs:
        _tags_in(rung.logic, names)
        for coil in rung.coils:
            names.add(coil.tag)
    from bench.models import Tag

    return Project(
        name=routine,
        controller=routine,
        vendor=vendor,
        source_label=filename,
        tags=[Tag(name, "", "BOOL", 0) for name in sorted(names)],
        rungs=rungs,
    )


def _is_on(value: float | None) -> bool:
    return value is not None and value != 0


def _show(value: float | None) -> str:
    if value is None:
        return "missing"
    if float(value).is_integer():
        return str(int(value))
    return str(value)


def _where(rung: Rung) -> str:
    return f"{rung.program} / {rung.routine} rung {rung.number}"


def _cite(rung: Rung) -> CitedRung:
    return CitedRung(rung.program, rung.routine, rung.number, rung.text, rung.comment)


def _list_failed(failed: list[FailedCheck]) -> str:
    if not failed:
        return "the recorded values already satisfy it"
    parts = []
    for check in failed:
        if check.need == "on":
            parts.append(f"{check.tag} is {_show(check.actual)}")
        else:
            parts.append(f"{check.tag} is {_show(check.actual)} and this rung needs it off")
    return ", ".join(parts)


def _evaluate(expr: Expr, get) -> tuple[bool, list[FailedCheck]]:
    if expr.op in {"xic", "xio"}:
        actual = get(expr.tag)
        on = _is_on(actual)
        ok = on if expr.op == "xic" else actual is not None and not on
        if ok:
            return True, []
        return False, [
            FailedCheck(
                expr.tag,
                "XIC" if expr.op == "xic" else "XIO",
                actual,
                "on" if expr.op == "xic" else "off",
            )
        ]
    if expr.op == "and":
        if not expr.items:
            return True, []
        parts = [_evaluate(item, get) for item in expr.items]
        failed = [check for ok, checks in parts if not ok for check in checks]
        return not failed, failed
    parts = [_evaluate(item, get) for item in expr.items]
    if any(ok for ok, _checks in parts):
        return True, []
    best = sorted(parts, key=lambda part: len(part[1]))
    return False, best[0][1] if best else []


def _writers(project: Project, tag: str) -> list[Rung]:
    return [rung for rung in project.rungs if any(coil.tag == tag for coil in rung.coils)]


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _named(project: Project, question: str) -> list[str]:
    compact = _norm(question)
    return [
        tag.name
        for tag in project.tags
        if len(_norm(tag.name)) >= 4 and _norm(tag.name) in compact
    ]


_FAULT = re.compile(
    r"won'?t|will not|doesn'?t|does not|cannot|can'?t|stuck|fault|fail|why|off|power|start|unlatch|reset|not on",
    re.I,
)
_WANTS_OFF = re.compile(r"unlatch|reset|stuck on|why is it on|still on|is on", re.I)
_CLOSING = (
    "This trace does not write to the controller. The person who owns the PLC "
    "makes the change in the programming software."
)


def investigate(project: Project, question: str, get) -> Finding:
    asked = question.strip()
    if not asked:
        return Finding("Ask what failed, in plain language.", [], [])
    if not _FAULT.search(asked):
        named = _named(project, asked)
        if named:
            cited = [
                _cite(rung)
                for rung in project.rungs
                if any(
                    name in rung.text or any(coil.tag == name for coil in rung.coils)
                    for name in named
                )
            ]
            bits = " ".join(f"{name} is {_show(get(name))} in the latest recording." for name in named)
            noun = "rung" if len(cited) == 1 else "rungs"
            return Finding(f"{bits} It shows up on {len(cited)} {noun}.", [], cited)

    named = _named(project, asked)
    starts: list[tuple[str, str]] = []
    for tag in named:
        on = _is_on(get(tag))
        if _WANTS_OFF.search(asked) and on:
            starts.append((tag, "off"))
        elif _writers(project, tag):
            starts.append((tag, "off" if on else "on"))

    if not starts:
        inputs: set[str] = set()
        coils: set[str] = set()
        for rung in project.rungs:
            _tags_in(rung.logic, inputs)
            for coil in rung.coils:
                if coil.kind == "ote":
                    coils.add(coil.tag)
        leaves = [tag for tag in coils if tag not in inputs and not _is_on(get(tag))]
        words = [word for word in re.split(r"[^a-z0-9]+", asked.lower()) if len(word) >= 4]
        matched = []
        for tag in leaves:
            record = next((item for item in project.tags if item.name == tag), None)
            hay = f"{tag} {record.description if record else ''}".lower()
            if any(word in hay for word in words):
                matched.append(tag)
        chosen = matched[:2] if matched else (leaves if len(leaves) == 1 else [])
        if not chosen and len(leaves) > 1:
            listed = ", ".join(leaves[:8])
            return Finding(
                f"Several outputs are off: {listed}. Name the one that should be on.",
                [],
                [],
            )
        starts.extend((tag, "on") for tag in chosen)

    steps: list[TraceStep] = []
    seen: set[str] = set()

    def walk(tag: str, need: str, depth: int) -> None:
        if len(steps) >= 12 or depth > 8 or f"{tag}:{need}" in seen:
            return
        seen.add(f"{tag}:{need}")
        actual = get(tag)
        on = _is_on(actual)
        written = _writers(project, tag)
        ote = [rung for rung in written if any(c.tag == tag and c.kind == "ote" for c in rung.coils)]
        otl = [rung for rung in written if any(c.tag == tag and c.kind == "otl" for c in rung.coils)]
        otu = [rung for rung in written if any(c.tag == tag and c.kind == "otu" for c in rung.coils)]
        if need == "on" and not on:
            rung = (ote or otl or [None])[0]
            if rung is None:
                steps.append(
                    TraceStep(tag, actual, need, f"{tag} is off, and no rung in this export writes it.", [], [])
                )
                return
            ok, failed = _evaluate(rung.logic, get)
            reason = (
                f"{tag} is off, but {_where(rung)} is true with the recorded values. "
                "The tag and the logic disagree, so check that this export is current."
                if ok
                else f"{tag} is off. {_where(rung)} is false: {_list_failed(failed)}."
            )
            steps.append(TraceStep(tag, actual, need, reason, failed, [_cite(rung)]))
            if not ok:
                for check in failed[:4]:
                    if _writers(project, check.tag):
                        walk(check.tag, check.need, depth + 1)
            return
        if need == "off" and on and otu:
            rung = otu[0]
            ok, failed = _evaluate(rung.logic, get)
            set_by = (otl or ote or [None])[0]
            how = ""
            if set_by is not None:
                how = f"{_where(set_by)} sets it with {'a latch' if otl else 'a coil'}. "
            reason = (
                f"{tag} is on. {how}{_where(rung)} is the unlatch, and that rung is true in the recording, so the bit should have dropped."
                if ok
                else f"{tag} is on. {how}{_where(rung)} is the unlatch, and that rung is false: {_list_failed(failed)}."
            )
            cited = [_cite(set_by), _cite(rung)] if set_by is not None else [_cite(rung)]
            steps.append(TraceStep(tag, actual, need, reason, failed, cited))
            if not ok:
                for check in failed[:4]:
                    if _writers(project, check.tag):
                        walk(check.tag, check.need, depth + 1)
            return
        if need == "off" and on:
            held = ote[0] if ote else None
            reason = (
                f"{tag} is on because {_where(held)} is true."
                if held
                else f"{tag} is on, and no rung in this export turns it off."
            )
            steps.append(TraceStep(tag, actual, need, reason, [], [_cite(held)] if held else []))

    for tag, need in starts:
        walk(tag, need, 0)

    if not steps:
        if not starts:
            return Finding(
                "Nothing in this export matches that question. Name the output that should have come on, or import the routine that runs it.",
                [],
                [],
            )
        healthy = " ".join(f"{tag} is already {need} in the latest recording." for tag, need in starts)
        return Finding(healthy, [], [])

    latch = next((step for step in steps if re.search(r"unlatch", step.reason, re.I)), None)
    lead = latch.reason if latch else steps[0].reason
    cited: list[CitedRung] = []
    seen_rungs: set[str] = set()
    for step in steps:
        for rung in step.rungs:
            key = f"{rung.program}/{rung.routine}/{rung.number}"
            if key in seen_rungs:
                continue
            seen_rungs.add(key)
            cited.append(rung)
    return Finding(f"{lead}\n\n{_CLOSING}", steps, cited)
