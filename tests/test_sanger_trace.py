"""Sanger .ab1 chromatograms: trimming, reverse complement, FASTA/FASTQ and the
Preview page."""

from __future__ import annotations

from pathlib import Path

from repeatviewer.backends import sanger_trace as st


def _trace() -> st.SangerTrace:
    seq = "NNACGTACGTNN"
    qual = [2, 3, 30, 35, 40, 40, 38, 36, 30, 32, 4, 2]
    n = len(seq) * 10
    traces = {b: [0] * n for b in "ACGT"}
    peaks = [5 + 10 * i for i in range(len(seq))]
    for i, b in enumerate(seq):
        if b in traces:
            traces[b][peaks[i]] = 100
    return st.SangerTrace("read1", seq, qual, traces, peaks)


def test_mott_trim_keeps_good_middle():
    assert _trace().clear_range() == (2, 10)
    assert st.mott_trim([1, 2, 3]) == (0, 0)


def test_reverse_complement_swaps_channels_and_peaks():
    t = _trace()
    rc = t.reverse_complemented()
    assert rc.sequence == "NNACGTACGTNN"[::-1].translate(str.maketrans("ACGT", "TGCA"))
    assert rc.quality == list(reversed(t.quality))
    # The A peak of base 3 is a T peak at the mirrored base.
    i = 2
    j = t.length - 1 - i
    assert rc.traces["T"][rc.peaks[j]] == 100
    assert rc.reversed and rc.reverse_complemented().sequence == t.sequence


def test_fasta_and_fastq():
    t = _trace()
    assert t.to_fasta() == ">read1\nNNACGTACGTNN\n"
    fq = t.to_fastq(2, 10).splitlines()
    assert fq[0] == "@read1 trimmed=3-10"
    assert fq[1] == "ACGTACGT"
    assert fq[3] == "".join(chr(q + 33) for q in t.quality[2:10])


def test_sanger_files_preview_as_chromatogram():
    from repeatviewer.widgets import preview_tabs as pt

    assert pt.is_previewable_file(Path("x.ab1"))
    assert pt._preview_kind(Path("x.AB1")) == "sanger"


def test_panel_shows_trace(qapp):
    from repeatviewer.widgets.sanger_view import SangerTracePanel

    panel = SangerTracePanel()
    t = _trace()
    panel._forward = t
    panel._show(t)
    assert "read1" in panel.summary.text()
    panel.find_edit.setText("CGTA")
    assert panel.find_next()
    assert panel.view.selection() == (3, 7)
    assert panel.read_text("fasta", trimmed=True) == ">read1 trimmed=3-10\nACGTACGT\n"
    panel.revcomp_box.setChecked(True)
    assert panel.trace().reversed


def test_zoom_bar_matches_overview(qapp):
    from repeatviewer.widgets.sanger_view import SangerTracePanel, _MAX_X_SCALE

    panel = SangerTracePanel()
    panel.resize(900, 400)
    panel.show()
    t = _trace()
    panel._forward = t
    panel._show(t)
    qapp.processEvents()
    panel.zoom_slider.setValue(panel.zoom_slider.maximum())
    assert abs(panel.view.x_scale() - _MAX_X_SCALE) < 1e-6
    panel.fit_read()
    assert panel.zoom_slider.value() == 0
    panel.pos_start.setValue(3)
    panel.pos_end.setValue(6)
    panel.zoom_to_positions()
    assert panel.view.selection() == (2, 6)
    assert (panel.pos_start.value(), panel.pos_end.value()) == (3, 6)


