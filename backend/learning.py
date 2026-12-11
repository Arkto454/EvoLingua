"""Extract and recall document meanings without a model call."""

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit


CELL = re.compile(r"\bcells?\b", re.I)
TERM = re.compile(r"[a-z]+", re.I)
CODE = re.compile(r"\x60+[^\x60]+\x60+")
VERSION = re.compile(r"(?:v?\d+(?:\.\d+)*|stable|latest|main|dev)")
ABBREVIATION = re.compile(r"(?<![\w-])([A-Z]{2,8})(?:s)?(?![\w-])")
DEFINITION_WORD = r"[A-Za-z]{2,26}"
DEFINITION_PHRASE = DEFINITION_WORD + rf"(?:(?:[ \t]+|[ \t]*-[ \t]*){DEFINITION_WORD}){{1,7}}"
DEFINITION_TAIL = re.compile(r"(?<![\w-])" + DEFINITION_PHRASE + r"$")
ABBREVIATION_SUFFIX = re.compile(r"[ \t]+\(([A-Z]{2,8})\)(?![\w-])")
ABBREVIATION_PREFIX = re.compile(rf"(?<![\w-])([A-Z]{{2,8}})[ \t]+\(({DEFINITION_PHRASE})\)")
MAX_RECALL_SOURCES = 64
MAX_SENSE_HINTS = 4
MARKERS = {
    "spreadsheet": frozenset(("spreadsheet", "spreadsheets", "row", "rows", "column",
                              "columns", "formula", "formulas", "worksheet", "worksheets")),
    "notebook": frozenset(("notebook", "notebooks", "jupyter", "kernel", "kernels",
                           "execute", "execution", "markdown", "code")),
}
DEFINING_MARKERS = frozenset(("spreadsheet", "spreadsheets", "worksheet", "worksheets",
                              "notebook", "notebooks", "jupyter", "kernel", "kernels"))
OTHER_CONTEXT = frozenset(("biology", "mitosis", "nucleus", "organelles", "tissue", "bacteria"))
DEFINING_PHRASES = {
    "spreadsheet": re.compile(r"\b(?:spreadsheet|formula) cells?\b"),
    "notebook": re.compile(r"\b(?:(?:code|markdown) cells?|kernel history)\b"),
}
SENSE_HINTS = {
    "spreadsheet": "an individual box in a spreadsheet",
    "notebook": "an individual code or text block in a computational notebook",
}
SENSE_LABELS = {"spreadsheet": "表格单元格", "notebook": "Notebook 单元"}


@dataclass(frozen=True)
class DocumentSource:
    scope: str
    url: str
    cell_enabled: bool = True


@dataclass(frozen=True)
class Observation:
    sense: str
    block_hash: str
    markers: tuple[str, ...]
    source: str = "cell"


@dataclass(frozen=True)
class LearningSnapshot:
    scope: str
    sources: tuple[str, ...]
    visible: str
    senses: tuple[tuple[str, str], ...]
    revision: int | None

    @property
    def hints(self) -> list[dict]:
        return [{"source": source, "sense": SENSE_HINTS[sense] if source == "cell" else f"abbreviation for {sense}"}
                for source, sense in self.senses]


