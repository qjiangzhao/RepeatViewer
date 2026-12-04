"""Show BLAST coverage appears only when the MSA has a coverage plot."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from repeatviewer.widgets.multi_sequence_overview import MultiSequenceOverviewPanel


def test_blast_coverage_toggle_follows_data(qapp: QApplication, tmp_path: Path) -> None:
    path = tmp_path / "aln.fa"
    path.write_text(">a\nACGTACGT\n>b\nACGT--GT\n")
    panel = MultiSequenceOverviewPanel(path)
    panel.load_path(path, msa_mode=True)
    row = panel._rail.show_blast_coverage_row
    assert row.isHidden()
    panel.set_blast_coverage([1, 2, 3, 4, 4, 3, 2, 1])
    assert not row.isHidden()
    panel.clear_blast_coverage(delete_file=True)
    assert row.isHidden()
    # Reference boundaries stay offered in MSA mode.
    assert not panel._rail.show_standard_boundaries.isHidden()
    panel.deleteLater()
