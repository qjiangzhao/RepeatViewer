"""Align Sanger reads to a reference (plasmid, gene or a whole genome).

``align_read`` finds where a read sits on the reference with exact k-mer hits
on both strands (``str.find`` is fast even on a genome), then aligns it to a
window around the best hit with Biopython's local ``PairwiseAligner``. A read
from a reverse primer comes back as ``strand == "-"``: show its reverse
complement and the alignment indices fit it.

``build_contig_document`` aligns several reads of one clone and writes the
same ``.rvmap`` document that Tools → Mapping writes, so they open in the
contig view with consensus, coverage and variants.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from Bio.Align import PairwiseAligner

# Module-level imports on purpose (Python 3.15 lazy-import proxies).
from repeatviewer.backends import map_reference as mr
from repeatviewer.backends import sanger_trace as st

_K = 16
_SEED_STEP = 6
_MAX_HITS_PER_KMER = 40
_FLANK = 400
# Below this, a reference is aligned in full when seeding finds nothing.
_SMALL_REFERENCE = 60_000


class SangerAlignError(RuntimeError):
    pass


@dataclass
class ReadAlignment:
    """A read on a reference. Indices are for the read as shown (``strand``)."""

    ref_name: str
    ref_path: str
    strand: str                 # "+" or "-": "-" = show the read reverse complemented
    ref_start: int              # 0-based, on the whole reference record
    ref_end: int
    score: float
    # One entry per alignment column: (read index or -1, ref position or -1).
    columns: list[tuple[int, int]] = field(default_factory=list)
    read_seq: str = ""
    ref_window: str = ""
    window_offset: int = 0

    def ref_base(self, pos: int) -> str:
        return self.ref_window[pos - self.window_offset]

    # -- per read base ---------------------------------------------------------
    def read_map(self) -> dict[int, int]:
        """Read index → reference position (insertions map to -1)."""
        return {r: p for r, p in self.columns if r >= 0}

    def deletions(self) -> dict[int, str]:
        """Read index → reference bases missing from the read just before it."""
        out: dict[int, str] = {}
        pending: list[str] = []
        for r, p in self.columns:
            if r < 0:
                pending.append(self.ref_base(p))
            elif pending:
                out[r] = "".join(pending)
                pending = []
        return out

    def differences(self) -> list[tuple[int, str]]:
        """(read index, kind) for every difference: mismatch, N, insertion, deletion."""
        out: list[tuple[int, str]] = []
        dels = self.deletions()
        for r, p in self.columns:
            if r < 0:
                continue
            if r in dels:
                out.append((r, "deletion"))
            base = self.read_seq[r]
            if p < 0:
                out.append((r, "insertion"))
            elif base == "N":
                out.append((r, "N"))
            elif base != self.ref_base(p):
                out.append((r, "mismatch"))
        return out

    def counts(self) -> dict[str, int]:
        c = Counter(kind for _r, kind in self.differences())
        dels = self.deletions()
        c["deletion"] = sum(len(s) for s in dels.values())
        matches = sum(1 for r, p in self.columns
                      if r >= 0 and p >= 0 and self.read_seq[r] == self.ref_base(p))
        c["match"] = matches
        c["columns"] = len(self.columns)
        return dict(c)

    def identity(self) -> float:
        """Matching columns out of all columns except the read's N calls."""
        c = self.counts()
        cols = c.get("columns", 0) - c.get("N", 0)
        return c["match"] / cols if cols > 0 else 0.0

    def gapped_rows(self) -> tuple[str, str]:
        """(reference row, read row) with '-' for gaps."""
        ref, read = [], []
        for r, p in self.columns:
            ref.append(self.ref_base(p) if p >= 0 else "-")
            read.append(self.read_seq[r] if r >= 0 else "-")
        return "".join(ref), "".join(read)


_REFERENCE_CACHE: dict[tuple[str, float, int], list[tuple[str, str]]] = {}


def load_reference(path: Path) -> list[tuple[str, str]]:
    """Every record of a FASTA (plain or gzipped), upper case. The last one read
    is kept, so aligning several reads to one genome reads it once."""
    try:
        stat = Path(path).stat()
        key = (str(Path(path).resolve()), stat.st_mtime, stat.st_size)
    except OSError as exc:
        raise SangerAlignError(f"Could not read the reference {Path(path).name}: {exc}") from exc
    if key in _REFERENCE_CACHE:
        return _REFERENCE_CACHE[key]

    try:
        records = [(name, seq.upper()) for name, seq in mr.iter_sequences(Path(path))]
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise SangerAlignError(f"Could not read the reference {Path(path).name}: {exc}") from exc
    records = [(n, s) for n, s in records if s]
    if not records:
        raise SangerAlignError(f"{Path(path).name} has no sequences.")
    _REFERENCE_CACHE.clear()
    _REFERENCE_CACHE[key] = records
    return records


