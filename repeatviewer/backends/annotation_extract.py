"""Extract genome sequences for the features of a GFF3, GTF or BED file, or
for the hits in BLAST output (any ``-outfmt``; see blast_hit_subjects.py).

Qt-free. Works like ``bedtools getfasta`` / ``gffread -w``, without either
binary: the genome is read through the app's samtools-compatible FASTA index
(:mod:`repeatviewer.backends.large_fasta`, the same scheme as ``pyfaidx`` and
``samtools faidx``; plain, gzip and bgzip genomes), and minus-strand features
are reverse-complemented with Biopython (IUPAC codes and case are kept).

Coordinates: GFF/GTF are 1-based inclusive; BED is 0-based half-open and is
converted on read. Flanks are strand aware: on the minus strand, "upstream"
is to the right of the feature. A BLAST hit is the aligned part of the
subject (``sstart``..``send``; minus strand when ``sstart > send``), or with
``whole_sequences`` the whole subject sequence.
"""

from __future__ import annotations

import gzip
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import unquote

from Bio.Seq import Seq

from repeatviewer.backends import large_fasta
from repeatviewer.backends.large_fasta import FaiEntry, FastaIndex, LargeFastaError
from repeatviewer.backends.blast_hit_subjects import (
    BlastOutputError,
    iter_blast_hits,
    looks_like_blast_output,
)

FORMAT_GFF = "gff"
FORMAT_GTF = "gtf"
FORMAT_BED = "bed"
FORMAT_BLAST = "blast"

#: Feature type shown for BED rows (BED has no type column).
BED_TYPE = "BED interval"
BLAST_HIT_TYPE = "BLAST hit"

#: "Name sequences by" choices that are not attribute keys.
NAME_AUTO = "Auto"
NAME_LOCATION = "Location"

_ANNOTATION_SUFFIXES = (".gff", ".gff3", ".gtf", ".bed")

ProgressFn = Callable[[int, int], None]
CancelFn = Callable[[], bool]


class AnnotationExtractError(ValueError):
    """A problem the user can act on (shown as is)."""


class ExtractCancelled(Exception):
    """Raised when the caller cancelled."""


#: Gene-model feature groups offered in the Extract window, in display order.
#: Each group ticks every matching GFF/GTF type (case-insensitive).
GENE_TYPE_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("gene", "Gene", ("gene", "pseudogene", "ncrna_gene")),
    ("transcript", "Transcript", (
        "mrna", "transcript", "lnc_rna", "lncrna", "ncrna", "trna", "rrna", "mirna",
        "snrna", "snorna", "pseudogenic_transcript", "primary_transcript",
    )),
    ("exon", "Exon", ("exon",)),
    ("cds", "CDS", ("cds",)),
    ("five_prime_utr", "5′ UTR", ("five_prime_utr", "5utr", "5'utr", "five_prime_utr_region")),
    ("three_prime_utr", "3′ UTR", ("three_prime_utr", "3utr", "3'utr", "three_prime_utr_region")),
    ("utr", "UTR (either end)", ("utr",)),
)


#: Key prefix for a file's own feature type (files without gene features).
RAW_TYPE_PREFIX = "type:"


def gene_type_groups(summary: "AnnotationSummary") -> list[tuple[str, str, int, list[str]]]:
    """Feature-type choices for a file: (key, label, count, file types).

    Gene-model groups when the file has gene features; otherwise (e.g. a TE
    annotation or BED) each of the file's own types, keyed ``type:<name>``.
    """
    out = []
    for key, label, members in GENE_TYPE_GROUPS:
        types = [t for t in summary.type_counts if t.lower() in members]
        if types:
            out.append((key, label, sum(summary.type_counts[t] for t in types), types))
    if not out:
        for t in sorted(summary.type_counts, key=str.lower):
            out.append((RAW_TYPE_PREFIX + t, t, summary.type_counts[t], [t]))
    return out


def types_for_groups(summary: "AnnotationSummary", keys: set[str]) -> frozenset[str]:
    """File feature types for the ticked group keys."""
    chosen: set[str] = set()
    for key, _label, _n, types in gene_type_groups(summary):
        if key in keys:
            chosen.update(types)
    return frozenset(chosen)


def _strip_gz(name: str) -> str:
    return name[:-3] if name.endswith(".gz") else name


