"""File > Search Files… (⇧⌘F): search every workspace folder by name.

Results come from the in-memory :class:`~repeatviewer.backends.name_index.NameIndex`
as the user types, so nothing here touches the disk. Choosing a result
(click, Return or "Show in Folders") selects it in the Folders tree and Files
panel. The window stays open, above the main window only (it is a child of it),
until its Close button is clicked.
"""

from __future__ import annotations

import os
import platform
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QPalette,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from repeatviewer.backends.name_index import Hit, NameIndex, SearchResult

IS_MAC = platform.system() == "Darwin"
RESULT_LIMIT = 200
# Above this many indexed names, wait for a short pause in typing before
# searching, so fast typing never queues up searches.
_DEBOUNCE_ABOVE_ITEMS = 250_000
_DEBOUNCE_MS = 60
# Rescan a folder tree when Find opens if its last scan is older than this.
REFRESH_OLDER_THAN_S = 30.0

ROLE_HIT = Qt.ItemDataRole.UserRole + 1


class NameIndexNotifier(QObject):
    """Carries the index's "names changed" call from its thread to the GUI thread."""

    changed = Signal()


def location_text(hit: Hit) -> str:
    """Where the hit lives, starting at its workspace folder ("Root/sub/dir")."""
    parent = hit.path.parent
    try:
        rel = parent.relative_to(hit.root.parent)
    except ValueError:
        return str(parent)
    return str(rel).replace(os.sep, "/")


class FindResultsModel(QAbstractListModel):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._hits: list[Hit] = []

    def set_hits(self, hits: list[Hit]) -> None:
        self.beginResetModel()
        self._hits = list(hits)
        self.endResetModel()

    def hit(self, row: int) -> Hit | None:
        if 0 <= row < len(self._hits):
            return self._hits[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._hits)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        hit = self.hit(index.row()) if index.isValid() else None
        if hit is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return hit.name
        if role == Qt.ItemDataRole.ToolTipRole:
            return str(hit.path)
        if role == ROLE_HIT:
            return hit
        return None


class FindResultDelegate(QStyledItemDelegate):
    """Two lines per result: icon + name (matched letters bold), then where it is."""

    PAD_X = 8
    PAD_Y = 4
    ICON = 16

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: N802
        fm = QFontMetrics(option.font)
        small = QFontMetrics(self._small_font(option.font))
        return QSize(200, self.PAD_Y * 2 + fm.height() + small.height() + 1)

    @staticmethod
    def _small_font(font: QFont) -> QFont:
        small = QFont(font)
        size = font.pointSizeF()
        if size > 0:
            small.setPointSizeF(max(8.0, size - 1.5))
        return small

    def paint(self, painter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        hit: Hit | None = index.data(ROLE_HIT)
        if hit is None:
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        # Background / selection only (we draw the text ourselves).
        opt.text = ""
        opt.icon = QIcon()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        palette = opt.palette
        text_color = palette.color(
            QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        )
        dim = QColor(text_color)
        if not selected:
            dim = palette.color(QPalette.ColorRole.PlaceholderText)
        else:
            dim.setAlpha(200)

        rect = opt.rect
        fm = QFontMetrics(opt.font)
        small_font = self._small_font(opt.font)
        small = QFontMetrics(small_font)
        x = rect.left() + self.PAD_X
        y = rect.top() + self.PAD_Y

        icon = style.standardIcon(
            QStyle.StandardPixmap.SP_DirIcon if hit.is_dir else QStyle.StandardPixmap.SP_FileIcon
        )
        icon_top = y + (fm.height() - self.ICON) // 2
        icon.paint(painter, QRect(x, icon_top, self.ICON, self.ICON))
        x_text = x + self.ICON + 6
        right = rect.right() - self.PAD_X

        painter.save()
        bold = QFont(opt.font)
        bold.setBold(True)
        bold_fm = QFontMetrics(bold)
        # Name, with the matched letters in bold.
        pieces: list[tuple[str, bool]] = []
        pos = 0
        for start, end in hit.spans:
            if start > pos:
                pieces.append((hit.name[pos:start], False))
            pieces.append((hit.name[start:end], True))
            pos = end
        if pos < len(hit.name):
            pieces.append((hit.name[pos:], False))
        painter.setPen(text_color)
        cx = x_text
        baseline = y + fm.ascent()
        for text, is_bold in pieces:
            metrics = bold_fm if is_bold else fm
            width = metrics.horizontalAdvance(text)
            if cx + width > right:
                painter.setFont(bold if is_bold else opt.font)
                text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, right - cx))
                painter.drawText(QPoint(cx, baseline), text)
                break
            painter.setFont(bold if is_bold else opt.font)
            painter.drawText(QPoint(cx, baseline), text)
            cx += width

        # Location line.
        painter.setFont(small_font)
        painter.setPen(dim)
        loc = small.elidedText(
            location_text(hit), Qt.TextElideMode.ElideMiddle, max(0, right - x_text)
        )
        painter.drawText(QPoint(x_text, y + fm.height() + 1 + small.ascent()), loc)
        painter.restore()


