"""Sanger sequencing results: ABI ``.ab1``, ``.scf`` and Phred ``.phd`` files.

``.ab1`` (read with Biopython) and ``.scf`` (Staden format, read here) hold the
four fluorescence traces, the base calls, where each base was called in the
trace and its Phred quality. A ``.phd.1`` file from the basecaller holds the
calls, qualities and peak positions but no traces.
Also finds the good-quality part of the read (Mott trimming, as in
Biopython and most trace viewers) and writes the read as FASTA or FASTQ.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from Bio import SeqIO

SANGER_SUFFIXES = {".ab1", ".abi", ".ab!", ".scf"}
_PHD_NAME = re.compile(r"\.phd(\.\d+)?$", re.IGNORECASE)
BASES = "GATC"
# Phred 20 = 1 error in 100: below that a base is shown as low quality.
LOW_QUALITY = 20
_COMPLEMENT = str.maketrans("ACGTNacgtnRYKMSWBDHVrykmswbdhv", "TGCANtgcanYRMKSWVHDByrmkswvhdb")


def is_sanger_trace_path(path: Path) -> bool:
    path = Path(path)
    return path.suffix.lower() in SANGER_SUFFIXES or bool(_PHD_NAME.search(path.name))


def is_phd_path(path: Path) -> bool:
    return bool(_PHD_NAME.search(Path(path).name))


def reverse_complement(seq: str) -> str:
    return seq.translate(_COMPLEMENT)[::-1]


@dataclass
class SangerTrace:
    name: str
    sequence: str
    quality: list[int]
    # Trace intensity per channel, keyed by base letter (A, C, G, T).
    traces: dict[str, list[int]]
    # Trace sample index where each base was called.
    peaks: list[int]
    path: Path | None = None
    reversed: bool = False
    info: dict[str, str] = field(default_factory=dict)

    @property
    def length(self) -> int:
        return len(self.sequence)

    @property
    def has_traces(self) -> bool:
        return any(self.traces.values())

    @property
    def trace_length(self) -> int:
        n = max((len(v) for v in self.traces.values()), default=0)
        if n == 0 and self.peaks:
            # Calls only (.phd): lay the bases out on their peak positions.
            n = max(self.peaks) + 12
        return n

    @property
    def max_signal(self) -> int:
        return max((max(v) for v in self.traces.values() if v), default=1) or 1

    def peak_heights(self) -> list[int]:
        """Signal of the called base at each base's peak (tallest channel for N)."""
        heights = []
        for i, p in enumerate(self.peaks):
            data = self.traces.get(self.sequence[i]) if i < len(self.sequence) else None
            if data and 0 <= p < len(data):
                heights.append(data[p])
            else:
                heights.append(max((v[p] for v in self.traces.values() if 0 <= p < len(v)), default=0))
        return heights

    def display_max(self, start: int = 0, end: int | None = None) -> int:
        """Signal drawn at full height for bases ``start:end``: a high but typical peak.

        Dye blobs and spikes can be many times taller than real peaks, and the
        signal fades along the read, so this follows the peaks around the bases
        shown rather than the tallest point of the whole trace.
        """
        heights = getattr(self, "_heights", None)
        if heights is None:
            heights = self._heights = self.peak_heights()
        window = sorted(h for h in heights[start:end] if h > 0)
        if len(window) < 5:
            window = sorted(h for h in heights if h > 0)
        if not window:
            return self.max_signal
        return max(1, int(window[int(0.9 * (len(window) - 1))] * 1.25))

    def strongest_at(self, index: int) -> str:
        """The channel with the tallest signal at a base's peak ("" when none)."""
        if not (0 <= index < len(self.peaks)):
            return ""
        p = self.peaks[index]
        best, best_v = "", 0
        for base, data in self.traces.items():
            if 0 <= p < len(data) and data[p] > best_v:
                best, best_v = base, data[p]
        return best

    def mean_quality(self) -> float:
        return sum(self.quality) / len(self.quality) if self.quality else 0.0

    def count_at_least(self, q: int = LOW_QUALITY) -> int:
        return sum(1 for v in self.quality if v >= q)

    def clear_range(self, cutoff: float = 0.05) -> tuple[int, int]:
        """The good part of the read as ``(start, end)`` (0-based, end exclusive)."""
        return mott_trim(self.quality, cutoff)

    def reverse_complemented(self) -> SangerTrace:
        """The same read seen from the other strand (traces mirrored, channels swapped)."""
        n = self.trace_length
        pair = {"A": "T", "C": "G", "G": "C", "T": "A"}
        traces = {pair[b]: list(reversed(v)) for b, v in self.traces.items()}
        peaks = [n - 1 - p for p in reversed(self.peaks)]
        return SangerTrace(
            name=self.name,
            sequence=reverse_complement(self.sequence),
            quality=list(reversed(self.quality)),
            traces=traces,
            peaks=peaks,
            path=self.path,
            reversed=not self.reversed,
            info=dict(self.info),
        )

    def to_fasta(self, start: int = 0, end: int | None = None, width: int = 70) -> str:
        seq = self.sequence[start:end]
        header = self._header(start, end)
        lines = [seq[i:i + width] for i in range(0, len(seq), width)] or [""]
        return f">{header}\n" + "\n".join(lines) + "\n"

    def to_fastq(self, start: int = 0, end: int | None = None) -> str:
        seq = self.sequence[start:end]
        qual = "".join(chr(min(93, max(0, q)) + 33) for q in self.quality[start:end])
        return f"@{self._header(start, end)}\n{seq}\n+\n{qual}\n"

    def _header(self, start: int, end: int | None) -> str:
        header = self.name
        if self.reversed:
            header += " reverse_complement"
        stop = self.length if end is None else end
        if start > 0 or stop < self.length:
            header += f" trimmed={start + 1}-{stop}"
        return header