def test_shift_wheel_on_trace_zooms(qapp):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    from repeatviewer.widgets.sanger_view import SangerTracePanel

    panel = SangerTracePanel()
    panel.resize(400, 300)
    panel.show()
    n = 300
    seq = "ACGT" * (n // 4)
    t = st.SangerTrace("long", seq, [30] * n, {b: [0] * (n * 12) for b in "ACGT"},
                       [6 + 12 * i for i in range(n)])
    panel._forward = t
    panel._show(t)
    qapp.processEvents()
    panel.fit_read()
    before = panel.view.x_scale()
    ev = QWheelEvent(QPointF(50, 100), QPointF(50, 100), QPoint(), QPoint(0, 120),
                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.ShiftModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    qapp.sendEvent(panel.view, ev)
    assert panel.view.x_scale() > before


def test_strongest_channel_under_an_n():
    t = _trace()
    assert t.strongest_at(2) == "A"
    assert t.strongest_at(0) == ""  # an N with no signal


def _long_panel(qapp, n=300):
    from repeatviewer.widgets.sanger_view import SangerTracePanel

    panel = SangerTracePanel()
    panel.resize(500, 300)
    panel.show()
    seq = "ACGT" * (n // 4)
    t = st.SangerTrace("long", seq, [30] * n, {b: [0] * (n * 12) for b in "ACGT"},
                       [6 + 12 * i for i in range(n)])
    panel._forward = t
    panel._show(t)
    qapp.processEvents()
    return panel


def test_zoom_keeps_point_under_cursor_and_buttons_change_height(qapp):
    panel = _long_panel(qapp)
    view = panel.view
    view.set_offset(1000)
    x = 120.0
    before = (view.offset() + x - view._MARGIN_X) / view.x_scale()
    view.zoom_by(1.3, x)
    after = (view.offset() + x - view._MARGIN_X) / view.x_scale()
    assert abs(before - after) < 1e-6
    assert panel.hbar.value() == round(view.offset())
    gain = view.y_gain()
    panel.zoom_in.click()
    assert view.y_gain() > gain


def test_drag_select_and_scrollbar(qapp):
    panel = _long_panel(qapp)
    view = panel.view
    panel.hbar.setValue(500)
    assert round(view.offset()) == 500
    view.set_selection(10, 20)
    assert (panel.pos_start.value(), panel.pos_end.value()) == (11, 20)


def test_other_sanger_formats_are_previewed():
    from repeatviewer.widgets import preview_tabs as pt

    for name in ("x.scf", "x.phd.1", "x.phd", "x.ab1"):
        assert pt.is_previewable_file(Path(name)), name
        assert pt._preview_kind(Path(name)) == "sanger", name
    assert not st.is_sanger_trace_path(Path("x.1"))


def test_load_phd(tmp_path):
    f = tmp_path / "read.phd.1"
    f.write_text(
        "BEGIN_SEQUENCE S1\n\nBEGIN_COMMENT\n\nCHROMAT_FILE: S1\nBASECALLER_VERSION: KB 1.4\n"
        "END_COMMENT\n\nBEGIN_DNA\nn 2 8\nA 40 20\nc 35 33\nEND_DNA\n\nEND_SEQUENCE\n"
    )
    t = st.load_trace(f)
    assert t.sequence == "NAC" and t.quality == [2, 40, 35] and t.peaks == [8, 20, 33]
    assert not t.has_traces and t.trace_length == 45
    assert t.info["Basecaller"] == "KB 1.4"


def _scf_v3(seq, quals, peaks, traces):
    import struct

    n, samples = len(seq), len(traces["A"])

    def delta2(values):
        out = list(values)
        for _ in range(2):
            prev = 0
            for i, v in enumerate(out):
                out[i], prev = (v - prev) & 0xFFFF, v
        return out

    sample_bytes = b"".join(struct.pack(f">{samples}H", *delta2(traces[b])) for b in "ACGT")
    comments = b"NAME=demo\nMACH=ABI 3730\n\x00"
    bases = struct.pack(f">{n}I", *peaks)
    for b in "ACGT":
        bases += bytes(q if c == b else 0 for c, q in zip(seq, quals))
    bases += seq.encode() + bytes(3 * n)
    samples_off = 128
    bases_off = samples_off + len(sample_bytes)
    comments_off = bases_off + len(bases)
    header = b".scf" + struct.pack(">8I", samples, samples_off, n, 0, 0, bases_off,
                                   len(comments), comments_off)
    header += b"3.00" + struct.pack(">4I", 2, 0, 0, 0)
    header += bytes(128 - len(header))
    return header + sample_bytes + bases + comments


def test_load_scf_v3(tmp_path):
    traces = {"A": [0, 5, 300, 5, 0, 0], "C": [0, 0, 0, 0, 200, 9],
              "G": [1, 2, 3, 4, 5, 6], "T": [0] * 6}
    f = tmp_path / "read.scf"
    f.write_bytes(_scf_v3("AC", [38, 25], [2, 4], traces))
    t = st.load_trace(f)
    assert t.sequence == "AC" and t.quality == [38, 25] and t.peaks == [2, 4]
    assert t.traces == traces
    assert t.name == "demo" and t.info["Instrument"] == "ABI 3730"
