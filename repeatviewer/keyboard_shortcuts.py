"""Every keyboard shortcut in the app, plus helpers to show keys in menus.

``SHORTCUT_SECTIONS`` is the single list behind Help > Keyboard Shortcuts.
Keep it in step when a shortcut is added or changed elsewhere.

Keys are written the portable Qt way ("Ctrl+Shift+O"). On macOS Qt shows
Ctrl as ⌘, so the same text reads ⇧⌘O there.
"""

from __future__ import annotations

import html
import platform
from typing import Union

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLineEdit,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

IS_MAC = platform.system() == "Darwin"

KeySpec = Union[str, QKeySequence.StandardKey, Qt.Key]

# Delete the selected files: ⌘⌫ on macOS, Ctrl+Backspace elsewhere. Lives on
# Edit > Delete. Plain Del / Backspace also work while the Files panel has focus.
DELETE_FILES_KEY = "Ctrl+Backspace"
# File > Search Files…: search all workspace folders (⇧⌘F on macOS).
FIND_FILES_KEY = "Ctrl+Shift+F"
# Help > Keyboard Shortcuts itself (⌘/ on macOS).
SHOW_SHORTCUTS_KEY = "Ctrl+/"
# Preview side panel tabs: Display, Annotation, Find (⌘1 / ⌘2 / ⌘3 on macOS).
RAIL_TAB_KEYS = ("Ctrl+1", "Ctrl+2", "Ctrl+3")
# Flip between Display and Annotation: Control+Tab on macOS (Qt "Meta" is the
# Control key there; ⌘Tab belongs to the system), Ctrl+Tab elsewhere.
RAIL_FLIP_TAB_KEY = "Meta+Tab" if IS_MAC else "Ctrl+Tab"
# Multi-sequence / MSA view in the Preview panel (right-click menu items).
# Copy (⌘C) and Rename (F2) reuse the Edit-menu keys.
SEQ_COPY_UNGAPPED_KEY = "Ctrl+Alt+C"  # ⌥⌘C
SEQ_EXTRACT_KEY = "Ctrl+E"  # ⌘E
SEQ_EXTRACT_UNGAPPED_KEY = "Ctrl+Alt+E"  # ⌥⌘E


def fill_gaps_key() -> str:
    """Shift + the plain delete key: fill the MSA selection with gaps (⇧⌫ / Shift+Del)."""
    return "Shift+Backspace" if IS_MAC else "Shift+Delete"


def event_matches(event, spec: KeySpec) -> bool:
    """True when the key event is exactly ``spec`` (modifiers included)."""
    if isinstance(spec, QKeySequence.StandardKey):
        return bool(event.matches(spec))
    mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
    for seq in key_sequences(spec):
        if seq.count() != 1:
            continue
        combo = seq[0]
        if combo.key() == Qt.Key(event.key()) and combo.keyboardModifiers() == mods:
            return True
    return False


def panel_delete_key() -> str:
    """The plain delete key users expect on this platform (⌫ on macOS, Del elsewhere)."""
    return "Backspace" if IS_MAC else "Delete"


def key_sequences(spec: KeySpec) -> list[QKeySequence]:
    if isinstance(spec, QKeySequence.StandardKey):
        return [seq for seq in QKeySequence.keyBindings(spec) if not seq.isEmpty()]
    if isinstance(spec, Qt.Key):
        return [QKeySequence(spec)]
    seq = QKeySequence(spec)
    return [] if seq.isEmpty() else [seq]


def key_text(spec: KeySpec) -> str:
    """The key as this platform writes it in menus (⇧⌘O, Ctrl+Shift+O, ...)."""
    seqs = key_sequences(spec)
    if not seqs:
        return ""
    return seqs[0].toString(QKeySequence.SequenceFormat.NativeText)