def mott_trim(quality: list[int], cutoff: float = 0.05) -> tuple[int, int]:
    """Modified Mott algorithm: the stretch with the best summed (cutoff - error)."""
    best = (0, 0)
    best_score = 0.0
    score = 0.0
    start = 0
    for i, q in enumerate(quality):
        score += cutoff - 10 ** (q / -10.0)
        if score < 0:
            score = 0.0
            start = i + 1
        elif score > best_score:
            best_score = score
            best = (start, i + 1)
    return best


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode("latin-1", "replace").strip("\x00 ")
    return str(value)


def load_ab1(path: Path) -> SangerTrace:
    """Read an ABI chromatogram. Raises ``ValueError`` when it cannot be read."""
    path = Path(path)
    try:
        record = SeqIO.read(str(path), "abi")
    except Exception as exc:  # Biopython raises several types for bad files
        raise ValueError(f"Could not read {path.name} as an ABI trace: {exc}") from exc
    raw = record.annotations.get("abif_raw", {})
    # DATA9..12 are the analysed traces, in the dye order FWO_1 gives.
    order = _text(raw.get("FWO_1", b"GATC")).upper() or BASES
    traces: dict[str, list[int]] = {}
    for i, base in enumerate(order[:4]):
        data = raw.get(f"DATA{9 + i}")
        if data is None:
            continue
        traces[base] = [int(v) for v in data]
    for base in "ACGT":
        traces.setdefault(base, [])
    peaks = [int(v) for v in raw.get("PLOC2") or raw.get("PLOC1") or []]
    sequence = str(record.seq).upper()
    quality = list(record.letter_annotations.get("phred_quality") or [0] * len(sequence))
    if len(peaks) != len(sequence):
        n = min(len(peaks), len(sequence))
        sequence, quality, peaks = sequence[:n], quality[:n], peaks[:n]
    info = {}
    for key, label in (
        ("SMPL1", "Sample"),
        ("TUBE1", "Well"),
        ("MCHN1", "Instrument"),
        ("RUND1", "Run date"),
        ("SPAC2", "Basecaller"),
        ("SPAC1", "Peak spacing"),
        ("PDMF1", "Dye set"),
    ):
        if key in raw:
            value = raw[key]
            if key == "RUND1" and hasattr(value, "year"):
                info[label] = value.isoformat()
            else:
                info[label] = _text(value)
    name = _text(raw.get("SMPL1", b"")) or record.id or path.stem
    return SangerTrace(
        name=name,
        sequence=sequence,
        quality=quality,
        traces=traces,
        peaks=peaks,
        path=path,
        info=info,
    )


def load_trace(path: Path) -> SangerTrace:
    """Read any supported Sanger file. Raises ``ValueError`` when it cannot be read."""
    path = Path(path)
    if is_phd_path(path):
        return load_phd(path)
    if path.suffix.lower() == ".scf":
        return load_scf(path)
    return load_ab1(path)


def trace_companion(path: Path) -> Path | None:
    """For a calls-only .phd file: an .ab1 or .scf of the same read beside it."""
    path = Path(path)
    stem = _PHD_NAME.sub("", path.name)
    for suffix in (".ab1", ".scf", ".abi"):
        candidate = path.with_name(stem + suffix)
        if candidate.is_file():
            return candidate
    return None


