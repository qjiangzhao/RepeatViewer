"""Show the Files-panel selection under every "Use selected …" Inputs radio.

Tool windows (BLAST, Align, Dotplot, TE-Aid, Tree, Mapping, Samtools, Extract
from Annotation, …) offer an Inputs choice "Use selected sequences" / "Use
selected files". This module adds one shared, muted list under that radio
naming what is selected right now:

* up to three names, one per line; a long name is shortened in the middle
  (``Qt.ElideMiddle``) so its start and its extension stay readable;
* with more than three, a final line ``… and N more``;
* ``No selection`` when nothing is selected.

Wiring:

* Decorate a dialog class with :func:`with_selected_inputs_labels` (or call
  :func:`install_selected_inputs_labels` at the end of ``__init__``). Every
  ``QRadioButton`` whose text starts with "Use selected" gets a list under it.
* The main window registers where the names come from with
  :func:`set_selection_provider` and calls :func:`notify_selection_changed`
  whenever the Files-panel selection changes, so open windows update live.
* A window that runs on a fixed file (e.g. MSA Clean opened from an MSA
  Overview) calls :func:`set_fixed_selected_inputs`.

All imports are module level on purpose (Python 3.15 ``lazy_import`` proxies).
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from weakref import WeakSet

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QBoxLayout,
    QFormLayout,
    QGridLayout,
    QLabel,
    QLayout,
    QRadioButton,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)

MAX_SHOWN_NAMES = 3
NO_SELECTION_TEXT = "No selection"
_RADIO_PREFIX = "use selected"
_FIXED_ATTR = "_repeatviewer_fixed_selected_inputs"
_INSTALLED_ATTR = "_repeatviewer_selected_inputs_labels"

NamesProvider = Callable[[], Sequence[object]]


def _display_name(item: object) -> str:
    if isinstance(item, Path):
        return item.name or str(item)
    text = str(item)
    try:
        name = Path(text).name
    except (TypeError, ValueError):
        name = ""
    return name or text


def summarize_selected_names(
    names: Iterable[object], max_shown: int = MAX_SHOWN_NAMES
) -> tuple[list[str], int]:
    """Return ``(names to show, how many more)`` for a selection."""
    all_names = [_display_name(n) for n in names]
    shown = all_names[: max(0, max_shown)]
    return shown, len(all_names) - len(shown)


def more_line_text(extra: int) -> str:
    return f"… and {extra} more"


# --------------------------------------------------------------------------- #
# Selection source (registered by the main window)
# --------------------------------------------------------------------------- #


class _SelectionHub(QObject):
    changed = Signal()


_hub: _SelectionHub | None = None
_provider: NamesProvider | None = None


def _selection_hub() -> _SelectionHub:
    global _hub
    if _hub is None:
        _hub = _SelectionHub()
    return _hub


def set_selection_provider(provider: NamesProvider | None) -> None:
    """Register the callable that returns the current selection (paths or names)."""
    global _provider
    _provider = provider
    notify_selection_changed()


def notify_selection_changed() -> None:
    """Tell every open "Use selected" list to re-read the selection."""
    _selection_hub().changed.emit()


def current_selection() -> list[object]:
    if _provider is None:
        return []
    try:
        return list(_provider() or [])
    except Exception:
        return []


# --------------------------------------------------------------------------- #
# Widget
# --------------------------------------------------------------------------- #


class _ElidedLine(QLabel):
    """One name; elided in the middle to the width it is given."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(40)

    def full_text(self) -> str:
        return self._full

    def set_full_text(self, text: str) -> None:
        self._full = text
        self._update_elided()

    def sizeHint(self):  # noqa: N802
        hint = super().sizeHint()
        hint.setWidth(min(self.fontMetrics().horizontalAdvance(self._full) + 4, 360))
        return hint

    def minimumSizeHint(self):  # noqa: N802
        hint = super().minimumSizeHint()
        hint.setWidth(40)
        return hint

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_elided()

    def _update_elided(self) -> None:
        width = max(self.width(), 10)
        elided = self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideMiddle, width
        )
        if elided != self.text():
            self.setText(elided)