def resolve_document(url: str) -> DocumentSource | None:
    """Keep origin, a known series path and its version. Drop query and fragment."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not host or parsed.username is not None:
        return None

    segments = parsed.path.strip("/").split("/")
    if any(segment in (".", "..") for segment in segments):
        return None
    cell_enabled = True
    if (host.endswith(".readthedocs.io") and len(segments) >= 2 and VERSION.fullmatch(segments[1])
            and (host == "jupyterlab.readthedocs.io" or re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", segments[0]))):
        stop = 2
        cell_enabled = host == "jupyterlab.readthedocs.io"
    elif host == "developers.google.com" and segments[:2] == ["workspace", "sheets"]:
        stop = 2
    elif host == "docs.python.org" and re.fullmatch(r"3(?:\.\d+)?", segments[0]):
        stop = 1
        cell_enabled = False
    else:
        stop = next((i + 1 for i, segment in enumerate(segments[:-1])
                     if segment in ("spreadsheet", "spreadsheets", "notebook", "notebooks", "jupyterlab")
                     and VERSION.fullmatch(segments[i + 1])), 0)
        if stop == 0:
            return None
    if stop < len(segments) and VERSION.fullmatch(segments[stop]):
        stop += 1

    authority = f"[{host}]" if ":" in host else host
    default_port = 443 if parsed.scheme == "https" else 80
    if port is not None and port != default_port:
        authority += f":{port}"
    scope = urlunsplit((parsed.scheme, authority, "/" + "/".join(segments[:stop]) + "/", "", ""))
    page = urlunsplit((parsed.scheme, authority, parsed.path or "/", "", ""))
    return DocumentSource(scope, page, cell_enabled)


def _tokens(text: str) -> list[str]:
    return TERM.findall(CODE.sub(" ", text).casefold())


def _signals(words: list[str]) -> dict[str, frozenset[str]]:
    vocabulary = frozenset(words)
    return {sense: vocabulary & markers for sense, markers in MARKERS.items()}


def observe(text: str) -> Observation | None:
    words = _tokens(text)
    qualifications: dict[str, frozenset[str]] = {}
    for index, word in enumerate(words):
        if word not in ("cell", "cells"):
            continue
        nearby = words[max(0, index - 14):index + 15]
        if OTHER_CONTEXT.intersection(nearby):
            return None
        signals = _signals(nearby)
        if all(signals.values()):
            return None
        nearby_text = " ".join(nearby)
        for sense, markers in signals.items():
            phrase = DEFINING_PHRASES[sense].search(nearby_text)
            if phrase:
                markers |= {phrase.group()}
            if len(markers) >= 2 or phrase:
                qualifications[sense] = qualifications.get(sense, frozenset()) | markers
    if len(qualifications) != 1:
        return None
    sense, markers = next(iter(qualifications.items()))
    block_hash = hashlib.sha256(" ".join(words).encode()).hexdigest()
    return Observation(sense, block_hash, tuple(sorted(markers)))


def needs_hint(text: str, context: str, terms: list[dict]) -> bool:
    if not CELL.search(CODE.sub(" ", text)) or any(CELL.search(item["source"]) for item in terms):
        return False
    words = _tokens(text + "\n" + context)
    current = " ".join(words)
    if OTHER_CONTEXT.intersection(words) or any(pattern.search(current) for pattern in DEFINING_PHRASES.values()):
        return False
    return not any(len(markers) >= 2 or markers & DEFINING_MARKERS for markers in _signals(words).values())


def _definitions(text: str) -> list[tuple[str, str]]:
    """Recognize an acronym only when the visible full form supplies its initials."""
    clean = CODE.sub(" ", text)
    definitions = []
    for candidate in ABBREVIATION_SUFFIX.finditer(clean):
        source = candidate[1]
        phrase = DEFINITION_TAIL.search(clean[max(0, candidate.start() - 225):candidate.start()])
        if not phrase:
            continue
        words = list(re.finditer(DEFINITION_WORD, phrase[0]))
        suffix = words[-len(source):]
        if "".join(word[0][0].upper() for word in suffix) == source:
            definitions.append((source, phrase[0][suffix[0].start():]))
    for candidate in ABBREVIATION_PREFIX.finditer(clean):
        source, expansion = candidate.groups()
        if "".join(word[0].upper() for word in re.findall(DEFINITION_WORD, expansion)) == source:
            definitions.append((source, expansion))
    return list(dict.fromkeys((source, re.sub(r"\s*-\s*", "-", " ".join(expansion.casefold().split())))
                              for source, expansion in definitions))


def observe_document(text: str, *, cell_enabled: bool) -> tuple[Observation, ...]:
    definitions = _definitions(text)
    evidence = []
    if definitions:
        block_hash = hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()
        evidence.extend(Observation(expansion, block_hash, (expansion,), source)
                        for source, expansion in definitions[:8])
    if cell_enabled and (cell_observation := observe(text)) is not None:
        evidence.append(cell_observation)
    return tuple(evidence)


def recall_sources(text: str, context: str, terms: list[dict], *, cell_enabled: bool) -> tuple[str, ...]:
    current_definitions = {source for field in (text, context) for source, _ in _definitions(field)}
    manual_words = set(_tokens(" ".join(item["source"] for item in terms)))
    sources = {}
    if cell_enabled and needs_hint(text, context, terms):
        sources["cell"] = None
    for match in ABBREVIATION.finditer(CODE.sub(" ", text)):
        source = match[1]
        if source not in current_definitions and source.casefold() not in manual_words:
            sources[source] = None
            if len(sources) == MAX_RECALL_SOURCES:
                break
    return tuple(sources)


def visible_words(text: str, context: str) -> str:
    return " ".join(_tokens(text + "\n" + context))


def expansion_is_visible(expansion: str, visible: str) -> bool:
    return f" {' '.join(_tokens(expansion))} " in f" {visible} "