def show_shortcut(action: QAction | None, spec: KeySpec) -> QAction | None:
    """Show ``spec`` right-aligned beside a context-menu item.

    For an item in a pop-up context menu this is only a label: Qt never fires
    shortcuts of items in a menu that is not on the menu bar, so the real key
    (on the Edit menu or on the panel) keeps working on its own and nothing is
    registered twice. macOS hides keys in context menus unless told otherwise.
    """
    if action is None:
        return None
    seqs = key_sequences(spec)
    if not seqs:
        return action
    action.setShortcut(seqs[0])
    action.setShortcutVisibleInContextMenu(True)
    return action


def typeable_bindings(standard: QKeySequence.StandardKey) -> list[str]:
    """This platform's keys for ``standard``, minus dedicated media keys (a "Redo" key)."""
    out: list[str] = []
    for seq in QKeySequence.keyBindings(standard):
        if seq.isEmpty() or seq[0].key().value >= Qt.Key.Key_Back.value:
            continue
        text = seq.toString(QKeySequence.SequenceFormat.PortableText)
        if text and text not in out:
            out.append(text)
    return out


# (section, [(what it does, [keys...]), ...]); a key that is empty on this
# platform (e.g. Preferences on Windows) is left out of the list.
def shortcut_sections() -> list[tuple[str, list[tuple[str, list[KeySpec]]]]]:
    std = QKeySequence.StandardKey
    delete_key = panel_delete_key()
    refresh: list[KeySpec] = typeable_bindings(std.Refresh)
    if "F5" not in refresh:
        refresh.append("F5")
    # Redo as the Edit menu lists it (Cmd+Shift+Z on macOS; Ctrl+Y and
    # Ctrl+Shift+Z elsewhere), without legacy extras such as Alt+Shift+Backspace.
    redo: list[KeySpec] = [
        k for k in typeable_bindings(std.Redo) if "Alt+" not in k
    ] or ["Ctrl+Shift+Z"]
    return [
        (
            "File",
            [
                ("Add a folder to the Folders panel", ["Ctrl+Shift+O"]),
                ("New folder", ["Ctrl+Shift+N"]),
                ("Search files and folders in all workspace folders", [FIND_FILES_KEY]),
                ("Manage Database", ["Ctrl+Shift+G"]),
                ("Settings", [std.Preferences]),
                ("Quit", ["Ctrl+Q"]),
            ],
        ),
        (
            "Edit",
            [
                ("Undo", [std.Undo]),
                ("Redo", redo),
                ("Cut", [std.Cut]),
                ("Copy", [std.Copy]),
                ("Paste", [std.Paste]),
                ("Paste reverse complement", ["Ctrl+Shift+V"]),
                ("Select all", [std.SelectAll]),
                ("Rename", [Qt.Key.Key_F2]),
                ("Find in this document", [std.Find]),
                ("Find next", ["F3", "Ctrl+G"]),
                ("Find previous", ["Shift+F3"]),
                ("Go to position", ["Ctrl+Alt+G"]),
            ],
        ),
        (
            "Files and folders panel",
            [
                ("Delete the selected files", [DELETE_FILES_KEY, delete_key]),
                ("Refresh the current folder", refresh),
                ("Jump to the filter box (Files or Folders panel focused)", [std.Find]),
            ],
        ),
        (
            "Preview panel",
            [
                ("Save edited text, alignment or annotations", [std.Save]),
                ("Delete the selected annotation features", [delete_key]),
                ("Undo deleting features (Restore)", [std.Undo]),
                ("Grow or shrink the selection edge", ["Shift+Left", "Shift+Right"]),
                ("Clear the selection", ["Esc"]),
                ("Side panel: Display tab", [RAIL_TAB_KEYS[0]]),
                ("Side panel: Annotation tab", [RAIL_TAB_KEYS[1]]),
                ("Side panel: Find tab", [RAIL_TAB_KEYS[2]]),
                ("Side panel: switch between Display and Annotation", [RAIL_FLIP_TAB_KEY]),
            ],
        ),
        (
            "Preview panel: MSA and multi-sequence view",
            [
                ("Select all sequences", [std.SelectAll]),
                ("Delete the selected sequences, region or columns", [delete_key]),
                ("Replace with Gaps - (selected sequences, region or columns; MSA)",
                 [fill_gaps_key()]),
                ("Type a base (A, C, G, T, N…) or a gap to replace the selected MSA region",
                 ["A", Qt.Key.Key_Minus]),
                ("Undo the last alignment edit", [std.Undo]),
                ("Copy the selected sequences or region", [std.Copy]),
                ("Copy without gaps (MSA)", [SEQ_COPY_UNGAPPED_KEY]),
                ("Extract the selected sequences or region to a new file", [SEQ_EXTRACT_KEY]),
                ("Extract without gaps (MSA)", [SEQ_EXTRACT_UNGAPPED_KEY]),
                ("Rename the selected sequence", [Qt.Key.Key_F2]),
                ("Grow or shrink the selected columns", ["Shift+Left", "Shift+Right"]),
                ("Clear the selection", ["Esc"]),
                ("Save the alignment (edits wait for Save)", [std.Save]),
            ],
        ),
        (
            "Genome browser",
            [
                ("Zoom in", [Qt.Key.Key_Plus]),
                ("Zoom out", [Qt.Key.Key_Minus]),
                ("Pan left / right", ["Left", "Right"]),
                ("Scroll tracks up / down", ["Up", "Down"]),
                ("Show the whole sequence", ["Home"]),
                ("Go to the selection", ["S"]),
                ("Clear the selection", ["Esc"]),
            ],
        ),
        (
            "Tree",
            [
                ("Undo tree edit", [std.Undo]),
                ("Redo tree edit", redo),
            ],
        ),
        (
            "Help",
            [
                ("Keyboard shortcuts (this list)", [SHOW_SHORTCUTS_KEY]),
            ],
        ),
    ]


