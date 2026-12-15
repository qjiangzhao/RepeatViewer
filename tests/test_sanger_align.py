"""Sanger read → reference alignment, and several reads → contig view."""

from __future__ import annotations

import json
import random

from repeatviewer.backends import map_reference as mr
from repeatviewer.backends import sanger_align as sa
from repeatviewer.backends import sanger_trace as st


def _read(seq: str, name: str = "r") -> st.SangerTrace:
    n = len(seq)
    traces = {b: [0] * (n * 10) for b in "ACGT"}
    peaks = [5 + 10 * i for i in range(n)]
    return st.SangerTrace(name, seq, [40] * n, traces, peaks)


def _random(n: int, seed: int) -> str:
    rng = random.Random(seed)
    return "".join(rng.choice("ACGT") for _ in range(n))


def test_forward_read_with_a_mismatch_and_a_deletion():
    core = _random(400, 1)
    ref = _random(1000, 2) + core + _random(1000, 3)
    read = core[:100] + ("A" if core[100] != "A" else "C") + core[101:250] + core[253:]
    aln = sa.align_read(_read(read), [("plasmid", ref)])
    assert aln.strand == "+" and aln.ref_name == "plasmid"
    assert aln.ref_start == 1000
    kinds = dict(aln.differences())
    assert kinds[100] == "mismatch"
    assert "deletion" in kinds.values()
    assert aln.counts()["deletion"] == 3


def test_reverse_read_is_flipped():
    core = _random(500, 4)
    ref = _random(800, 5) + core + _random(800, 6)
    aln = sa.align_read(_read(st.reverse_complement(core)), [("g", ref)])
    assert aln.strand == "-"
    assert aln.read_seq == core
    assert aln.identity() == 1.0


def test_no_match_raises():
    try:
        sa.align_read(_read(_random(300, 7)), [("g", _random(5000, 8))])
    except sa.SangerAlignError:
        return
    raise AssertionError("expected SangerAlignError")


def test_contig_document(tmp_path):
    core = _random(900, 9)
    ref_path = tmp_path / "ref.fa"
    ref_path.write_text(">ref\n" + _random(300, 10) + core + _random(300, 11) + "\n")
    reads = []
    for k, (a, b, rc) in enumerate(((0, 500, False), (400, 900, True))):
        seq = core[a:b]
        if k == 0:
            seq = seq[:200] + ("T" if seq[200] != "T" else "G") + seq[201:]
        if rc:
            seq = st.reverse_complement(seq)
        phd = tmp_path / f"read{k}.phd.1"
        phd.write_text("BEGIN_SEQUENCE r\nBEGIN_DNA\n"
                       + "".join(f"{c} 40 {5 + 10 * i}\n" for i, c in enumerate(seq))
                       + "END_DNA\nEND_SEQUENCE\n")
        reads.append(phd)
    out, problems = sa.build_contig_document(reads, ref_path, tmp_path / "x.rvmap")
    assert not problems
    data = mr.load_rvmap(out)
    contig = data["contigs"][0]
    assert contig["n_reads"] == 2 and data["summary"]["n_reversed"] == 1
    starts = sorted(r["start"] for r in contig["reads"])
    assert starts == [300, 700]
    assert any(v[0] == 300 + 200 + 1 for v in contig["variants"])  # 1-based
    json.dumps(data)


def test_genome_sized_reference_uses_sparse_seeds(tmp_path):
    # Over 2 Mb: the few-seeds pass (one scan of the genome per seed) must find it.
    core = _random(700, 12)
    genome = tmp_path / "genome.fa"
    with genome.open("w") as fh:
        fh.write(">chr1\n" + _random(1_500_000, 13) + "\n")
        fh.write(">chr2\n" + _random(600_000, 14) + st.reverse_complement(core)
                 + _random(400_000, 15) + "\n")
    records = sa.load_reference(genome)
    aln = sa.align_read(_read(core), records, str(genome))
    assert aln.ref_name == "chr2" and aln.strand == "-"
    assert aln.ref_start == 600_000 and aln.identity() == 1.0
    assert sa.load_reference(genome) is records  # read once, then reused


def test_panel_aligns_in_the_background(qapp, tmp_path, monkeypatch):
    import time

    from repeatviewer.widgets import sanger_view
    from repeatviewer.widgets.sanger_view import SangerTracePanel

    monkeypatch.setattr(sanger_view, "_remember_reference", lambda _p: None)

    core = _random(400, 16)
    ref = tmp_path / "ref.fa"
    ref.write_text(">ins\n" + _random(500, 17) + core + _random(500, 18) + "\n")
    panel = SangerTracePanel()
    panel.resize(800, 400)
    panel.show()
    t = _read(st.reverse_complement(core))
    panel._forward = t
    panel._show(t)
    panel.align_to(ref)
    deadline = time.time() + 20
    while panel._align_job is not None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    assert panel.align_bar.isVisible()
    assert panel.revcomp_box.isChecked()  # reverse read flipped
    assert "100.0% identical" in panel.align_label.text()
