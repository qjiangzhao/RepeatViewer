"""Spot a folder that is already shown in the Folders panel before adding it.

A folder picked with Add Folder… (or dropped on the panel) can already be in
the panel: as the same top-level folder, as a subfolder inside one, or as the
parent of folders that are already listed. ``find_folder_overlap`` decides
which (pure, no Qt) and the ``ask_*`` helpers show the matching message.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QWidget


@dataclass
class FolderOverlap:
    exact: bool = False
    # Top-level folder that already contains the new folder (deepest match).
    inside: Path | None = None
    # Top-level folders that sit inside the new folder.
    children: list[Path] = field(default_factory=list)


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def find_folder_overlap(folder: Path, roots: list[Path]) -> FolderOverlap:
    """Compare ``folder`` with the top-level folders already in the panel."""
    result = FolderOverlap()
    for root in roots:
        if root == folder:
            result.exact = True
        elif _is_within(folder, root):
            if result.inside is None or len(root.parts) > len(result.inside.parts):
                result.inside = root
        elif _is_within(root, folder):
            result.children.append(root)
    return result


def _box(parent: QWidget | None, title: str, body: str) -> QMessageBox:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Information)
    box.setWindowTitle(title)
    # macOS draws QMessageBox main text bold; use rich text at normal weight
    # and bold only the key parts.
    box.setTextFormat(Qt.TextFormat.RichText)
    box.setText(f"<div style='font-weight:normal'>{body}</div>")
    return box


TITLE = "Folder already in the panel"


def tell_already_listed(parent: QWidget | None, folder: Path) -> None:
    box = _box(
        parent,
        TITLE,
        f"<p>“{html.escape(folder.name)}” is <b>already in the Folders panel</b>.</p>"
        "<p>It is now selected.</p>",
    )
    box.addButton(QMessageBox.StandardButton.Ok)
    box.exec()


def ask_inside_existing(parent: QWidget | None, folder: Path, root: Path) -> str:
    """Folder is a subfolder of a listed folder. Returns 'show', 'add' or 'cancel'."""
    try:
        rel = folder.relative_to(root.parent)
    except ValueError:
        rel = folder
    box = _box(
        parent,
        TITLE,
        f"<p>“{html.escape(folder.name)}” is <b>already in the Folders panel</b>, "
        f"inside <b>{html.escape(root.name)}</b>:</p>"
        f"<p>{html.escape(str(rel))}</p>"
        "<p>Show it there, or add it again as a separate top-level folder?</p>",
    )
    show_btn = box.addButton("Show it", QMessageBox.ButtonRole.AcceptRole)
    add_btn = box.addButton("Add as separate folder", QMessageBox.ButtonRole.ActionRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(show_btn)
    box.exec()
    clicked = box.clickedButton()
    if clicked is show_btn:
        return "show"
    if clicked is add_btn:
        return "add"
    return "cancel"


def ask_contains_existing(
    parent: QWidget | None, folder: Path, children: list[Path]
) -> str:
    """Folder contains listed folders. Returns 'replace', 'keep' or 'cancel'."""
    names = sorted(child.name for child in children)
    shown = names[:8]
    items = "<br>".join(f"• {html.escape(name)}" for name in shown)
    if len(names) > len(shown):
        items += f"<br>… and {len(names) - len(shown)} more"
    one = len(children) == 1
    box = _box(
        parent,
        TITLE,
        f"<p>“{html.escape(folder.name)}” contains "
        f"<b>{'a folder' if one else f'{len(children)} folders'} already in the "
        "Folders panel</b>:</p>"
        f"<p>{items}</p>"
        f"<p>Add “{html.escape(folder.name)}” and remove "
        f"{'that entry' if one else 'those entries'} from the top level? "
        "They stay reachable inside it; nothing is deleted on disk.</p>",
    )
    replace_btn = box.addButton(
        "Add and remove duplicates", QMessageBox.ButtonRole.AcceptRole
    )
    keep_btn = box.addButton("Add and keep both", QMessageBox.ButtonRole.ActionRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(replace_btn)
    box.exec()
    clicked = box.clickedButton()
    if clicked is replace_btn:
        return "replace"
    if clicked is keep_btn:
        return "keep"
    return "cancel"
