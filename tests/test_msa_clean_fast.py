"""Fast MSA cleaning (msa_fast) gives byte-identical results to the original code.

The original implementations are kept next to the fast ones as ``*_legacy``
fallbacks, so every test here runs both and compares outputs (or the raised
error). Block / chunk sizes are shrunk and threads forced in some runs so that
small test alignments still go through the multi-block scans, the coarse
filters, row chunking and the parallel paths.
"""

from __future__ import annotations

import itertools
import random
import warnings
from pathlib import Path

import numpy as np
import pytest
from Bio import AlignIO
from Bio.Align import MultipleSeqAlignment
from Bio.Seq import Seq
from Bio.SeqRecord import SeqRecord

from repeatviewer.backends import boundary_predict as bp
from repeatviewer.backends import crop_end_divergence as cdiv
from repeatviewer.backends import crop_end_gap as cgap
from repeatviewer.backends import msa_fast
from repeatviewer.backends import remove_gap as rgap

warnings.filterwarnings("ignore", category=FutureWarning)

BASES = np.frombuffer(b"acgt", dtype=np.uint8)


# ----------------------------------------------------------------------------
# Test alignments
# ----------------------------------------------------------------------------
def make_msa(n_rows, n_cols, seed=0, upper_frac=0.0, n_frac=0.002, mut=0.12,
             ins_frac=0.25, end_trunc=0.4, conserved_frac=0.0):
    """TE-like alignment: fragments, insertion columns, clustered deletions."""
    rng = np.random.default_rng(seed)
    cons = BASES[rng.integers(0, 4, n_cols)]
    is_ins = rng.random(n_cols) < ins_frac
    occ_p = np.where(is_ins, rng.beta(0.6, 3.0, n_cols), rng.beta(40, 0.6, n_cols))
    present = rng.random((n_rows, n_cols)) < occ_p[None, :]
    m = np.broadcast_to(cons, (n_rows, n_cols)).copy()
    mut_rate = np.clip(rng.normal(mut, 0.05, n_rows), 0.0, 0.5)[:, None]
    if conserved_frac:
        mut_rate = mut_rate * (rng.random(n_rows)[:, None] > conserved_frac)
    muts = rng.random((n_rows, n_cols)) < mut_rate
    m[muts] = BASES[rng.integers(0, 4, int(muts.sum()))]
    ins_rand = is_ins[None, :] & present
    m[ins_rand] = BASES[rng.integers(0, 4, int(ins_rand.sum()))]
    if n_frac:
        m[rng.random((n_rows, n_cols)) < n_frac] = ord("n")
    for r in range(n_rows):
        for _ in range(int(rng.poisson(1))):
            a = int(rng.integers(0, n_cols))
            present[r, a:a + int(rng.integers(1, 30))] = False
    m[~present] = ord("-")
    for r in range(n_rows):
        if rng.random() < end_trunc:
            m[r, : int(rng.integers(0, max(1, n_cols // 2)))] = ord("-")
        if rng.random() < end_trunc:
            b = int(rng.integers(0, max(1, n_cols // 2)))
            if b:
                m[r, n_cols - b:] = ord("-")
    if upper_frac:
        up = rng.random(n_rows) < upper_frac
        m[up] = np.where(m[up] == ord("-"), m[up], m[up] - 32 * (m[up] >= 97))
    return m


def write_fasta(path, m, names=None, wrap=60, desc=True, crlf=False):
    nl = "\r\n" if crlf else "\n"
    with open(path, "w", newline="") as f:
        for r in range(m.shape[0]):
            name = names[r] if names else str(r)
            f.write(f">{name}{' sample desc ' + str(r) if desc else ''}{nl}")
            s = m[r].tobytes().decode()
            if wrap:
                for i in range(0, len(s), wrap):
                    f.write(s[i:i + wrap] + nl)
            else:
                f.write(s + nl)


def _cases(tmp: Path):
    i = 0
    for n_rows, n_cols in [(5, 40), (7, 90), (14, 320), (40, 700), (3, 60)]:
        for v in range(4):
            i += 1
            m = make_msa(n_rows, n_cols, seed=i, upper_frac=[0, 0.3, 1.0, 0][v],
                         n_frac=[0.002, 0.05, 0, 0.01][v], mut=[0.12, 0.3, 0.02, 0.0][v],
                         conserved_frac=[0, 0, 0.5, 0.9][v])
            path = tmp / f"in_{i}.fa"
            write_fasta(path, m, wrap=[60, 0, 37, 60][v], desc=v != 1, crlf=v == 2)
            yield path
    rng = np.random.default_rng(9)
    special = {
        "allgap": np.full((6, 50), ord("-"), np.uint8),
        "allN": np.full((6, 50), ord("n"), np.uint8),
        "odd": rng.choice(np.frombuffer(b"acgtACGTnN-.*xX?", np.uint8), (8, 200)),
        "gt": make_msa(8, 200, seed=6),
    }
    special["gt"][:, 60] = ord(">")
    for name, m in special.items():
        path = tmp / f"sp_{name}.fa"
        write_fasta(path, m)
        yield path
    path = tmp / "dup.fa"
    write_fasta(path, make_msa(8, 120, seed=99), names=list("abacbdea"))
    yield path
    path = tmp / "nonascii.fa"
    path.write_text(">s1 é\nacgtacgt\n>s2\nacgtacgt\n>s3\nacgt-cgt\n>s4\nacgtacgt\n>s5\nacgtacgt\n",
                    encoding="utf-8")
    yield path
    path = tmp / "unequal.fa"
    path.write_text(">s1\nacgtacgt\n>s2\nacgtacg\n")
    yield path
    m = np.full((50, 400), ord("a"), np.uint8)  # many window sums exactly at the threshold
    m[:10, ::2] = ord("c")
    m[40:, 1::3] = ord("-")
    path = tmp / "border.fa"
    write_fasta(path, m)
    yield path


@pytest.fixture(params=["default", "small_blocks_threads"])
def mode(request, monkeypatch):
    if request.param == "small_blocks_threads":
        monkeypatch.setattr(msa_fast, "_BLOCK", 37)
        monkeypatch.setattr(msa_fast, "_COARSE", 8)
        monkeypatch.setattr(msa_fast, "_CACHE_BYTES", 600)
        monkeypatch.setattr(msa_fast, "_PARALLEL_MIN_CELLS", 1)
        monkeypatch.setenv("REPEATVIEWER_MSA_THREADS", "3")
    return request.param


def _run(fn, inp, out, *params):
    if out.exists():
        out.unlink()
    try:
        fn(str(inp), str(out), *params)
    except Exception as exc:  # noqa: BLE001 - errors must match too
        return ("error", type(exc).__name__, str(exc))
    return ("ok", out.read_bytes())


# ----------------------------------------------------------------------------
# File functions (MSA Clean)
# ----------------------------------------------------------------------------
GAPPY_PARAMS = [(0.8, 0.4, 0.7, 5), (0.5, 0.2, 0.9, 2), (1.0, 1.0, 0.7, 0), (0.3, 0.6, 0.7, 5)]
ROW_GAP_PARAMS = [(0.05, 300), (0.1, 25), (0.0, 5), (0.5, 1), (0.05, 3000)]
ROW_DIV_PARAMS = [(0.8, 20), (0.7, 40), (0.85, 20), (0.8, 5), (0.9, 1), (0.8, 2000)]


def test_file_functions_match_original(tmp_path, mode):
    pairs = [
        (rgap._remove_gaps_with_similarity_check_legacy, rgap.remove_gaps_with_similarity_check,
         GAPPY_PARAMS),
        (cgap._crop_end_gap_legacy, cgap.crop_end_gap, ROW_GAP_PARAMS),
        (cdiv._crop_end_div_legacy, cdiv.crop_end_div, ROW_DIV_PARAMS),
    ]
    old_out, new_out = tmp_path / "old.fa", tmp_path / "new.fa"
    for inp in _cases(tmp_path):
        for legacy, fast, plist in pairs:
            for p in plist:
                expected = _run(legacy, inp, old_out, *p)
                assert _run(fast, inp, new_out, *p) == expected, (inp.name, fast.__name__, p)


def test_in_memory_pipeline_matches_file_chain(tmp_path, mode):
    funcs = {
        "gappy": rgap._remove_gaps_with_similarity_check_legacy,
        "div": cdiv._crop_end_div_legacy,
        "gap": cgap._crop_end_gap_legacy,
    }
    params = {"gappy": (0.8, 0.4, 0.7, 5), "div": (0.8, 20), "gap": (0.05, 30)}

    def chain(inp, out, stages):
        try:
            cur = inp
            for k, (kind, p) in enumerate(stages):
                nxt = out if k == len(stages) - 1 else tmp_path / f"stage{k}.fa"
                funcs[kind](str(cur), str(nxt), *p)
                cur = nxt
        except Exception as exc:  # noqa: BLE001
            return ("error", type(exc).__name__, str(exc))
        return ("ok", Path(out).read_bytes())

    def fast(inp, out, stages):
        try:
            if not msa_fast.clean_pipeline(str(inp), str(out), stages):
                return "fallback"
        except Exception as exc:  # noqa: BLE001
            return ("error", type(exc).__name__, str(exc))
        return ("ok", Path(out).read_bytes())

    orders = [o for r in (1, 2, 3) for o in itertools.permutations(params, r)]
    for inp in list(_cases(tmp_path))[:12]:
        for order in orders:
            stages = [(k, params[k]) for k in order]
            got = fast(inp, tmp_path / "b.fa", stages)
            if got != "fallback":
                assert got == chain(inp, tmp_path / "a.fa", stages), (inp.name, order)


# ----------------------------------------------------------------------------
# FASTA reader / writer vs Biopython
# ----------------------------------------------------------------------------
def _random_fasta(rng: random.Random) -> bytes:
    n = rng.choice([1, 2, 3, 5])
    length = rng.choice([0, 1, 5, 59, 60, 61, 133])
    alphabet = rng.choice([b"acgt-", b"ACGTN-acgt", b"acgt-.*?>", b"ac gt\t-", b"acgt-\x0b"])
    wrap = rng.choice([0, 1, 7, 60, 61])
    nl = rng.choice([b"\n", b"\r\n", b"\r"])
    out = bytearray()
    for i in range(n):
        head = rng.choice([b"s%d" % i, b"s%d desc  x " % i, b"", b" lead", b"s%d\t tab" % i])
        out += b">" + head + nl
        seq = bytes(rng.choice(alphabet) for _ in range(length + (rng.random() < 0.05)))
        lines = [seq[j:j + wrap] for j in range(0, len(seq), wrap)] if wrap else [seq]
        for line in lines:
            out += line + nl
        if rng.random() < 0.05:
            out += nl
    if rng.random() < 0.1 and out.endswith(nl):
        out = out[: -len(nl)]
    return bytes(out)


def test_reader_matches_biopython(tmp_path):
    rng = random.Random(1)
    path = tmp_path / "f.fa"
    for _ in range(600):
        path.write_bytes(_random_fasta(rng))
        fast = msa_fast.read_fasta_alignment(str(path))
        if fast is None:  # caller falls back to Biopython
            continue
        aln = AlignIO.read(str(path), "fasta")
        assert fast.ids == [r.id for r in aln]
        assert fast.descriptions == [r.description for r in aln]
        assert [fast.matrix[i].tobytes() for i in range(len(aln))] == [bytes(r.seq) for r in aln]


def test_writer_matches_biopython(tmp_path):
    rng = np.random.default_rng(3)
    for _ in range(300):
        n = int(rng.integers(1, 6))
        length = int(rng.choice([0, 1, 59, 60, 61, 121, 250]))
        m = rng.choice(np.frombuffer(b"acgtN-.", np.uint8), (n, length))
        ids = [str(rng.choice(["a", "b c", "", "x\ty", "id1"])) for _ in range(n)]
        descs = [str(rng.choice(["", "a", "a desc", "b c d", "x\ty z"])) for _ in range(n)]
        records = [SeqRecord(Seq(m[i].tobytes()), id=ids[i], description=descs[i]) for i in range(n)]
        with open(tmp_path / "bio.fa", "w") as f:
            AlignIO.write(MultipleSeqAlignment(records), f, "fasta")
        msa_fast.write_fasta_alignment(
            str(tmp_path / "fast.fa"), msa_fast.fasta_title_lines(ids, descs), m
        )
        assert (tmp_path / "fast.fa").read_bytes() == (tmp_path / "bio.fa").read_bytes()


# ----------------------------------------------------------------------------
# Boundary prediction cleaning (TEtrimmer port)
# ----------------------------------------------------------------------------
def _same(a, b):
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        return (isinstance(a, np.ndarray) and isinstance(b, np.ndarray) and a.dtype == b.dtype
                and a.shape == b.shape and bool((a == b).all()))
    if isinstance(a, tuple):
        return isinstance(b, tuple) and len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b and type(a) is type(b)


def _call(fn, *a, **k):
    try:
        return ("ok", fn(*a, **k))
    except Exception as exc:  # noqa: BLE001
        return ("error", type(exc).__name__)


def _as_unicode(x):
    if isinstance(x, np.ndarray) and x.dtype == np.uint8:
        return x.astype(np.uint32).view("<U1")
    if isinstance(x, tuple):
        return tuple(_as_unicode(y) for y in x)
    return x


def test_boundary_cleaning_matches_original(mode):
    checks = [
        (bp._clean_column_legacy, bp.clean_column, [(0.01,), (0.2,)], {}),
        (bp._remove_gaps_with_similarity_check_legacy, bp.remove_gaps_with_similarity_check,
         [(), (0.5, 0.2, 0.9, 2)], {}),
        (bp._consensus_legacy, bp.consensus, [(0.8,), (0.55, "?"), (0.7, "NN")], {}),
        (bp._crop_end_legacy, bp.crop_end, [(20, 40), (28.000000000000004, 40), (16, 20), (3.4, 4)], {}),
        (bp._crop_end_legacy, bp.crop_end, [(16, 20)], {"crop_l": False}),
        (bp._crop_end_legacy, bp.crop_end, [(16, 20)], {"crop_r": False}),
        (bp._crop_end_by_gap_legacy, bp.crop_end_by_gap, [(0.1, 250), (0.05, 30), (0.2, 5)], {}),
    ]
    rng = np.random.default_rng(5)
    mats = [make_msa(n, c, seed=s, upper_frac=u, mut=mu)
            for s, (n, c, u, mu) in enumerate([(5, 60, 0, 0.1), (20, 400, 0.3, 0.3),
                                               (60, 900, 0, 0.02), (8, 120, 1.0, 0.1)])]
    mats.append(rng.choice(np.frombuffer(b"acgtACGTnN-.*", np.uint8), (12, 300)))
    border = np.full((50, 400), ord("a"), np.uint8)
    border[:10, ::2] = ord("c")
    mats.append(border)
    for m8 in mats:
        mu = m8.astype(np.uint32).view("<U1")
        for legacy, fast, plist, kw in checks:
            for p in plist:
                expected = _call(legacy, mu, *p, **kw)
                assert _same(_call(fast, mu, *p, **kw), expected), (fast.__name__, p, kw)
                got8 = _call(fast, m8.copy(), *p, **kw)
                if got8[0] == "ok":
                    got8 = ("ok", _as_unicode(got8[1]))
                assert _same(got8, expected), (fast.__name__, p, kw, "uint8")