def is_extractable_annotation(path: Path) -> bool:
    """True for GFF/GFF3/GTF/BED files (optionally ``.gz``) and BLAST output."""
    name = _strip_gz(Path(path).name.lower())
    return name.endswith(_ANNOTATION_SUFFIXES) or looks_like_blast_output(Path(path))


def annotation_format(path: Path) -> str:
    name = _strip_gz(Path(path).name.lower())
    if name.endswith(".bed"):
        return FORMAT_BED
    if name.endswith(".gtf"):
        return FORMAT_GTF
    if not name.endswith(_ANNOTATION_SUFFIXES) and looks_like_blast_output(Path(path)):
        return FORMAT_BLAST
    return FORMAT_GFF


def _open_text(path: Path):
    if path.name.lower().endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open(encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------
# Reading the annotation
# --------------------------------------------------------------------------


@dataclass
class Feature:
    seqid: str
    feature_type: str
    start: int  # 1-based, inclusive
    end: int  # inclusive
    strand: str  # "+", "-" or "."
    attributes: dict[str, str]
    #: BED12 blocks as 1-based inclusive (start, end) pairs; empty otherwise.
    blocks: tuple[tuple[int, int], ...] = ()


def _parse_gff_attributes(raw: str, fmt: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    raw = raw.strip()
    if not raw or raw == ".":
        return attrs
    for part in raw.split(";"):
        part = part.strip()
        if not part:
            continue
        if fmt != FORMAT_GTF and "=" in part:
            key, value = part.split("=", 1)
            attrs[key.strip()] = unquote(value.strip())
            continue
        # GTF: key "value"  (also tolerated in a GFF file)
        key, _, rest = part.partition(" ")
        if not rest and "=" in part:
            key, _, rest = part.partition("=")
        key = key.strip()
        if not key:
            continue
        value = rest.strip().strip('"')
        if key in attrs and value:
            attrs[key] = f"{attrs[key]},{value}"  # repeated GTF tags, e.g. tag "basic"
        else:
            attrs[key] = value
    return attrs


def _bed_blocks(cols: list[str], start0: int) -> tuple[tuple[int, int], ...]:
    if len(cols) < 12:
        return ()
    try:
        count = int(cols[9])
        sizes = [int(x) for x in cols[10].strip(",").split(",") if x.strip()]
        starts = [int(x) for x in cols[11].strip(",").split(",") if x.strip()]
    except ValueError:
        return ()
    if count <= 0 or len(sizes) < count or len(starts) < count:
        return ()
    blocks = []
    for size, rel in zip(sizes[:count], starts[:count]):
        if size <= 0:
            continue
        s = start0 + rel + 1
        blocks.append((s, s + size - 1))
    return tuple(sorted(blocks))


def iter_features(path: Path, fmt: str | None = None) -> Iterator[Feature]:
    """Stream the features of a GFF3, GTF or BED file."""
    path = Path(path)
    fmt = fmt or annotation_format(path)
    if fmt == FORMAT_BLAST:
        try:
            for hit in iter_blast_hits(path):
                attrs = {"query": hit.query}
                for key in ("evalue", "bitscore", "pident"):
                    value = getattr(hit, key)
                    if value != "":
                        attrs[key] = value
                yield Feature(seqid=hit.subject, feature_type=BLAST_HIT_TYPE,
                              start=hit.start, end=hit.end, strand=hit.strand,
                              attributes=attrs)
        except BlastOutputError as exc:
            raise AnnotationExtractError(str(exc)) from exc
        return
    with _open_text(path) as handle:
        for line in handle:
            if fmt != FORMAT_BED and line.startswith("##FASTA"):
                break  # GFF3 with an embedded FASTA section
            line = line.rstrip("\r\n")
            if not line.strip() or line.startswith("#"):
                continue
            cols = line.split("\t")
            if fmt == FORMAT_BED:
                if line.startswith(("track", "browser")) or len(cols) < 3:
                    continue
                try:
                    start0, end0 = int(cols[1]), int(cols[2])
                except ValueError:
                    continue
                if end0 <= start0:
                    continue
                attrs: dict[str, str] = {}
                if len(cols) > 3 and cols[3].strip() not in ("", "."):
                    attrs["name"] = cols[3].strip()
                if len(cols) > 4 and cols[4].strip() not in ("", "."):
                    attrs["score"] = cols[4].strip()
                strand = cols[5].strip() if len(cols) > 5 else "."
                yield Feature(
                    seqid=cols[0].strip(),
                    feature_type=BED_TYPE,
                    start=start0 + 1,
                    end=end0,
                    strand=strand if strand in ("+", "-") else ".",
                    attributes=attrs,
                    blocks=_bed_blocks(cols, start0),
                )
                continue
            if len(cols) < 8:
                continue
            try:
                start, end = int(cols[3]), int(cols[4])
            except ValueError:
                continue
            if end < start:
                start, end = end, start
            strand = cols[6].strip()
            yield Feature(
                seqid=cols[0].strip(),
                feature_type=cols[2].strip(),
                start=start,
                end=end,
                strand=strand if strand in ("+", "-") else ".",
                attributes=_parse_gff_attributes(cols[8], fmt) if len(cols) > 8 else {},
            )


@dataclass
class AnnotationSummary:
    path: Path
    fmt: str
    feature_count: int = 0
    type_counts: dict[str, int] = field(default_factory=dict)
    attribute_keys: list[str] = field(default_factory=list)
    seqids: list[str] = field(default_factory=list)
    has_parts: bool = False  # Parent / transcript_id / BED12 blocks seen
    #: BLAST output: hits carry subject positions (not SAM / text -outfmt 1-4).
    has_coordinates: bool = True

    def sorted_types(self) -> list[tuple[str, int]]:
        return sorted(self.type_counts.items(), key=lambda kv: kv[0].lower())


def scan_annotation(path: Path, cancel: CancelFn | None = None) -> AnnotationSummary:
    """Count features per type and collect attribute keys and sequence names."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise AnnotationExtractError(f"{path.name} was not found.")
    fmt = annotation_format(path)
    summary = AnnotationSummary(path=path, fmt=fmt)
    keys: dict[str, None] = {}
    seqids: dict[str, None] = {}
    with_coords = 0
    try:
        for n, feat in enumerate(iter_features(path, fmt)):
            if feat.start > 0:
                with_coords += 1
            if cancel is not None and n % 50_000 == 0 and cancel():
                raise ExtractCancelled()
            summary.feature_count += 1
            summary.type_counts[feat.feature_type] = (
                summary.type_counts.get(feat.feature_type, 0) + 1
            )
            seqids.setdefault(feat.seqid, None)
            for key in feat.attributes:
                keys.setdefault(key, None)
            if feat.blocks or "Parent" in feat.attributes or "transcript_id" in feat.attributes:
                summary.has_parts = True
    except (OSError, EOFError, gzip.BadGzipFile) as exc:
        raise AnnotationExtractError(f"Could not read {path.name}: {exc}") from exc
    if not summary.feature_count:
        if fmt == FORMAT_BLAST:
            raise AnnotationExtractError(f"No BLAST hits found in {path.name}.")
        raise AnnotationExtractError(
            f"No features found in {path.name}. Is it a tab-separated "
            f"{'BED' if fmt == FORMAT_BED else 'GFF/GTF'} file?"
        )
    summary.attribute_keys = list(keys)
    summary.seqids = list(seqids)
    summary.has_coordinates = with_coords > 0
    if fmt == FORMAT_BLAST:
        summary.has_parts = False
    return summary


# --------------------------------------------------------------------------
# Options and selection
# --------------------------------------------------------------------------


@dataclass
class ExtractOptions:
    #: Feature types to keep; empty means all.
    feature_types: frozenset[str] = frozenset()
    #: Optional attribute filter: keep features whose attribute value contains
    #: any of ``filter_values`` (case-insensitive).
    filter_key: str = ""
    filter_values: tuple[str, ...] = ()
    #: Reverse-complement minus-strand features.
    strand_aware: bool = True
    upstream: int = 0
    downstream: int = 0
    #: Join pieces of one transcript (GFF Parent, GTF transcript_id, BED12
    #: blocks) into one spliced sequence, e.g. CDS -> coding sequence.
    join_parts: bool = False
    #: Attribute used for the FASTA name (``NAME_AUTO`` / ``NAME_LOCATION``).
    name_key: str = NAME_AUTO
    line_width: int = 60
    #: BLAST input: write each hit subject's whole sequence once (named
    #: name:0-length(+)) instead of the hit regions.
    whole_sequences: bool = False


def parse_filter_values(text: str) -> tuple[str, ...]:
    """Split the filter box on commas, semicolons and new lines."""
    parts = re.split(r"[,;\n]+", text or "")
    return tuple(p.strip() for p in parts if p.strip())


def _passes(feat: Feature, opts: ExtractOptions) -> bool:
    if opts.feature_types and feat.feature_type not in opts.feature_types:
        return False
    if opts.filter_key and opts.filter_values:
        value = feat.attributes.get(opts.filter_key)
        if value is None:
            return False
        low = value.lower()
        if not any(v.lower() in low for v in opts.filter_values):
            return False
    return True


_AUTO_SINGLE = ("ID", "Name", "transcript_id", "gene_id", "name", "locus_tag", "gene",
                "query")
_AUTO_GROUP = ("transcript_id", "Parent", "ID", "Name", "gene_id", "name")


def _feature_name(feat: Feature, key: str, *, group_id: str = "") -> str:
    if key == NAME_LOCATION:
        return ""
    if key != NAME_AUTO:
        return feat.attributes.get(key, "") or group_id
    if group_id:
        return group_id
    for k in _AUTO_SINGLE:
        value = feat.attributes.get(k)
        if value:
            return value
    return ""


def _group_ids(feat: Feature, fmt: str) -> list[str]:
    """Transcript ids a piece belongs to (GFF Parent may list several)."""
    if fmt == FORMAT_GTF:
        tid = feat.attributes.get("transcript_id") or feat.attributes.get("gene_id")
        return [tid] if tid else []
    parent = feat.attributes.get("Parent")
    if parent:
        return [p.strip() for p in parent.split(",") if p.strip()]
    tid = feat.attributes.get("transcript_id")
    return [tid] if tid else []


@dataclass
class _Item:
    """One output sequence: one or more pieces on one sequence and strand."""

    seqid: str
    strand: str
    parts: list[tuple[int, int]]
    feature_type: str
    name: str


def select_items(path: Path, fmt: str, opts: ExtractOptions,
                 cancel: CancelFn | None = None) -> list[_Item]:
    """The features to write, in file order (joined pieces grouped)."""
    items: list[_Item] = []
    groups: dict[tuple[str, str], _Item] = {}
    whole: dict[str, None] = {}
    no_coords = 0
    for n, feat in enumerate(iter_features(path, fmt)):
        if cancel is not None and n % 50_000 == 0 and cancel():
            raise ExtractCancelled()
        if not _passes(feat, opts):
            continue
        if opts.whole_sequences:
            if feat.seqid not in whole:
                whole[feat.seqid] = None
                items.append(_Item(feat.seqid, "+", [], feat.feature_type, feat.seqid))
            continue
        if feat.start <= 0:
            no_coords += 1
            continue
        if opts.join_parts:
            if feat.blocks:  # BED12: the blocks of this one line
                items.append(_Item(feat.seqid, feat.strand, list(feat.blocks),
                                   feat.feature_type,
                                   _feature_name(feat, opts.name_key)))
                continue
            gids = _group_ids(feat, fmt)
            if gids:
                for gid in gids:
                    key = (feat.seqid, gid)
                    item = groups.get(key)
                    if item is None:
                        item = _Item(feat.seqid, feat.strand, [], feat.feature_type,
                                     _feature_name(feat, opts.name_key, group_id=gid))
                        groups[key] = item
                        items.append(item)
                    item.parts.append((feat.start, feat.end))
                continue
        items.append(_Item(feat.seqid, feat.strand, [(feat.start, feat.end)],
                           feat.feature_type, _feature_name(feat, opts.name_key)))
    if not items and no_coords:
        raise AnnotationExtractError(
            f"{Path(path).name} has no subject positions (SAM, text report -outfmt 1-4, "
            "or a table without sstart/send columns). Choose Whole subject sequences."
        )
    for item in items:
        if len(item.parts) > 1:
            item.parts.sort()
    return items


def count_selected(path: Path, opts: ExtractOptions, cancel: CancelFn | None = None) -> int:
    return len(select_items(Path(path), annotation_format(Path(path)), opts, cancel))


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------


class _DictIndex(FastaIndex):
    """FastaIndex with O(1) name lookup (genomes can have 100k+ scaffolds)."""

    def __init__(self, base: FastaIndex) -> None:
        super().__init__(path=base.path, kind=base.kind, entries=base.entries,
                         blocks=base.blocks)
        self._by_name = {e.name: e for e in base.entries}

    def entry(self, name: str) -> FaiEntry:
        found = self._by_name.get(name)
        if found is None:
            raise LargeFastaError(f'There is no sequence "{name}" in {self.path.name}.')
        return found

    def lookup(self, seqid: str) -> FaiEntry | None:
        found = self._by_name.get(seqid)
        if found is not None:
            return found
        # BLAST SAM without parsed ids: Subject_N (1-based) / BL_ORD_ID:N (0-based).
        match = _ORDINAL.match(seqid)
        if match:
            i = int(match.group(1)) - 1 if match.group(1) else int(match.group(2))
            return self.entries[i] if 0 <= i < len(self.entries) else None
        # Common naming mismatch between annotation and genome: chr1 vs 1.
        if seqid.lower().startswith("chr"):
            return self._by_name.get(seqid[3:])
        return self._by_name.get(f"chr{seqid}")


_ORDINAL = re.compile(r"^(?:Subject_(\d+)|BL_ORD_ID:(\d+))$")


@dataclass
class ExtractResult:
    output: Path
    written: int = 0
    missing_seqids: dict[str, int] = field(default_factory=dict)
    clipped: int = 0  # flanks cut short at a sequence end (like bedtools slop)
    beyond_end: int = 0  # features past the sequence end: skipped, like bedtools
    total_bases: int = 0


def _with_flanks(parts: list[tuple[int, int]], strand: str, up: int, down: int,
                 length: int) -> tuple[list[tuple[int, int]], bool]:
    left, right = (down, up) if strand == "-" else (up, down)
    parts = list(parts)
    s, e = parts[0]
    parts[0] = (s - left, e)
    s, e = parts[-1]
    parts[-1] = (s, e + right)
    clipped = parts[0][0] < 1 or parts[-1][1] > length
    out = [(max(1, s), min(length, e)) for s, e in parts]
    return [(s, e) for s, e in out if e >= s], clipped


def _wrap(seq: str, width: int) -> str:
    if width <= 0:
        return seq + "\n"
    return "".join(seq[i:i + width] + "\n" for i in range(0, len(seq), width))


def _safe_name(text: str) -> str:
    return re.sub(r"\s+", "_", text.strip())


def extract_annotation_sequences(
    genome: Path,
    annotation: Path,
    output: Path,
    opts: ExtractOptions,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    cancel: CancelFn | None = None,
) -> ExtractResult:
    """Write one FASTA record per selected feature (or joined transcript)."""
    genome = Path(genome).expanduser().resolve()
    annotation = Path(annotation).expanduser().resolve()
    output = Path(output).expanduser()
    if not genome.is_file():
        raise AnnotationExtractError(f"Genome {genome.name} was not found.")
    if not annotation.is_file():
        raise AnnotationExtractError(f"{annotation.name} was not found.")

    def index_progress(done: int, total: int) -> None:
        if progress is not None:
            progress(done, total, f"Indexing {genome.name}")

    try:
        index = _DictIndex(large_fasta.get_index(genome, index_progress, cancel))
    except large_fasta.IndexCancelled as exc:
        raise ExtractCancelled() from exc
    except (LargeFastaError, OSError) as exc:
        raise AnnotationExtractError(f"Could not read genome {genome.name}: {exc}") from exc
    if not index.entries:
        raise AnnotationExtractError(f"No sequences found in {genome.name}.")

    fmt = annotation_format(annotation)
    if progress is not None:
        progress(0, 0, f"Reading {annotation.name}")
    try:
        items = select_items(annotation, fmt, opts, cancel)
    except (OSError, EOFError, gzip.BadGzipFile) as exc:
        raise AnnotationExtractError(f"Could not read {annotation.name}: {exc}") from exc
    if not items:
        raise AnnotationExtractError("No features match the chosen types and filter.")

    if index.kind == large_fasta.KIND_GZIP:
        # Plain gzip cannot jump back: visit features in genome order so the
        # whole file is decompressed once (output is then in genome order).
        order = {e.name: i for i, e in enumerate(index.entries)}

        def _pos(item: _Item) -> tuple[int, int]:
            entry = index.lookup(item.seqid)
            return (order.get(entry.name, -1) if entry else -1,
                    item.parts[0][0] if item.parts else 0)

        items.sort(key=_pos)

    result = ExtractResult(output=output)
    used: dict[str, int] = {}
    tmp = output.with_name(output.name + ".part")
    total = len(items)
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as out, \
                large_fasta.open_seekable(index) as fh:
            for i, item in enumerate(items):
                if i % 500 == 0:
                    if cancel is not None and cancel():
                        raise ExtractCancelled()
                    if progress is not None:
                        progress(i, total, "Extracting")
                entry = index.lookup(item.seqid)
                if entry is None:
                    result.missing_seqids[item.seqid] = (
                        result.missing_seqids.get(item.seqid, 0) + 1
                    )
                    continue
                if opts.whole_sequences:
                    # The whole subject once, named by its location like every
                    # other record, so MSA Extend can still use it.
                    if entry.name in used:
                        continue
                    used[entry.name] = 1
                    seq = large_fasta.fetch(index, entry.name, 1, entry.length, handle=fh)
                    out.write(f">{_safe_name(entry.name)}:0-{entry.length}(+) "
                              "BLAST_subject\n")
                    out.write(_wrap(seq, opts.line_width))
                    result.written += 1
                    result.total_bases += len(seq)
                    continue
                    used[entry.name] = 1
                    seq = large_fasta.fetch(index, entry.name, 1, entry.length, handle=fh)
                    out.write(f">{entry.name}\n")
                    out.write(_wrap(seq, opts.line_width))
                    result.written += 1
                    result.total_bases += len(seq)
                    continue
                if any(e > entry.length for _, e in item.parts) and not (
                    opts.upstream or opts.downstream
                ):
                    # Same as bedtools getfasta: skipped ("beyond the length of ...").
                    # With flanks it is cut at the end instead, like bedtools slop.
                    result.beyond_end += 1
                    continue
                parts, clipped = _with_flanks(item.parts, item.strand, opts.upstream,
                                              opts.downstream, entry.length)
                if clipped:  # flanks stop at the sequence end, like bedtools slop
                    result.clipped += 1
                if not parts:
                    continue
                seq = "".join(
                    large_fasta.fetch(index, entry.name, s, e, handle=fh) for s, e in parts
                )
                minus = opts.strand_aware and item.strand == "-"
                if minus:
                    seq = str(Seq(seq).reverse_complement())
                start, end = parts[0][0], parts[-1][1]
                # Strand as written: "-" only when reverse-complemented, so Extend
                # returns the same orientation.
                loc = f"{item.seqid}:{start - 1}-{end}({'-' if minus else '+'})"
                # Fixed name: chrom:start-end(strand) type [name] [joined=N].
                # The location (0-based start, like bedtools getfasta) is always
                # first so MSA Extend can extend every record; joined pieces give
                # their outer span, so Extend returns the genomic region.
                base = _safe_name(loc)
                desc = ["BED" if item.feature_type == BED_TYPE else item.feature_type]
                feature_name = _safe_name(item.name)
                if feature_name:
                    desc.append(feature_name)
                if len(parts) > 1:
                    desc.append(f"joined={len(parts)}")
                count = used.get(base, 0) + 1
                used[base] = count
                name = base if count == 1 else f"{base}_{count}"
                out.write(f">{name} {' '.join(_safe_name(d) for d in desc)}\n")
                out.write(_wrap(seq, opts.line_width))
                result.written += 1
                result.total_bases += len(seq)
        if not result.written:
            tmp.unlink(missing_ok=True)
            if not result.missing_seqids and result.beyond_end:
                raise AnnotationExtractError(
                    f"All {result.beyond_end:,} feature(s) run past the end of their "
                    f"sequence in {genome.name}. Check that the annotation belongs to "
                    "this genome."
                )
            sample = ", ".join(list(result.missing_seqids)[:3])
            raise AnnotationExtractError(
                "None of the annotation's sequence names were found in "
                f"{genome.name} (for example {sample}). Check that the annotation "
                "belongs to this genome."
            )
        tmp.replace(output)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if progress is not None:
        progress(total, total, "Done")
    return result


def default_output_name(annotation: Path, opts: ExtractOptions) -> str:
    """``<annotation stem>_<types>.fa``, e.g. ``genes_CDS.fa``.

    BLAST input: ``<stem>_hits.fa`` or ``<stem>_subjects.fa``.
    """
    stem = _strip_gz(Path(annotation).name)
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    if annotation_format(Path(annotation)) == FORMAT_BLAST:
        if opts.whole_sequences:
            return re.sub(r"[^\w.\-]+", "_", stem) + "_subjects.fa"
        stem += "_hits"
    elif opts.feature_types and len(opts.feature_types) <= 2:
        stem += "_" + "_".join(sorted(opts.feature_types)).replace(" ", "_")
    if opts.join_parts:
        stem += "_joined"
    if opts.upstream or opts.downstream:
        stem += f"_flank{opts.upstream}-{opts.downstream}"
    return re.sub(r"[^\w.\-]+", "_", stem) + ".fa"
