"""Help > Keyboard Shortcuts list and keys shown beside context-menu items."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QMenu

from repeatviewer.keyboard_shortcuts import (
    DELETE_FILES_KEY,
    IS_MAC,
    KeyboardShortcutsDialog,
    key_text,
    panel_delete_key,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_dialog_lists_and_filters(app) -> None:
    dialog = KeyboardShortcutsDialog()
    text = dialog._view.toPlainText()
    for section in ("File", "Edit", "Files and folders", "Preview", "Genome browser", "Tree"):
        assert section in text
    assert key_text(DELETE_FILES_KEY) in text
    assert "Delete the selected files" in text
    dialog._filter.setText("delete")
    filtered = dialog._view.toPlainText()
    assert "Delete the selected files" in filtered
    assert "Quit" not in filtered
    dialog._filter.setText("no such shortcut")
    assert "No shortcut matches" in dialog._view.toPlainText()


def _context_menu_actions(table, monkeypatch) -> dict[str, object]:
    import repeatviewer.widgets.file_list_table as flt

    captured: dict[str, object] = {}

    class CapturingMenu(QMenu):
        def exec(self, *args, **kwargs):  # noqa: A003
            for action in self.actions():
                if action.text():
                    captured[action.text()] = action
            return None

    monkeypatch.setattr(flt, "QMenu", CapturingMenu)
    table._show_context_menu(table.visualRect(table.model().index(0, 1)).center())
    return captured


def test_file_menu_shows_keys(app, tmp_path: Path, monkeypatch) -> None:
    from repeatviewer.widgets.file_list_table import FileListTableWidget

    table = FileListTableWidget()
    path = tmp_path / "a.fa"
    path.write_text(">a\nACGT\n")
    table.add_file_row(path)
    table.resize(600, 300)
    table.show()
    app.processEvents()
    table.selectRow(0)
    actions = _context_menu_actions(table, monkeypatch)
    expected = {
        "Rename": QKeySequence("F2"),
        "Cut": QKeySequence(QKeySequence.StandardKey.Cut),
        "Copy": QKeySequence(QKeySequence.StandardKey.Copy),
        "Delete": QKeySequence(DELETE_FILES_KEY if IS_MAC else panel_delete_key()),
    }
    for label, seq in expected.items():
        action = actions[label]
        assert action.shortcut() == seq, label
        assert action.isShortcutVisibleInContextMenu(), label
    # Items without a key stay without one.
    assert actions["Copy Path"].shortcut().isEmpty()
    table.close()


def test_main_window_keys(app, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    from repeatviewer.main_window import MainWindow

    window = MainWindow()
    shortcuts = {}
    for top in window.menuBar().actions():
        menu = top.menu()
        if menu is None:
            continue
        for action in menu.actions():
            shortcuts[action.text()] = action.shortcut()
    assert shortcuts["Delete"] == QKeySequence(DELETE_FILES_KEY)
    assert shortcuts["&Keyboard Shortcuts"] == QKeySequence("Ctrl+/")
    window._show_keyboard_shortcuts()
    assert window._keyboard_shortcuts_dialog.isVisible()
    window._keyboard_shortcuts_dialog.close()
    window.close()


def test_panel_section_names(app) -> None:
    dialog = KeyboardShortcutsDialog()
    text = dialog._view.toPlainText()
    assert "Files and folders panel" in text
    assert "Preview panel" in text
    assert "Preview panel: MSA and multi-sequence view" in text
    assert "Replace with Gaps - (selected sequences, region or columns; MSA)" in text


def _msa_panel(tmp_path: Path):
    from repeatviewer.widgets.multi_sequence_overview import MultiSequenceOverviewPanel

    path = tmp_path / "aln.fa"
    path.write_text(">seqA\nACGTACGTAC\n>seqB\nACGTAAGTAC\n>seqC\nTTGTACGTAC\n")
    panel = MultiSequenceOverviewPanel(path)
    panel.resize(800, 400)
    panel.load_path(path, msa_mode=True)
    return panel


def test_msa_menu_shows_keys(app, tmp_path: Path) -> None:
    from repeatviewer.keyboard_shortcuts import (
        SEQ_COPY_UNGAPPED_KEY,
        SEQ_EXTRACT_KEY,
        SEQ_EXTRACT_UNGAPPED_KEY,
        fill_gaps_key,
    )

    panel = _msa_panel(tmp_path)
    panel._bars.set_selected_rows([1])
    menu = panel._build_overview_context_menu()
    actions = {a.text(): a for a in menu.actions() if a.text()}
    expected = {
        "Rename sequence": QKeySequence("F2"),
        "Copy Sequence": QKeySequence(QKeySequence.StandardKey.Copy),
        "Copy Sequence without gap": QKeySequence(SEQ_COPY_UNGAPPED_KEY),
        "Extract Sequence": QKeySequence(SEQ_EXTRACT_KEY),
        "Extract Sequence without gap": QKeySequence(SEQ_EXTRACT_UNGAPPED_KEY),
        "Delete": QKeySequence(panel_delete_key()),
        "Replace with Gaps -": QKeySequence(fill_gaps_key()),
    }
    for label, seq in expected.items():
        assert actions[label].shortcut() == seq, label
        assert actions[label].isShortcutVisibleInContextMenu(), label
    assert actions["Replace with Gaps -"].isEnabled()
    panel.close()


def _press(widget, key, mods) -> None:
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent

    QApplication.sendEvent(widget, QKeyEvent(QEvent.Type.KeyPress, key, mods))


def test_msa_keys_copy_extract_and_fill(app, tmp_path: Path, monkeypatch) -> None:
    from PySide6.QtCore import Qt

    panel = _msa_panel(tmp_path)
    ctrl = Qt.KeyboardModifier.ControlModifier
    alt = Qt.KeyboardModifier.AltModifier

    panel._bars.set_selected_rows([0])
    QApplication.clipboard().clear()
    _press(panel._bars, Qt.Key.Key_C, ctrl)
    assert QApplication.clipboard().text().startswith(">seqA")

    calls = []
    monkeypatch.setattr(panel, "_extract_selection", lambda **kw: calls.append(kw))
    _press(panel._names, Qt.Key.Key_E, ctrl)
    _press(panel._names, Qt.Key.Key_E, ctrl | alt)
    assert calls == [{}, {"without_gaps": True}]

    renamed = []
    monkeypatch.setattr(panel, "_rename_selected_sequence", lambda: renamed.append(1))
    _press(panel._bars, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier)
    assert renamed == [1]

    # Plain letters still edit, so nothing is taken when no Ctrl is held.
    event_calls = len(calls)
    _press(panel._bars, Qt.Key.Key_E, Qt.KeyboardModifier.NoModifier)
    assert len(calls) == event_calls

    # Replace with Gaps - keeps the alignment width.
    panel._bars.set_selected_rows([])
    panel._bars.set_region_selection(2, 4)
    width = panel._bars.max_length()
    panel._fill_selection_with_gaps()
    assert panel._bars.max_length() == width
    assert any("-" in s for s in panel._bars.msa_sequences())
    panel.close()
