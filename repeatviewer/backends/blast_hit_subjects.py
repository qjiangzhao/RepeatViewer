"""Subject names from BLAST output, whatever ``-outfmt`` wrote it.

Used by Sequence > Extract Subject Sequences from BLAST Hit Table. Reads:

* tabular ``-outfmt 6`` (any column order: the subject column is found from a
  header row such as RepeatViewer's ``qseqid sseqid …``; otherwise column 2),
* commented tabular ``-outfmt 7`` (column taken from the ``# Fields:`` line),
* CSV ``-outfmt 10``,
* pairwise / query-anchored text ``-outfmt 0``–``4``,
* BLAST XML ``-outfmt 5`` and XML2 ``-outfmt 14`` / ``16``,
* BLAST JSON ``-outfmt 13`` / ``15``,
* SAM ``-outfmt 17`` (BLAST writes the subject as the read name, column 1;
  ``Subject_N`` / ``BL_ORD_ID:N`` are resolved against the subject FASTA).
* the ``-outfmt 13`` / ``14`` index file, by reading the per-query files it lists.

Names are the first word of the subject's FASTA header, the same token BLAST
and Biopython use as the sequence id, so they match the subject FASTA.
Qt-free.
"""

from __future__ import annotations

import gzip
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

FMT_TABULAR = "tabular (-outfmt 6)"
FMT_TABULAR_COMMENTED = "tabular with comments (-outfmt 7)"
FMT_CSV = "CSV (-outfmt 10)"
FMT_PAIRWISE = "text report (-outfmt 0-4)"
FMT_XML = "XML (-outfmt 5)"
FMT_XML2 = "XML2 (-outfmt 14/16)"
FMT_JSON = "JSON (-outfmt 13/15)"
FMT_SAM = "SAM (-outfmt 17)"

#: File endings offered for BLAST output in pickers and right-click sniffing.
BLAST_OUTPUT_SUFFIXES = (
    ".txt", ".tsv", ".tab", ".csv", ".out", ".blast", ".blastn", ".blastp",
    ".blastx", ".tblastn", ".tblastx", ".m8", ".outfmt6", ".outfmt7", ".xml",
    ".json", ".sam", ".bls", ".bln",
)

# -outfmt 7 "# Fields:" names for subject identifiers, best first.
_COMMENT_SUBJECT_FIELDS = (
    "subject id", "subject acc.ver", "subject acc.", "subject acc",
    "subject seq-id", "subject gi", "subject ids", "subject title",
)
# -outfmt 6 header-row tokens (RepeatViewer / user-written headers), best first.
_HEADER_SUBJECT_FIELDS = (
    "sseqid", "saccver", "sacc", "subject", "subject_id", "subjectid",
    "subject id", "sallseqid", "sgi", "stitle", "target", "sseqid_full",
)
_HEADER_QUERY_HINTS = {"qseqid", "query", "qaccver", "qacc", "query id", "query_id"}

# Hit ids BLAST makes up when the database / -subject has no parsed ids; the
# real name is then the first word of the definition line.
_SYNTHETIC_ID = re.compile(r"^(gnl\|BL_ORD_ID\|\d+|Subject_\d+|Query_\d+|lcl\|Subject_\d+)$")


class BlastOutputError(ValueError):
    """The file is not BLAST output we can read."""


@dataclass
class BlastSubjects:
    ids: list[str] = field(default_factory=list)
    format: str = ""
    hits: int = 0  # hit rows / alignments seen (before collapsing repeats)
    #: SAM written without parsed ids names subjects only by their position in
    #: the database (0-based); see ``resolve_ordinal_ids``.
    ordinals: dict[str, int] = field(default_factory=dict)


def _open_text(path: Path):
    if path.suffix.lower() == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open("r", encoding="utf-8", errors="replace")


def _head(path: Path, size: int = 65536) -> str:
    with _open_text(path) as handle:
        return handle.read(size)


def _first_word(text: str) -> str:
    text = (text or "").strip().strip("'\"").strip()
    if text.startswith(">"):
        text = text[1:].strip()
    return text.split()[0] if text else ""


