"""Fast MSA loading (NumPy FASTA parse, column counts, overview fills) matches the old code."""

from __future__ import annotations

import random

import numpy as np
import pytest
from Bio import SeqIO

from repeatviewer.backends import sequence_features as sf
from repeatviewer.backends.large_fasta import open_fasta_text
from repeatviewer.backends.msa_coordinates import (
    MSA_COLOR_MODE_IDS,
    _column_residue_frequencies_legacy,
    column_residue_frequencies,
    column_residue_frequencies_lazy,
)

_CASES = {
    "crlf": b">a desc\r\nACGT\r\nac-.\r\n>b\r\nAAAA\r\nTTTT\r\n",
    "blank": b">a\n\nAC GT\n\t\n>b x\nACGT\n\n",
    "noeol": b">a\nACGT\n>b\nACGA",
    "emptyid": b">\nACGT\n> \nAAAA\n>c\nAC\n>d\nGG\n",
    "emptyseq": b">a\n>b\nAC\n",
    "onlyhdr": b">a",
    "empty": b"",
    "comment": b";c\n>a\nAC\n",
    "nonascii_hdr": ">µx desc\nACGT\n>b\nAAAA\n".encode(),
    "nonascii_seq": ">a\nACµT\n>b\nAAAAA\n".encode(),
    "oldmac": b">a\rACGT\r>b\rAAAA\r",
    "gt_mid": b">a\nAC>GT\n>b\nAAAAA\n",
    "dup": b">a\nAC\n>a\nGT\n>a\nTT\n",
    "prot": b">p1\nMKV*LL-\n>p2\nmkv-ll.\n",
}


def _ref_width(path):
    count, length = 0, None
    try:
        for record in SeqIO.parse(open_fasta_text(path), "fasta"):
            if not str(record.id).strip():
                continue
            n = len(record.seq)
            if n <= 0:
                return None
            if length is None:
                length = n
            elif n != length:
                return None
            count += 1
    except (OSError, ValueError):
        return None
    return length if count >= 2 and length else None


def _ref_rows(path):
    ids, seqs = [], []
    for record in SeqIO.parse(open_fasta_text(path), "fasta"):
        rid = str(record.id).strip()
        if rid:
            ids.append(rid)
            seqs.append(str(record.seq).upper())
    if not ids:
        raise ValueError("empty")
    return sf.uniquify_record_ids(ids), seqs


def _outcome(fn, path):
    try:
        return ("ok", fn(path))
    except Exception as exc:  # noqa: BLE001 - compare error kinds
        return ("err", type(exc).__name__)


@pytest.mark.parametrize("name", sorted(_CASES))
def test_fast_fasta_parse_matches_biopython(tmp_path, name):
    path = tmp_path / f"{name}.fa"
    path.write_bytes(_CASES[name])
    sf._ALIGNED_WIDTH_CACHE.clear()
    assert _outcome(sf.aligned_fasta_width, path) == ("ok", _ref_width(path))
    assert _outcome(sf.load_fasta_rows, path) == _outcome(_ref_rows, path)


def test_random_fasta_parse_matches_biopython(tmp_path):
    rng = random.Random(5)
    for i in range(40):
        data = b""
        width = rng.randint(0, 50)
        for j in range(rng.randint(1, 6)):
            data += b">" + rng.choice([b"x", b"y z", b"", b"r%d" % j])
            data += rng.choice([b"\n", b"\r\n"])
            n = width if rng.random() < 0.7 else rng.randint(0, 50)
            seq = bytes(rng.choice(b"ACGTacgtnN-.*  ") for _ in range(n))
            step = rng.randint(1, 20)
            data += b"\n".join(seq[k : k + step] for k in range(0, len(seq), step))
            data += rng.choice([b"\n", b"", b"\n\n"])
        path = tmp_path / f"r{i}.fa"
        path.write_bytes(data)
        sf._ALIGNED_WIDTH_CACHE.clear()
        assert _outcome(sf.aligned_fasta_width, path) == ("ok", _ref_width(path))
        assert _outcome(sf.load_fasta_rows, path) == _outcome(_ref_rows, path)


def test_column_frequencies_match_legacy():
    rng = random.Random(1)
    for _ in range(200):
        n, w = rng.randint(1, 30), rng.randint(1, 40)
        alphabet = rng.choice(
            ["ACGT-", "acgtACGT-.nN", "ACDEFGHIKLMNPQRSTVWY*-x.", "-"]
        )
        seqs = ["".join(rng.choice(alphabet) for _ in range(w)) for _ in range(n)]
        legacy = _column_residue_frequencies_legacy(seqs)
        lazy = column_residue_frequencies_lazy(seqs)
        assert len(lazy) == len(legacy)
        assert lazy == legacy
        assert list(lazy) == legacy
        assert lazy[-1] == legacy[-1]
        assert column_residue_frequencies(seqs) == legacy


def test_overview_fill_vectorised_matches_per_cell(qapp):
    from repeatviewer.widgets.multi_sequence_overview import _BarsCanvas

    rng = random.Random(7)
    modes = sorted(MSA_COLOR_MODE_IDS)
    for t in range(12):
        n, w = rng.randint(2, 8), rng.randint(1, 40)
        alphabet = rng.choice(["ACGT-", "acgtACGT-.nNxX", "ACDEFGHIKLMNPQRSTVWY*-X."])
        seqs = ["".join(rng.choice(alphabet) for _ in range(w)) for _ in range(n)]
        canvas = _BarsCanvas()
        canvas.set_msa_data([f"r{i}" for i in range(n)], seqs)
        for mode in modes:
            canvas._msa_color_mode = mode
            for thr in (0.0, 0.4, 1.0):
                canvas._msa_divergence_threshold = thr
                for std in (None, n - 1):
                    canvas._msa_diff_standard_id = None if std is None else f"r{std}"
                    for row in range(n):
                        cols = np.arange(w + 2, dtype=np.int64)
                        got, gap = canvas._msa_fill_argb_cols(row, cols)
                        for i, col in enumerate(cols.tolist()):
                            ch = seqs[row][col] if col < w else "-"
                            color = canvas._msa_overview_fill_color(col, ch, row=row)
                            want = 0 if color is None else int(color.rgba())
                            assert int(got[i]) == want, (mode, thr, std, row, col)
                            assert bool(gap[i]) == (ch in "-.")