class SelectedInputsLabel(QWidget):
    """Muted list of selected names shown under a "Use selected …" radio."""

    def __init__(
        self,
        radio: QRadioButton | None = None,
        owner: QWidget | None = None,
        parent: QWidget | None = None,
        *,
        max_shown: int = MAX_SHOWN_NAMES,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SelectedInputsLabel")
        self._radio = radio
        self._owner = owner
        self._max_shown = max_shown
        self._names: list[str] = []
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        indent = _radio_text_indent(radio) if radio is not None else 0
        layout.setContentsMargins(indent, 0, 0, 2)
        layout.setSpacing(0)
        self._lines: list[_ElidedLine] = []
        for _ in range(max_shown + 1):
            line = _ElidedLine(self)
            _apply_muted(line)
            layout.addWidget(line)
            self._lines.append(line)

        if radio is not None:
            radio.toggled.connect(self._sync_with_radio)
            radio.installEventFilter(self)
        _selection_hub().changed.connect(self.refresh)
        self.refresh()
        self._sync_with_radio()

    # -- public ---------------------------------------------------------- #

    def set_names(self, names: Iterable[object]) -> None:
        names = list(names)
        shown, extra = summarize_selected_names(names, self._max_shown)
        texts = list(shown) if shown else [NO_SELECTION_TEXT]
        if extra > 0:
            texts.append(more_line_text(extra))
        old_height = self.sizeHint().height()
        was_shown = self.isVisible()
        window_height = self.window().height()
        for i, line in enumerate(self._lines):
            if i < len(texts):
                line.set_full_text(texts[i])
                line.setVisible(True)
            else:
                line.set_full_text("")
                line.setVisible(False)
        self._names = texts
        self._update_tooltip(names)
        if was_shown:
            self.updateGeometry()
            delta = self.sizeHint().height() - old_height
            if delta:
                _grow_window_by(self, delta, window_height)

    def displayed_lines(self) -> list[str]:
        """Full (un-elided) text of every visible line, for tests."""
        return list(self._names)

    def refresh(self) -> None:
        self.set_names(self._source_names())

    # -- internals ------------------------------------------------------- #

    def _source_names(self) -> list[object]:
        owner = self._owner
        fixed = getattr(owner, _FIXED_ATTR, None) if owner is not None else None
        if fixed is not None:
            return list(fixed)
        return current_selection()

    def _update_tooltip(self, names: list[object]) -> None:
        if not names:
            self.setToolTip("Nothing is selected in the Files panel.")
            return
        full = [_display_name(n) for n in names]
        if len(full) > 25:
            full = full[:25] + [more_line_text(len(names) - 25)]
        self.setToolTip("\n".join(full))

    def _sync_with_radio(self, *_args) -> None:
        radio = self._radio
        if radio is None:
            return
        self.setEnabled(radio.isChecked() and radio.isEnabled())

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._radio:
            kind = event.type()
            if kind in (QEvent.Type.Show, QEvent.Type.Hide):
                # Follow the radio when a dialog hides its Inputs section.
                self.setVisible(not _explicitly_hidden(obj))
            elif kind == QEvent.Type.EnabledChange:
                self._sync_with_radio()
        return False


_QT_MAX = 16777215


def _grow_window_by(widget: QWidget, delta: int, start_height: int) -> None:
    """Make room for ``delta`` more (or fewer) pixels in an open window.

    Many tool windows pin their tab heights to the measured content, so a list
    that grows from one to four lines would be squeezed. Shift every pinned
    height between the list and its window by ``delta``, then resize the window.
    """
    window = widget.window()
    w = widget.parentWidget()
    while w is not None and w is not window:
        min_h, max_h = w.minimumHeight(), w.maximumHeight()
        if max_h < _QT_MAX:
            if min_h == max_h:
                w.setFixedHeight(max(0, max_h + delta))
            else:
                w.setMaximumHeight(max(min_h, max_h + delta))
        w.updateGeometry()
        w = w.parentWidget()
    if window is None or window is widget:
        return
    if window.maximumHeight() < _QT_MAX:
        window.setMaximumHeight(max(window.minimumHeight(), window.maximumHeight() + delta))
    lay = window.layout()
    if lay is not None:
        lay.activate()
    target = max(window.minimumSizeHint().height(), start_height + delta)
    window.resize(window.width(), target)


def _explicitly_hidden(widget: QWidget) -> bool:
    return widget.isHidden() and widget.testAttribute(
        Qt.WidgetAttribute.WA_WState_ExplicitShowHide
    )


def _apply_muted(label: QLabel) -> None:
    pal = label.palette()
    muted = pal.color(QPalette.ColorGroup.Active, QPalette.ColorRole.PlaceholderText)
    if not muted.isValid() or muted.alpha() == 0:
        muted = pal.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText)
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        pal.setColor(group, QPalette.ColorRole.WindowText, muted)
    faded = muted.lighter(130)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, faded)
    label.setPalette(pal)
    font = label.font()
    if font.pointSizeF() > 0:
        font.setPointSizeF(max(font.pointSizeF() - 1.0, 9.0))
    label.setFont(font)


def _radio_text_indent(radio: QRadioButton) -> int:
    """Left offset so the names line up with the radio's text, not its dot."""
    style = radio.style()
    indicator = style.pixelMetric(QStyle.PixelMetric.PM_ExclusiveIndicatorWidth, None, radio)
    spacing = style.pixelMetric(QStyle.PixelMetric.PM_RadioButtonLabelSpacing, None, radio)
    return max(0, indicator + spacing)