def _shortcuts_html(filter_text: str = "") -> str:
    needle = filter_text.strip().lower()
    parts = [
        "<style>"
        "body { font-weight: normal; }"
        "h3 { margin: 14px 0 4px 0; font-weight: bold; }"
        "td { padding: 3px 8px 3px 0; font-weight: normal; vertical-align: top; }"
        "td.keys { white-space: nowrap; }"
        "span.key { font-weight: bold; }"
        "</style>"
    ]
    shown = 0
    for section, rows in shortcut_sections():
        lines: list[str] = []
        for label, specs in rows:
            keys = [k for k in (key_text(spec) for spec in specs) if k]
            if not keys:
                continue
            if needle and needle not in label.lower() and needle not in section.lower() and not any(
                needle in k.lower() for k in keys
            ):
                continue
            keys_html = " or ".join(
                f"<span class='key'>{html.escape(k)}</span>" for k in keys
            )
            lines.append(
                f"<tr><td class='keys' width='180'>{keys_html}</td>"
                f"<td>{html.escape(label)}</td></tr>"
            )
        if lines:
            shown += len(lines)
            parts.append(f"<h3>{html.escape(section)}</h3><table cellspacing='0'>")
            parts.extend(lines)
            parts.append("</table>")
    if not shown:
        parts.append("<p>No shortcut matches that text.</p>")
    elif not needle:
        parts.append(
            "<p style='color:#666666;'>Keys in the Edit menu act on the panel that has "
            "focus. Del and Backspace delete only in the panel you are working in.</p>"
        )
    return "".join(parts)


class KeyboardShortcutsDialog(QDialog):
    """Help > Keyboard Shortcuts: every shortcut, grouped, with a filter box."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Keyboard Shortcuts")
        self.resize(560, 640)
        layout = QVBoxLayout(self)
        self._filter = QLineEdit(self)
        self._filter.setPlaceholderText("Filter shortcuts…")
        self._filter.setClearButtonEnabled(True)
        layout.addWidget(self._filter)
        self._view = QTextBrowser(self)
        self._view.setOpenLinks(False)
        layout.addWidget(self._view, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        self._filter.textChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self) -> None:
        self._view.setHtml(_shortcuts_html(self._filter.text()))