def load_phd(path: Path) -> SangerTrace:
    """Read a Phred/KB ``.phd`` file: base, quality and peak position per line."""
    path = Path(path)
    try:
        text = path.read_text(encoding="latin-1")
    except OSError as exc:
        raise ValueError(f"Could not read {path.name}: {exc}") from exc
    name = _PHD_NAME.sub("", path.name)
    info: dict[str, str] = {}
    seq: list[str] = []
    qual: list[int] = []
    peaks: list[int] = []
    in_dna = in_comment = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("BEGIN_SEQUENCE"):
            parts = line.split(None, 1)
            if len(parts) > 1:
                info["Sample"] = parts[1]
        elif line == "BEGIN_COMMENT":
            in_comment = True
        elif line == "END_COMMENT":
            in_comment = False
        elif line == "BEGIN_DNA":
            in_dna = True
        elif line == "END_DNA":
            in_dna = False
        elif in_comment and ":" in line:
            key, value = (x.strip() for x in line.split(":", 1))
            label = {"CHROMAT_FILE": "Trace file", "BASECALLER_VERSION": "Basecaller",
                     "TIME": "Run date"}.get(key)
            if label:
                info[label] = value
        elif in_dna and line:
            parts = line.split()
            if len(parts) >= 3:
                try:
                    q, peak = int(parts[1]), int(parts[2])
                except ValueError:
                    continue
                seq.append(parts[0].upper())
                qual.append(q)
                peaks.append(peak)
    if not seq:
        raise ValueError(f"{path.name} has no base calls (BEGIN_DNA … END_DNA).")
    return SangerTrace(
        name=name,
        sequence="".join(seq),
        quality=qual,
        traces={b: [] for b in "ACGT"},
        peaks=peaks,
        path=path,
        info=info,
    )


def _undelta(values: list[int], bits: int) -> list[int]:
    """SCF v3 traces are stored as second differences; undo both passes."""
    mask = (1 << bits) - 1
    out = list(values)
    for _ in range(2):
        prev = 0
        for i, v in enumerate(out):
            prev = (prev + v) & mask
            out[i] = prev
    return out


def load_scf(path: Path) -> SangerTrace:
    """Read a Staden SCF trace (versions 2 and 3)."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"Could not read {path.name}: {exc}") from exc
    if len(data) < 128 or data[:4] != b".scf":
        raise ValueError(f"{path.name} is not an SCF trace file.")
    (samples, samples_off, n_bases, _lclip, _rclip, bases_off, comments_size,
     comments_off) = struct.unpack(">8I", data[4:36])
    version = data[36:40].decode("latin-1", "replace")
    sample_size, _code_set = struct.unpack(">II", data[40:48])
    if sample_size not in (1, 2):
        sample_size = 2
    fmt = "B" if sample_size == 1 else "H"
    try:
        major = float(version)
    except ValueError:
        major = 3.0
    traces: dict[str, list[int]] = {}
    try:
        count = 4 * samples
        raw = list(struct.unpack(f">{count}{fmt}",
                                 data[samples_off:samples_off + count * sample_size]))
        if major >= 3:
            for k, base in enumerate("ACGT"):
                traces[base] = _undelta(raw[k * samples:(k + 1) * samples], 8 * sample_size)
        else:
            for k, base in enumerate("ACGT"):
                traces[base] = raw[k::4]
        if major >= 3:
            o = bases_off
            peaks = list(struct.unpack(f">{n_bases}I", data[o:o + 4 * n_bases]))
            o += 4 * n_bases
            probs = {}
            for base in "ACGT":
                probs[base] = data[o:o + n_bases]
                o += n_bases
            sequence = data[o:o + n_bases].decode("latin-1").upper()
        else:
            peaks, chars = [], []
            probs = {b: bytearray() for b in "ACGT"}
            for i in range(n_bases):
                rec = data[bases_off + 12 * i:bases_off + 12 * i + 12]
                peaks.append(struct.unpack(">I", rec[:4])[0])
                for k, base in enumerate("ACGT"):
                    probs[base].append(rec[4 + k])
                chars.append(chr(rec[8]))
            sequence = "".join(chars).upper()
    except struct.error as exc:
        raise ValueError(f"{path.name} is cut short or damaged: {exc}") from exc
    quality = []
    for i, base in enumerate(sequence):
        if base in probs:
            quality.append(probs[base][i])
        else:  # N: the best of the four
            quality.append(min(p[i] for p in probs.values()))
    info: dict[str, str] = {"Format": f"SCF {version.strip()}"}
    name = path.stem
    comments = data[comments_off:comments_off + comments_size].decode("latin-1", "replace")
    for line in comments.split("\n"):
        if "=" in line:
            key, value = (x.strip(" \x00\r") for x in line.split("=", 1))
            if key == "NAME" and value:
                name = value
            label = {"NAME": "Sample", "MACH": "Instrument", "DATE": "Run date",
                     "BCSW": "Basecaller", "DYEP": "Dye set"}.get(key)
            if label and value:
                info[label] = value
    return SangerTrace(name=name, sequence=sequence, quality=quality, traces=traces,
                       peaks=peaks, path=path, info=info)