class FindFilesDialog(QDialog):
    """The Search Files window (one per main window, reused)."""

    def __init__(
        self,
        index: NameIndex,
        notifier: NameIndexNotifier,
        *,
        reveal: Callable[[Path, bool], None],
        accept_entry: Callable[[Path, bool], bool] | None = None,
        reveal_in_file_manager: Callable[[list[Path]], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("FindFilesDialog")
        self.setWindowTitle("Search Files")
        self.setModal(False)
        self._index = index
        self._reveal = reveal
        self._accept_entry = accept_entry
        self._reveal_in_file_manager = reveal_in_file_manager
        self._last_result: SearchResult | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)

        self._query = QLineEdit()
        self._query.setObjectName("FindFilesQuery")
        self._query.setPlaceholderText("Find files and folders by name")
        self._query.setClearButtonEnabled(True)
        self._query.textChanged.connect(self._schedule_search)
        self._query.installEventFilter(self)
        layout.addWidget(self._query)

        self._model = FindResultsModel(self)
        self._list = QListView()
        self._list.setObjectName("FindFilesResults")
        self._list.setModel(self._model)
        self._list.setItemDelegate(FindResultDelegate(self._list))
        self._list.setUniformItemSizes(True)
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # A click shows the result; arrow keys only move (Return shows).
        self._list.clicked.connect(lambda _i: self.show_current())
        self._list.activated.connect(lambda _i: self.show_current())
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._show_context_menu)
        self._list.selectionModel().currentChanged.connect(
            lambda *_a: self._update_buttons()
        )
        layout.addWidget(self._list, 1)

        self._status = QLabel()
        self._status.setObjectName("FindFilesStatus")
        self._status.setTextFormat(Qt.TextFormat.RichText)
        self._status.setWordWrap(True)
        font = self._status.font()
        font.setBold(False)
        self._status.setFont(font)
        layout.addWidget(self._status)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self._close_btn = QPushButton("Close")
        self._close_btn.setAutoDefault(False)
        self._close_btn.clicked.connect(self.close)
        self._show_btn = QPushButton("Show in Folders")
        self._show_btn.setObjectName("FindFilesShow")
        self._show_btn.setDefault(True)
        self._show_btn.clicked.connect(self.show_current)
        buttons.addWidget(self._close_btn)
        buttons.addWidget(self._show_btn)
        layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.run_search)
        notifier.changed.connect(self._on_index_changed)

        self.resize(560, 460)
        self._update_status()
        self._update_buttons()

    # ----------------------------------------------------------------- public
    def open_find(self, text: str | None = None) -> None:
        """Show (or raise) the window, refresh stale folders, focus the box."""
        self._index.refresh(older_than=REFRESH_OLDER_THAN_S)
        if text is not None:
            self._query.setText(text)
        if not self.isVisible():
            self._place_over_parent()
        self.show()
        self.raise_()
        self.activateWindow()
        self._query.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._query.selectAll()
        self.run_search()

    def query_edit(self) -> QLineEdit:
        return self._query

    def results_view(self) -> QListView:
        return self._list

    def last_result(self) -> SearchResult | None:
        return self._last_result

    def current_hit(self) -> Hit | None:
        index = self._list.currentIndex()
        return self._model.hit(index.row()) if index.isValid() else None

    def show_current(self) -> None:
        hit = self.current_hit()
        if hit is None:
            return
        self._reveal(hit.path, hit.is_dir)
        # Stay open and keep the keyboard here, so the next result is one
        # arrow key + Return away.
        self.raise_()
        self.activateWindow()

    # ---------------------------------------------------------------- search
    def _schedule_search(self) -> None:
        _roots, n_dirs, n_files = self._index.counts()
        delay = _DEBOUNCE_MS if n_dirs + n_files > _DEBOUNCE_ABOVE_ITEMS else 0
        self._timer.start(delay)

    def run_search(self) -> None:
        self._timer.stop()
        query = self._query.text()
        keep = self.current_hit()
        if not query.strip():
            self._last_result = None
            self._model.set_hits([])
        else:
            result = self._index.search(
                query, limit=RESULT_LIMIT, accept=self._accept_entry
            )
            self._last_result = result
            self._model.set_hits(result.hits)
            row = 0
            if keep is not None:
                for i, hit in enumerate(result.hits):
                    if hit.path == keep.path:
                        row = i
                        break
            if result.hits:
                self._list.setCurrentIndex(self._model.index(row))
                self._list.scrollTo(self._model.index(row))
        self._update_status()
        self._update_buttons()

    def _on_index_changed(self) -> None:
        if self.isVisible():
            self.run_search()
        else:
            self._update_status()

    # ---------------------------------------------------------------- status
    def _update_buttons(self) -> None:
        self._show_btn.setEnabled(self.current_hit() is not None)

    def _update_status(self) -> None:
        roots, n_dirs, n_files = self._index.counts()
        scanning = self._index.is_scanning()
        total = n_dirs + n_files
        where = (
            f"<b>{total:,}</b> files and folders in <b>{roots}</b> "
            f"workspace folder{'s' if roots != 1 else ''}"
        )
        if not self._index.roots():
            self._status.setText(
                "No folders yet: add one with <b>File &gt; Add Folder…</b>."
            )
            return
        result = self._last_result
        if result is None:
            text = f"Searching {where}."
            if scanning:
                text = f"Reading folder names… {where} so far."
            else:
                text += (
                    " Several words must all appear; <b>folder/name</b> looks "
                    "inside matching folders."
                )
            self._status.setText(text)
            return
        count = len(result.hits)
        if count == 0:
            head = "No matches"
        else:
            plus = "+" if result.more else ""
            head = f"<b>{count:,}{plus}</b> match{'es' if count != 1 or plus else ''}"
        tail = f" in {where} · {result.seconds * 1000:.0f} ms"
        if scanning:
            tail += " · still reading folder names…"
        self._status.setText(head + tail)

    # ----------------------------------------------------------------- events
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._query and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (
                Qt.Key.Key_Down,
                Qt.Key.Key_Up,
                Qt.Key.Key_PageDown,
                Qt.Key.Key_PageUp,
            ):
                self._move_current(key)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self._timer.isActive():
                    self.run_search()
                self.show_current()
                return True
        return super().eventFilter(obj, event)

    def _move_current(self, key) -> None:
        rows = self._model.rowCount()
        if rows <= 0:
            return
        row = self._list.currentIndex().row()
        page = max(1, self._list.viewport().height() // max(1, self._list.sizeHintForRow(0)))
        step = {
            Qt.Key.Key_Down: 1,
            Qt.Key.Key_Up: -1,
            Qt.Key.Key_PageDown: page,
            Qt.Key.Key_PageUp: -page,
        }[key]
        row = 0 if row < 0 else max(0, min(rows - 1, row + step))
        index = self._model.index(row)
        self._list.setCurrentIndex(index)
        self._list.scrollTo(index)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # Only the Close button closes the window (Esc does nothing).
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            return
        super().keyPressEvent(event)

    def reject(self) -> None:  # noqa: D401 - Qt API
        """Ignore Esc-style rejects; the Close button calls close()."""

    def _place_over_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        geo = parent.frameGeometry()
        x = geo.center().x() - self.width() // 2
        y = geo.top() + max(60, geo.height() // 6)
        self.move(max(geo.left(), x), y)

    # ------------------------------------------------------------ context menu
    def _show_context_menu(self, pos: QPoint) -> None:
        index = self._list.indexAt(pos)
        hit = self._model.hit(index.row()) if index.isValid() else None
        if hit is None:
            return
        self._list.setCurrentIndex(index)
        menu = QMenu(self)
        show = QAction("Show in Folders", menu)
        show.triggered.connect(self.show_current)
        menu.addAction(show)
        if self._reveal_in_file_manager is not None:
            label = "Show in Finder" if IS_MAC else "Show in File Manager"
            reveal = QAction(label, menu)
            reveal.triggered.connect(lambda: self._reveal_in_file_manager([hit.path]))
            menu.addAction(reveal)
        copy = QAction("Copy Path", menu)
        copy.triggered.connect(lambda: QGuiApplication.clipboard().setText(str(hit.path)))
        menu.addAction(copy)
        menu.exec(self._list.viewport().mapToGlobal(pos))
