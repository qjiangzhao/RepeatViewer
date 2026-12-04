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