def _seed_region(query: str, start: int, end: int, step: int = _SEED_STEP) -> list[tuple[int, str]]:
    out = []
    for i in range(start, max(start, end - _K) + 1, step):
        kmer = query[i:i + _K]
        if len(kmer) == _K and "N" not in kmer:
            out.append((i, kmer))
    return out


def _best_diagonal(seeds: list[tuple[int, str]], ref: str) -> tuple[int, int]:
    """(votes, diagonal) of the most supported read→reference offset."""
    votes: Counter = Counter()
    for qi, kmer in seeds:
        pos = ref.find(kmer)
        n = 0
        while pos >= 0 and n < _MAX_HITS_PER_KMER:
            votes[(pos - qi) // 32] += 1
            n += 1
            pos = ref.find(kmer, pos + 1)
    if not votes:
        return 0, 0
    bin_, count = votes.most_common(1)[0]
    # Neighbouring bins belong to the same placement (indels shift the diagonal).
    count += votes.get(bin_ - 1, 0) + votes.get(bin_ + 1, 0)
    return count, bin_ * 32


def _aligner():
    aligner = PairwiseAligner()
    aligner.mode = "local"
    aligner.match_score = 2
    aligner.mismatch_score = -3
    aligner.open_gap_score = -6
    aligner.extend_gap_score = -2
    aligner.wildcard = "N"
    return aligner


def align_to_window(read_seq: str, window: str, offset: int, *, ref_name: str,
                    ref_path: str, strand: str) -> ReadAlignment | None:
    """Local alignment of ``read_seq`` (as shown) to ``window`` of a reference."""
    if not read_seq or not window:
        return None
    aligner = _aligner()
    try:
        best = aligner.align(window, read_seq)[0]
    except (IndexError, ValueError, OverflowError):
        return None
    coords = np.asarray(best.coordinates)
    columns: list[tuple[int, int]] = []
    for k in range(coords.shape[1] - 1):
        r0, r1 = int(coords[0, k]), int(coords[0, k + 1])
        q0, q1 = int(coords[1, k]), int(coords[1, k + 1])
        if r1 > r0 and q1 > q0:
            columns.extend((q0 + j, offset + r0 + j) for j in range(r1 - r0))
        elif r1 > r0:
            columns.extend((-1, offset + r) for r in range(r0, r1))
        elif q1 > q0:
            columns.extend((q, -1) for q in range(q0, q1))
    ref_positions = [p for _r, p in columns if p >= 0]
    if not ref_positions:
        return None
    return ReadAlignment(
        ref_name=ref_name, ref_path=ref_path, strand=strand,
        ref_start=min(ref_positions), ref_end=max(ref_positions) + 1,
        score=float(best.score), columns=columns, read_seq=read_seq,
        ref_window=window, window_offset=offset,
    )


def align_read(trace: st.SangerTrace, records: list[tuple[str, str]],
               ref_path: str = "") -> ReadAlignment:
    """Place a read (either strand) on the best matching reference record.

    ``trace`` is the read as it came from the sequencer (forward). The result's
    ``read_seq`` and indices are for the orientation in ``strand``.
    """
    forward = trace.sequence.upper()
    reverse = st.reverse_complement(forward)
    cs, ce = trace.clear_range()
    if ce - cs < 30:
        cs, ce = 0, len(forward)
    n = len(forward)
    total = sum(len(r) for _n, r in records)
    # Each seed is one pass over the reference: on a genome use about a dozen
    # per strand (seconds), on a plasmid or gene many (instant, more sensitive).
    passes = [max(_SEED_STEP, (ce - cs) // 12)] if total > 2_000_000 else []
    passes.append(_SEED_STEP)
    candidates = []
    for step in passes:
        seeds_f = _seed_region(forward, cs, ce, step)
        seeds_r = _seed_region(reverse, n - ce, n - cs, step)
        for name, ref in records:
            for strand, query, seeds in (("+", forward, seeds_f), ("-", reverse, seeds_r)):
                votes, diag = _best_diagonal(seeds, ref)
                if votes >= 2:
                    candidates.append((votes, name, ref, strand, query, diag))
        if candidates or total > 50_000_000:
            break
    candidates.sort(key=lambda c: -c[0])
    tried = []
    for votes, name, ref, strand, query, diag in candidates[:4]:
        lo = max(0, diag - _FLANK)
        hi = min(len(ref), diag + len(query) + _FLANK)
        aln = align_to_window(query, ref[lo:hi], lo, ref_name=name, ref_path=ref_path,
                              strand=strand)
        if aln is not None:
            tried.append(aln)
    if not tried and sum(len(s) for _n, s in records) <= _SMALL_REFERENCE:
        # Too many errors for exact seeds: align in full on both strands.
        for name, ref in records:
            for strand, query in (("+", forward), ("-", reverse)):
                aln = align_to_window(query, ref, 0, ref_name=name, ref_path=ref_path,
                                      strand=strand)
                if aln is not None:
                    tried.append(aln)
    if not tried:
        raise SangerAlignError(
            "The read does not match the reference: no stretch of 16 identical bases "
            "was found on either strand."
        )
    best = max(tried, key=lambda a: a.score)
    if best.score < 40:
        raise SangerAlignError(
            "The read barely matches the reference (best local alignment score "
            f"{best.score:.0f}). Check that this is the right reference."
        )
    return best


# --------------------------------------------------------------------------
# Several reads of one clone → contig view (.rvmap)
# --------------------------------------------------------------------------

def build_contig_document(read_paths: list[Path], ref_path: Path, out_path: Path,
                          *, progress=None) -> tuple[Path, list[str]]:
    """Align every read to the reference and write a contig-view ``.rvmap``.

    Returns the document path and a list of reads that could not be placed
    (``"name: reason"``). The reference is cut to the region the reads cover
    (plus a margin) when it is long, so the view shows base-level detail.
    """
    records = load_reference(ref_path)
    placed: list[tuple[str, ReadAlignment, st.SangerTrace]] = []
    problems: list[str] = []
    for k, path in enumerate(read_paths):
        if progress is not None:
            progress(k, len(read_paths), Path(path).name)
        try:
            trace = st.load_trace(Path(path))
            placed.append((Path(path).name, align_read(trace, records, str(ref_path)), trace))
        except (ValueError, SangerAlignError) as exc:
            problems.append(f"{Path(path).name}: {exc}")
    if not placed:
        raise SangerAlignError("None of the reads could be placed on the reference.\n\n"
                               + "\n".join(problems))
    # One contig: the record most reads landed on.
    target = Counter(a.ref_name for _n, a, _t in placed).most_common(1)[0][0]
    for name, a, _t in placed:
        if a.ref_name != target:
            problems.append(f"{name}: matches {a.ref_name}, not {target}")
    placed = [p for p in placed if p[1].ref_name == target]
    full = dict(records)[target]
    lo = min(a.ref_start for _n, a, _t in placed)
    hi = max(a.ref_end for _n, a, _t in placed)
    if len(full) > 20_000:
        lo, hi = max(0, lo - 200), min(len(full), hi + 200)
        contig_id = f"{target}:{lo + 1:,}-{hi:,}"
    else:
        lo, hi = 0, len(full)
        contig_id = target
    reference = full[lo:hi]
    acc = mr.ContigAccumulator(contig_id, len(reference), True, [], 10_000)
    reads_json = []
    n_reversed = 0
    for name, a, trace in placed:
        ref_row, read_row = a.gapped_rows()
        projected = mr.project_gapped_pair(ref_row, read_row)
        if projected is None:
            continue
        rel_start, _rel_end, row, rrow, ins, clipped, clip_left = projected
        # Positions from project_gapped_pair count from the rows' first base.
        start = a.ref_start + rel_start - lo
        end = start + len(row)
        read = mr.MappedRead(
            name=Path(name).stem, ref_id=contig_id, start=start, end=end, strand=a.strand,
            row=row, insertions=[(a.ref_start + p - lo, s) for p, s in ins],
            ref_row=rrow, query_length=trace.length, clipped=clipped, clip_left=clip_left,
        )
        mr.compute_stats(read)
        n_reversed += a.strand == "-"
        acc.add(read, [], 1)
        reads_json.append(mr._read_json(read, [], 1))
    consensus, ref_to_cons = mr.build_consensus(reference, acc.counts, acc.insertions)
    variants = mr.call_variants(reference, acc.counts, acc.insertions, [])
    identities = [r["identity"] for r in reads_json]
    title = f"{len(reads_json)} Sanger read{'s' if len(reads_json) != 1 else ''} aligned to {Path(ref_path).name}"
    payload = {
        "format": mr.RVMAP_FORMAT, "version": mr.RVMAP_VERSION, "created": mr.run_stamp(),
        "title": title, "reference": str(ref_path),
        "queries": [str(p) for p in read_paths],
        "engine": "sanger", "engine_version": "Biopython local alignment", "preset": "",
        "options": {},
        "summary": {"n_sequences": len(read_paths), "n_placed": len(reads_json),
                    "n_placements": len(reads_json), "n_reversed": int(n_reversed),
                    "n_unused": len(problems),
                    "mean_identity": round(float(np.mean(identities)), 4) if identities else None},
        "warnings": problems,
        "alignment": "", "details_dir": "", "details": {},
        "unused": [[p.split(":", 1)[0], p.split(":", 1)[-1].strip()] for p in problems],
        "contigs": [{
            "id": contig_id, "length": len(reference), "detailed": True,
            "n_reads": len(reads_json),
            "mean_identity": round(float(np.mean(identities)), 4) if identities else 0.0,
            "reference": reference, "consensus": consensus,
            "ref_to_cons": mr.rle(ref_to_cons), "coverage": mr.rle(acc.coverage()),
            "bin_size": 1, "features": [], "feature_summary": [],
            "variants": [[v.pos, v.ref, v.alt, v.count, v.depth, v.context, v.features]
                         for v in variants],
            "reads": sorted(reads_json, key=lambda r: (r["start"], r["end"])),
        }],
    }
    out_path = Path(out_path)
    out_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return out_path, problems

