"""Save icon on the Overview toolbar mirrors the rail Save (dot = unsaved)."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from repeatviewer.widgets.preview_controls import AnnotationZoomBar, toolbar_button_name


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_save_icon_follows_dirty_state_and_saves(app, tmp_path: Path) -> None:
    from repeatviewer.widgets.multi_sequence_overview import MultiSequenceOverviewPanel

    fasta = tmp_path / "msa.fa"
    fasta.write_text(">a\nACGT\n>b\nACGT\n", encoding="utf-8")
    panel = MultiSequenceOverviewPanel(fasta)
    calls = []
    panel._save_overview_annotations = lambda: calls.append(1)  # type: ignore[method-assign]
    bar = AnnotationZoomBar()
    bar.set_overview_mode(True)
    panel.bind_annotation_zoom_bar(bar)
    assert toolbar_button_name(bar._save_btn) == "Save"
    assert not bar.is_save_dirty()

    panel._annotations_dirty = True
    assert bar.is_save_dirty()
    assert panel._rail.save_btn.text() == "Save •"

    bar._save_btn.click()
    assert calls == [1]

    panel._annotations_dirty = False
    assert not bar.is_save_dirty()
    panel.close()
    bar.close()