# --------------------------------------------------------------------------- #
# Installing under radios
# --------------------------------------------------------------------------- #


def _layout_containing(layout: QLayout | None, widget: QWidget) -> QLayout | None:
    if layout is None:
        return None
    if layout.indexOf(widget) >= 0:
        return layout
    for i in range(layout.count()):
        item = layout.itemAt(i)
        child = item.layout() if item is not None else None
        if child is not None:
            found = _layout_containing(child, widget)
            if found is not None:
                return found
    return None


def _is_horizontal(layout: QLayout) -> bool:
    if isinstance(layout, QBoxLayout):
        return layout.direction() in (
            QBoxLayout.Direction.LeftToRight,
            QBoxLayout.Direction.RightToLeft,
        )
    return False


def _insert_below(anchor_radio: QRadioButton, label: SelectedInputsLabel) -> bool:
    """Insert ``label`` directly under ``anchor_radio`` (or its row wrapper)."""
    widget: QWidget = anchor_radio
    while True:
        parent = widget.parentWidget()
        if parent is None:
            return False
        layout = _layout_containing(parent.layout(), widget)
        if layout is None:
            return False
        if _is_horizontal(layout):
            # Radio sits in a row (e.g. radio + "?"): put the list under the row.
            widget = parent
            continue
        label.setParent(parent)
        if isinstance(layout, QBoxLayout):
            layout.insertWidget(layout.indexOf(widget) + 1, label)
            return True
        if isinstance(layout, QFormLayout):
            row, role = layout.getWidgetPosition(widget)
            if row < 0:
                return False
            if role == QFormLayout.ItemRole.SpanningRole:
                layout.insertRow(row + 1, label)
            else:
                layout.insertRow(row + 1, QLabel("", parent), label)
            return True
        if isinstance(layout, QGridLayout):
            idx = layout.indexOf(widget)
            r, c, _rs, cs = layout.getItemPosition(idx)
            # Only safe when the cell below is free.
            if layout.itemAtPosition(r + 1, c) is None:
                layout.addWidget(label, r + 1, c, 1, cs)
                return True
            return False
        return False


def _invalidate_ancestors(widget: QWidget, root: QWidget) -> None:
    """Drop cached size hints up to ``root`` now, not at the next event loop.

    Tool windows measure their tabs right after construction
    (``prepare_for_show``); stale hints would leave no room for the list.
    """
    w: QWidget | None = widget
    while w is not None:
        lay = w.layout()
        if lay is not None:
            lay.invalidate()
        w.updateGeometry()
        if w is root:
            break
        w = w.parentWidget()


def is_use_selected_radio(widget: QWidget) -> bool:
    return isinstance(widget, QRadioButton) and (
        widget.text().replace("&", "").strip().lower().startswith(_RADIO_PREFIX)
    )


def install_selected_inputs_labels(root: QWidget) -> list[SelectedInputsLabel]:
    """Add a selected-names list under every "Use selected …" radio in ``root``.

    Safe to call more than once: radios that already have a list are skipped.
    """
    installed: WeakSet = getattr(root, _INSTALLED_ATTR, None) or WeakSet()
    done_radios = {id(lbl._radio) for lbl in installed}
    added: list[SelectedInputsLabel] = []
    for radio in root.findChildren(QRadioButton):
        if not is_use_selected_radio(radio) or id(radio) in done_radios:
            continue
        label = SelectedInputsLabel(radio, owner=root)
        if _insert_below(radio, label):
            # Reparenting leaves the list hidden, so layouts would size the
            # window without it; show it now (it appears with the window).
            label.setVisible(not _explicitly_hidden(radio))
            _invalidate_ancestors(label, root)
            installed.add(label)
            added.append(label)
        else:
            label.deleteLater()
    setattr(root, _INSTALLED_ATTR, installed)
    return added


def selected_inputs_labels(root: QWidget) -> list[SelectedInputsLabel]:
    return list(root.findChildren(SelectedInputsLabel))


def set_fixed_selected_inputs(root: QWidget, items: Sequence[object] | None) -> None:
    """Show ``items`` instead of the Files-panel selection (``None`` = follow it)."""
    setattr(root, _FIXED_ATTR, None if items is None else list(items))
    for label in selected_inputs_labels(root):
        label.refresh()


def with_selected_inputs_labels(cls):
    """Class decorator: install the lists after the dialog's ``__init__``."""
    original_init = cls.__init__

    @functools.wraps(original_init)
    def __init__(self, *args, **kwargs):  # noqa: N807
        original_init(self, *args, **kwargs)
        install_selected_inputs_labels(self)

    cls.__init__ = __init__
    return cls