def _subject_name(hit_id: str, hit_def: str) -> str:
    hit_id = (hit_id or "").strip()
    if not hit_id or _SYNTHETIC_ID.match(hit_id):
        return _first_word(hit_def) or hit_id
    return _first_word(hit_id)


class _Collector:
    def __init__(self, fmt: str) -> None:
        self.result = BlastSubjects(format=fmt)
        self._seen: dict[str, None] = {}

    def add(self, name: str) -> None:
        name = _first_word(name)
        if not name or name == "*":
            return
        self.result.hits += 1
        if name not in self._seen:
            self._seen[name] = None

    def done(self) -> BlastSubjects:
        self.result.ids = list(self._seen)
        return self.result


# --------------------------------------------------------------------------
# Format detection
# --------------------------------------------------------------------------


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def _looks_like_std_row(fields: list[str], *, strict: bool = False) -> bool:
    """A hit row: query, subject, then mostly numbers (default or custom -outfmt 6).

    ``strict`` (space-separated text) accepts only the default 12 columns, so
    tables such as RepeatMasker .out are not taken for BLAST.
    """
    if len(fields) >= 12 and all(_is_number(f.strip()) for f in fields[2:12]):
        return True
    if strict:
        return False
    rest = [f.strip() for f in fields[2:]]
    if len(fields) < 4 or not fields[0].strip() or not fields[1].strip():
        return False
    return sum(_is_number(f) for f in rest) >= max(2, (len(rest) + 1) // 2)


def _split(line: str, delimiter: str | None) -> list[str]:
    if delimiter is None:
        return line.split()
    return [f.strip() for f in line.split(delimiter)]


def _header_subject_column(fields: list[str]) -> int | None:
    lowered = [f.strip().strip("#").strip().lower() for f in fields]
    if not any(f in _HEADER_QUERY_HINTS or f in _HEADER_SUBJECT_FIELDS for f in lowered):
        return None
    for name in _HEADER_SUBJECT_FIELDS:
        if name in lowered:
            return lowered.index(name)
    return None


def detect_format(head: str) -> str | None:
    """Best guess at the -outfmt of a file from its first bytes, or None."""
    text = head.lstrip("﻿ \t\r\n")
    if not text:
        return None
    if text.startswith("<"):
        if "<BlastXML2" in text or "<BlastOutput2" in text or "ncbi.nlm.nih.gov/BlastOutput2" in text:
            return FMT_XML2
        if "<BlastOutput" in text:
            return FMT_XML
        return None
    if text.startswith("{") or text.startswith("["):
        return FMT_JSON if ("BlastOutput2" in text or '"hits"' in text or '"BlastJSON"' in text) else None
    lines = text.splitlines()
    if lines[0].startswith("@") and re.match(r"^@(HD|SQ|PG|RG|CO)\t", lines[0]):
        return FMT_SAM
    if re.search(r"^(T?BLAST[NPX]?|BLAST[NPX]|PSIBLAST|RPS-?BLAST|DELTA-BLAST)\b.*\d", text, re.M) or (
        re.search(r"^Query=", text, re.M)
        and re.search(r"^(Sequences producing significant alignments|> ?\S|\*{5} No hits found)", text, re.M)
    ):
        if not text.startswith("#"):
            return FMT_PAIRWISE
    if re.search(r"^# (T?BLAST[NPX]?|BLAST[NPX]|PSIBLAST|RPSBLAST|DELTABLAST)\b", text, re.M) or re.search(
        r"^# Fields:", text, re.M
    ):
        return FMT_TABULAR_COMMENTED
    for line in lines[:50]:
        line = line.rstrip("\r")
        if not line.strip() or line.startswith("#"):
            continue
        if "\t" in line:
            fields = line.split("\t")
            if _looks_like_std_row(fields) or _header_subject_column(fields) is not None:
                return FMT_TABULAR
        elif "," in line:
            fields = _split(line, ",")
            if _looks_like_std_row(fields) or _header_subject_column(fields) is not None:
                return FMT_CSV
        else:
            fields = line.split()
            if _looks_like_std_row(fields, strict=True) or _header_subject_column(fields) is not None:
                return FMT_TABULAR
    return None


def looks_like_blast_output(path: Path) -> bool:
    """Cheap check (first 64 KB) used to offer the extract action on a file."""
    path = Path(path)
    name = path.name.lower()
    if name.endswith(".gz"):
        name = name[:-3]
    if not name.endswith(BLAST_OUTPUT_SUFFIXES) or not path.is_file():
        return False
    try:
        return detect_format(_head(path)) is not None
    except (OSError, UnicodeError):
        return False


# --------------------------------------------------------------------------
# Readers
# --------------------------------------------------------------------------


def _read_tabular(lines: Iterable[str], fmt: str) -> BlastSubjects:
    out = _Collector(fmt)
    column: int | None = None
    delimiter: str | None = "," if fmt == FMT_CSV else None
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if line.startswith("#"):
            match = re.match(r"^#\s*Fields:\s*(.*)$", line)
            if match:
                names = [f.strip().lower() for f in match.group(1).split(",")]
                column = None
                for want in _COMMENT_SUBJECT_FIELDS:
                    if want in names:
                        column = names.index(want)
                        break
                if column is None:
                    raise BlastOutputError(
                        "The table has no subject column (its # Fields line lists: "
                        f"{match.group(1).strip()})."
                    )
            continue
        if delimiter is None and fmt != FMT_CSV:
            delimiter = "\t" if "\t" in line else None
        fields = _split(line, delimiter)
        if column is None:
            header_col = _header_subject_column(fields)
            if header_col is not None:
                column = header_col
                continue
            column = 1
        if len(fields) > column:
            out.add(fields[column])
    return out.done()


def _read_pairwise(lines: Iterable[str]) -> BlastSubjects:
    out = _Collector(FMT_PAIRWISE)
    summary: list[str] = []
    in_summary = False
    summary_started = False
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line.startswith(">"):
            out.add(line[1:])
            in_summary = False
            continue
        if line.startswith("Sequences producing significant alignments"):
            in_summary, summary_started = True, False
            continue
        if in_summary:
            if not line.strip():
                if summary_started:
                    in_summary = False
                continue
            summary_started = True
            summary.append(_first_word(line))
    result = out.done()
    if not result.ids and summary:  # -outfmt 1-4 have no ">" lines
        again = _Collector(FMT_PAIRWISE)
        for name in summary:
            again.add(name)
        result = again.done()
    return result


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _read_xml(path: Path, fmt: str) -> BlastSubjects:
    out = _Collector(fmt)
    try:
        with _open_text(path) as handle:
            for _event, elem in ET.iterparse(handle, events=("end",)):
                tag = _local(elem.tag)
                if fmt == FMT_XML and tag == "Hit":
                    hit_id = hit_def = ""
                    for child in elem:
                        ctag = _local(child.tag)
                        if ctag == "Hit_id":
                            hit_id = child.text or ""
                        elif ctag == "Hit_def":
                            hit_def = child.text or ""
                    out.add(_subject_name(hit_id, hit_def))
                    elem.clear()
                elif fmt == FMT_XML2 and tag == "Hit":
                    descr = None
                    for node in elem.iter():
                        if _local(node.tag) == "HitDescr":
                            descr = node
                            break
                    if descr is not None:
                        hit_id = hit_def = ""
                        for child in descr:
                            ctag = _local(child.tag)
                            if ctag == "id":
                                hit_id = child.text or ""
                            elif ctag == "title":
                                hit_def = child.text or ""
                        out.add(_subject_name(hit_id, hit_def))
                    elem.clear()
    except ET.ParseError as exc:
        raise BlastOutputError(f"Could not read the BLAST XML: {exc}") from exc
    return out.done()


def _json_hits(node) -> Iterator[dict]:
    if isinstance(node, dict):
        hits = node.get("hits")
        if isinstance(hits, list):
            for hit in hits:
                if isinstance(hit, dict):
                    yield hit
        for key, value in node.items():
            if key != "hits":
                yield from _json_hits(value)
    elif isinstance(node, list):
        for value in node:
            yield from _json_hits(value)


def _read_json(path: Path) -> BlastSubjects:
    out = _Collector(FMT_JSON)
    try:
        with _open_text(path) as handle:
            data = json.load(handle)
    except json.JSONDecodeError as exc:
        raise BlastOutputError(f"Could not read the BLAST JSON: {exc}") from exc
    for hit in _json_hits(data):
        descriptions = hit.get("description") or []
        first = descriptions[0] if descriptions and isinstance(descriptions[0], dict) else {}
        out.add(_subject_name(str(first.get("id", "")), str(first.get("title", ""))))
    return out.done()


_SAM_ORDINAL = re.compile(r"^(?:Subject_(\d+)|BL_ORD_ID:(\d+))$")


def _read_sam(lines: Iterable[str]) -> BlastSubjects:
    out = _Collector(FMT_SAM)
    for raw in lines:
        if raw.startswith("@") or not raw.strip():
            continue
        fields = raw.rstrip("\r\n").split("\t")
        if len(fields) >= 3:
            out.add(fields[0])
    result = out.done()
    for name in result.ids:
        match = _SAM_ORDINAL.match(name)
        if match:
            result.ordinals[name] = (
                int(match.group(1)) - 1 if match.group(1) else int(match.group(2))
            )
    return result


def resolve_ordinal_ids(result: BlastSubjects, subject_fasta: Path) -> BlastSubjects:
    """Swap ``Subject_N`` / ``BL_ORD_ID:N`` for the Nth name in the subject FASTA."""
    if not result.ordinals:
        return result
    wanted = {i: name for name, i in result.ordinals.items()}
    found: dict[int, str] = {}
    index = -1
    with _open_text(Path(subject_fasta)) as handle:
        for line in handle:
            if line.startswith(">"):
                index += 1
                if index in wanted:
                    found[index] = _first_word(line)
                    if len(found) == len(wanted):
                        break
    mapping = {name: found.get(i, name) for name, i in result.ordinals.items()}
    ids = list(dict.fromkeys(mapping.get(n, n) for n in result.ids))
    return BlastSubjects(ids=ids, format=result.format, hits=result.hits)


def _index_parts(path: Path, fmt: str, head: str) -> list[Path] | None:
    """Per-query files listed by an -outfmt 13 / 14 index file, else None."""
    if fmt == FMT_JSON and '"BlastJSON"' in head:
        try:
            with _open_text(path) as handle:
                data = json.load(handle)
        except json.JSONDecodeError:
            return None
        names = [e.get("File") for e in data.get("BlastJSON", []) if isinstance(e, dict)]
    elif fmt == FMT_XML2 and "xi:include" in head and "<BlastOutput2" not in head:
        names = re.findall(r'<xi:include\s+href="([^"]+)"', head)
    else:
        return None
    parts = []
    for name in names:
        if not name:
            continue
        part = Path(name)
        if not part.is_absolute():
            local = path.parent / part.name
            part = local if local.is_file() else path.parent / part
        parts.append(part)
    return parts


def read_blast_subject_ids(path: Path) -> BlastSubjects:
    """Subject names (first header word, in hit order, each once) from BLAST output."""
    path = Path(path).expanduser()
    try:
        head = _head(path)
        fmt = detect_format(head)
    except OSError as exc:
        raise BlastOutputError(f"Could not read {path.name}: {exc}") from exc
    if fmt is None and not head.strip():
        raise BlastOutputError(f"{path.name} is empty (BLAST found no hits).")
    if fmt is None:
        raise BlastOutputError(
            f"{path.name} does not look like BLAST output. Supported: tabular "
            "(-outfmt 6, 7, 10), text reports (0-4), XML (5, 14, 16), JSON (13, 15) "
            "and SAM (17)."
        )
    parts = _index_parts(path, fmt, head) if fmt in (FMT_JSON, FMT_XML2) else None
    if parts is not None:
        missing = [p.name for p in parts if not p.is_file()]
        if missing:
            raise BlastOutputError(
                f"{path.name} lists per-query files that are missing: "
                + ", ".join(missing[:3])
            )
        merged = _Collector(fmt)
        for part in parts:
            for name in read_blast_subject_ids(part).ids:
                merged.add(name)
        return merged.done()
    try:
        if fmt in (FMT_XML, FMT_XML2):
            return _read_xml(path, fmt)
        if fmt == FMT_JSON:
            return _read_json(path)
        with _open_text(path) as handle:
            if fmt == FMT_PAIRWISE:
                return _read_pairwise(handle)
            if fmt == FMT_SAM:
                return _read_sam(handle)
            return _read_tabular(handle, fmt)
    except OSError as exc:
        raise BlastOutputError(f"Could not read {path.name}: {exc}") from exc


# --------------------------------------------------------------------------
# Hit regions (subject coordinates)
# --------------------------------------------------------------------------


@dataclass
class BlastHit:
    """One HSP on a subject. ``start``/``end`` are 1-based inclusive with
    ``start <= end``; both are 0 when the format carries no subject
    coordinates (SAM, text reports -outfmt 1-4)."""

    query: str
    subject: str
    start: int = 0
    end: int = 0
    strand: str = "+"
    evalue: str = ""
    bitscore: str = ""
    pident: str = ""


_COMMENT_COLUMNS = {
    "query": ("query id", "query acc.ver", "query acc.", "query acc", "query seq-id"),
    "sstart": ("s. start",),
    "send": ("s. end",),
    "evalue": ("evalue",),
    "bitscore": ("bit score",),
    "pident": ("% identity",),
}
_HEADER_COLUMNS = {
    "query": ("qseqid", "qaccver", "qacc", "query", "query_id"),
    "sstart": ("sstart", "s_start", "subject_start"),
    "send": ("send", "s_end", "subject_end"),
    "evalue": ("evalue",),
    "bitscore": ("bitscore", "bit_score"),
    "pident": ("pident", "identity"),
}
_STD_COLUMNS = {"query": 0, "pident": 2, "sstart": 8, "send": 9, "evalue": 10, "bitscore": 11}


def _columns(names: list[str], table: dict[str, tuple[str, ...]]) -> dict[str, int]:
    found: dict[str, int] = {}
    for key, options in table.items():
        for option in options:
            if option in names:
                found[key] = names.index(option)
                break
    return found


def _hit(query: str, subject: str, a: object, b: object, *, minus: bool = False,
         evalue: object = "", bitscore: object = "", pident: object = "") -> BlastHit:
    try:
        x, y = int(str(a)), int(str(b))
    except (TypeError, ValueError):
        x = y = 0
    strand = "-" if (minus or (x and y and x > y)) else "+"
    lo, hi = (min(x, y), max(x, y)) if x and y else (0, 0)
    def text(v: object) -> str:
        return "" if v is None else str(v)

    return BlastHit(_first_word(query), _first_word(subject), lo, hi, strand,
                    text(evalue), text(bitscore), text(pident))


def _hits_tabular(lines: Iterable[str], fmt: str) -> Iterator[BlastHit]:
    subject_col: int | None = None
    cols: dict[str, int] = {}
    delimiter: str | None = "," if fmt == FMT_CSV else None
    decided = False
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if line.startswith("#"):
            match = re.match(r"^#\s*Fields:\s*(.*)$", line)
            if match:
                names = [f.strip().lower() for f in match.group(1).split(",")]
                subject_col = next(
                    (names.index(w) for w in _COMMENT_SUBJECT_FIELDS if w in names), None
                )
                if subject_col is None:
                    raise BlastOutputError("The table has no subject column.")
                cols = _columns(names, _COMMENT_COLUMNS)
                decided = True
            continue
        if delimiter is None and fmt != FMT_CSV:
            delimiter = "\t" if "\t" in line else None
        fields = _split(line, delimiter)
        if not decided:
            decided = True
            header_col = _header_subject_column(fields)
            if header_col is not None:
                subject_col = header_col
                names = [f.strip().strip("#").strip().lower() for f in fields]
                cols = _columns(names, _HEADER_COLUMNS)
                continue
            subject_col = 1
            cols = dict(_STD_COLUMNS) if _looks_like_std_row(fields, strict=True) else {"query": 0}

        def get(key: str) -> str:
            i = cols.get(key)
            return fields[i] if i is not None and i < len(fields) else ""

        if subject_col is not None and len(fields) > subject_col:
            yield _hit(get("query"), fields[subject_col], get("sstart"), get("send"),
                       evalue=get("evalue"), bitscore=get("bitscore"), pident=get("pident"))


def _hits_pairwise(lines: Iterable[str]) -> Iterator[BlastHit]:
    query = subject = ""
    hsp: dict | None = None

    def flush():
        if hsp is not None and subject:
            return _hit(query, subject, hsp.get("a", 0), hsp.get("b", 0),
                        minus=hsp.get("minus", False), evalue=hsp.get("evalue", ""),
                        bitscore=hsp.get("bits", ""))
        return None

    summary: list[str] = []
    in_summary = started = False
    any_subject = False
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line.startswith("Query="):
            done = flush()
            if done:
                yield done
            hsp, subject = None, ""
            query = line[6:].strip()
            continue
        if line.startswith(">"):
            done = flush()
            if done:
                yield done
            hsp, subject, any_subject = None, _first_word(line[1:]), True
            continue
        if line.startswith("Sequences producing significant alignments"):
            in_summary, started = True, False
            continue
        if in_summary:
            if not line.strip():
                if started:
                    in_summary = False
                continue
            started = True
            summary.append((query, _first_word(line)))
            continue
        stripped = line.strip()
        if stripped.startswith("Score =") and subject:
            done = flush()
            if done:
                yield done
            hsp = {}
            m = re.search(r"([\d.]+)\s*bits", stripped)
            if m:
                hsp["bits"] = m.group(1)
            m = re.search(r"Expect(?:\(\d+\))?\s*=\s*(\S+)", stripped)
            if m:
                hsp["evalue"] = m.group(1).rstrip(",")
        elif hsp is not None and stripped.startswith("Strand=") and stripped.endswith("Minus"):
            hsp["minus"] = True
        elif hsp is not None and stripped.startswith("Sbjct"):
            parts = stripped.split()
            if len(parts) >= 4:
                try:
                    a, b = int(parts[1]), int(parts[-1])
                except ValueError:
                    continue
                hsp.setdefault("a", a)
                hsp["b"] = b
    done = flush()
    if done:
        yield done
    if not any_subject:  # -outfmt 1-4: names only
        for q, s in summary:
            yield BlastHit(_first_word(q), s)


def _hits_xml(path: Path, fmt: str) -> Iterator[BlastHit]:
    query = ""
    try:
        with _open_text(path) as handle:
            for _event, elem in ET.iterparse(handle, events=("end",)):
                tag = _local(elem.tag)
                if tag in ("Iteration_query-def", "query-title"):
                    query = elem.text or ""
                elif fmt == FMT_XML and tag == "Hit":
                    vals = {_local(c.tag): c for c in elem}
                    name = _subject_name(getattr(vals.get("Hit_id"), "text", "") or "",
                                         getattr(vals.get("Hit_def"), "text", "") or "")
                    hsps = vals.get("Hit_hsps")
                    for hsp in (hsps if hsps is not None else []):
                        h = {_local(c.tag): (c.text or "") for c in hsp}
                        try:
                            minus = int(h.get("Hsp_hit-frame", "1") or 1) < 0
                        except ValueError:
                            minus = False
                        ident, length = h.get("Hsp_identity", ""), h.get("Hsp_align-len", "")
                        pident = (f"{100 * int(ident) / int(length):.3f}"
                                  if ident.isdigit() and length.isdigit() and int(length) else "")
                        yield _hit(query, name, h.get("Hsp_hit-from"), h.get("Hsp_hit-to"),
                                   minus=minus, evalue=h.get("Hsp_evalue", ""),
                                   bitscore=h.get("Hsp_bit-score", ""), pident=pident)
                    elem.clear()
                elif fmt == FMT_XML2 and tag == "Hit":
                    hit_id = hit_def = ""
                    for node in elem.iter():
                        if _local(node.tag) == "HitDescr":
                            for child in node:
                                if _local(child.tag) == "id":
                                    hit_id = child.text or ""
                                elif _local(child.tag) == "title":
                                    hit_def = child.text or ""
                            break
                    name = _subject_name(hit_id, hit_def)
                    for node in elem.iter():
                        if _local(node.tag) != "Hsp":
                            continue
                        h = {_local(c.tag): (c.text or "") for c in node}
                        yield _hit(query, name, h.get("hit-from"), h.get("hit-to"),
                                   minus=h.get("hit-strand", "") == "minus",
                                   evalue=h.get("evalue", ""), bitscore=h.get("bit-score", ""))
                    elem.clear()
    except ET.ParseError as exc:
        raise BlastOutputError(f"Could not read the BLAST XML: {exc}") from exc


def _json_searches(node) -> Iterator[dict]:
    if isinstance(node, dict):
        if isinstance(node.get("hits"), list):
            yield node
        for key, value in node.items():
            if key != "hits":
                yield from _json_searches(value)
    elif isinstance(node, list):
        for value in node:
            yield from _json_searches(value)


def _hits_json(path: Path) -> Iterator[BlastHit]:
    try:
        with _open_text(path) as handle:
            data = json.load(handle)
    except json.JSONDecodeError as exc:
        raise BlastOutputError(f"Could not read the BLAST JSON: {exc}") from exc
    for search in _json_searches(data):
        query = str(search.get("query_title") or search.get("query_id") or "")
        for hit in search["hits"]:
            if not isinstance(hit, dict):
                continue
            desc = (hit.get("description") or [{}])[0] or {}
            name = _subject_name(str(desc.get("id", "")), str(desc.get("title", "")))
            for hsp in hit.get("hsps") or []:
                ident, length = hsp.get("identity"), hsp.get("align_len")
                pident = f"{100 * ident / length:.3f}" if ident and length else ""
                yield _hit(query, name, hsp.get("hit_from"), hsp.get("hit_to"),
                           minus=hsp.get("hit_strand") == "Minus",
                           evalue=hsp.get("evalue", ""), bitscore=hsp.get("bit_score", ""),
                           pident=pident)


def _hits_sam(lines: Iterable[str]) -> Iterator[BlastHit]:
    for raw in lines:
        if raw.startswith("@") or not raw.strip():
            continue
        fields = raw.rstrip("\r\n").split("\t")
        if len(fields) >= 3:
            yield BlastHit(fields[2], fields[0])


def iter_blast_hits(path: Path) -> Iterator[BlastHit]:
    """Every HSP in BLAST output of any -outfmt, in file order."""
    path = Path(path).expanduser()
    try:
        head = _head(path)
    except OSError as exc:
        raise BlastOutputError(f"Could not read {path.name}: {exc}") from exc
    fmt = detect_format(head)
    if fmt is None:
        if not head.strip():
            raise BlastOutputError(f"{path.name} is empty (BLAST found no hits).")
        raise BlastOutputError(f"{path.name} does not look like BLAST output.")
    parts = _index_parts(path, fmt, head) if fmt in (FMT_JSON, FMT_XML2) else None
    if parts is not None:
        for part in parts:
            if not part.is_file():
                raise BlastOutputError(f"{path.name} lists a missing file: {part.name}")
            yield from iter_blast_hits(part)
        return
    if fmt in (FMT_XML, FMT_XML2):
        yield from _hits_xml(path, fmt)
        return
    if fmt == FMT_JSON:
        yield from _hits_json(path)
        return
    with _open_text(path) as handle:
        if fmt == FMT_PAIRWISE:
            yield from _hits_pairwise(handle)
        elif fmt == FMT_SAM:
            yield from _hits_sam(handle)
        else:
            yield from _hits_tabular(handle, fmt)
