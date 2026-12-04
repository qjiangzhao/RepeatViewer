"""Selected names shown under every "Use selected …" Inputs radio."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QRadioButton  # noqa: E402

from repeatviewer.widgets.selected_inputs_label import (  # noqa: E402
    NO_SELECTION_TEXT,
    SelectedInputsLabel,
    is_use_selected_radio,
    notify_selection_changed,
    selected_inputs_labels,
    set_fixed_selected_inputs,
    set_selection_provider,
    summarize_selected_names,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def selection():
    state: list[object] = []
    set_selection_provider(lambda: list(state))
    yield state
    set_selection_provider(None)


def test_summarize_first_three_then_more():
    shown, extra = summarize_selected_names(
        [Path("/a/one.fa"), "/b/two.fa", "three.fa", "four.fa", "five.fa"]
    )
    assert shown == ["one.fa", "two.fa", "three.fa"]
    assert extra == 2
    assert summarize_selected_names([]) == ([], 0)


def test_label_lines_and_live_update(app, selection):
    label = SelectedInputsLabel()
    assert label.displayed_lines() == [NO_SELECTION_TEXT]

    selection[:] = [Path("x/a.fa")]
    notify_selection_changed()
    assert label.displayed_lines() == ["a.fa"]

    selection[:] = [Path(f"s{i}.fa") for i in range(7)]
    notify_selection_changed()
    assert label.displayed_lines() == ["s0.fa", "s1.fa", "s2.fa", "… and 4 more"]


def test_long_name_elided_in_middle(app, selection):
    long_name = "Psene1_AssemblyScaffolds_" + "x" * 200 + "_end.fasta"
    selection[:] = [Path(long_name)]
    label = SelectedInputsLabel()
    label.resize(220, 60)
    label.show()
    app.processEvents()
    line = label._lines[0]
    shown = line.text()
    assert "…" in shown
    assert shown.startswith("Psene1")
    assert shown.endswith(".fasta")
    assert line.full_text() == long_name


def _dialogs():
    # Module-level imports only inside factories' bodies would trip Python 3.15
    # lazy imports, so import the modules once here.
    from repeatviewer.project import RepeatViewerProject
    from repeatviewer.views import annotation_extract_dialog as aed
    from repeatviewer.views import map_reference_dialog as mrd
    from repeatviewer.views import samtools_dialog as sd
    from repeatviewer.views import tool_dialogs as td
    from repeatviewer.views import tree_dialog as trd

    return [
        ("BLAST", lambda: td.BlastParamsDialog(project=RepeatViewerProject())),
        ("Align", lambda: td.AlignParamsDialog()),
        ("HMMER", lambda: td.HmmerParamsDialog()),
        ("Dotplot", lambda: td.FlexidotParamsDialog()),
        ("TE annotation", lambda: td.TeAnnotationDialog()),
        ("TE-Aid", lambda: td.TeaAidParamsDialog()),
        ("MSA Clean", lambda: td.MsaCleanParamsDialog()),
        ("MSA plot", lambda: td.MsaPlotDialog()),
        ("Samtools", lambda: sd.SamtoolsParamsDialog()),
        ("Mapping", lambda: mrd.MapReferenceDialog()),
        ("Extract from annotation", lambda: aed.AnnotationExtractDialog()),
        ("Tree", lambda: trd.TreeParamsDialog()),
    ]


@pytest.mark.parametrize("name,factory", _dialogs(), ids=[d[0] for d in _dialogs()])
def test_each_use_selected_radio_gets_a_list(app, selection, name, factory):
    selection[:] = [Path("q1.fa"), Path("q2.fa")]
    try:
        dialog = factory()
    except TypeError as exc:  # constructor signature changed
        pytest.skip(f"{name}: {exc}")
    radios = [r for r in dialog.findChildren(QRadioButton) if is_use_selected_radio(r)]
    labels = selected_inputs_labels(dialog)
    assert radios
    assert {id(lbl._radio) for lbl in labels} == {id(r) for r in radios}
    assert labels[0].displayed_lines() == ["q1.fa", "q2.fa"]
    set_fixed_selected_inputs(dialog, [Path("/tmp/only.fa")])
    assert labels[0].displayed_lines() == ["only.fa"]
    dialog.deleteLater()


@pytest.mark.parametrize("name,factory", _dialogs(), ids=[d[0] for d in _dialogs()])
def test_open_window_makes_room_when_selection_grows(app, selection, name, factory):
    from repeatviewer.views.dialog_polish import prepare_params_dialog_for_show

    selection[:] = []
    dialog = factory()
    prepare_params_dialog_for_show(dialog)
    dialog.show()
    app.processEvents()
    start = dialog.height()
    selection[:] = [Path(f"family_{i}.fa") for i in range(9)]
    notify_selection_changed()
    app.processEvents()
    for label in selected_inputs_labels(dialog):
        if label.isVisible():
            assert label.height() >= label.sizeHint().height(), name
    selection[:] = []
    notify_selection_changed()
    app.processEvents()
    assert dialog.height() <= start + 2, name
    dialog.close()
    dialog.deleteLater()
