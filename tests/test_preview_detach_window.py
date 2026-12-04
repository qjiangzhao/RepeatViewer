"""Duplicate / Detach / Split icon buttons left of the Preview Actions button."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDockWidget, QMainWindow, QVBoxLayout, QWidget

from repeatviewer.widgets.preview_controls import (
    AnnotationZoomBar,
    PreviewZoomBar,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _spin(app) -> None:
    for _ in range(3):
        app.processEvents()


def test_window_items_left_the_actions_menu(app) -> None:
    for bar in (PreviewZoomBar(), AnnotationZoomBar()):
        texts = [a.text() for a in bar._actions_menu.actions()]
        for name in ("Duplicate window", "Detach window", "Split window"):
            assert name not in texts


def test_detach_and_put_back(app) -> None:
    main = QMainWindow()
    main.setCentralWidget(QWidget())
    dock = QDockWidget("Preview", main)
    dock.setFeatures(
        QDockWidget.DockWidgetFeature.DockWidgetFloatable
        | QDockWidget.DockWidgetFeature.DockWidgetMovable
    )
    host = QWidget()
    layout = QVBoxLayout(host)
    bars = (PreviewZoomBar(), AnnotationZoomBar())
    for bar in bars:
        layout.addWidget(bar)
    bars[1].set_force_actions_in_overview(True)
    bars[1].set_overview_mode(True)
    dock.setWidget(host)
    main.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    main.show()
    _spin(app)
    for bar in bars:
        btn = bar._window_buttons.detach_button
        assert btn.isVisible() and btn.glyph() == "detach"
        btn.click()
        _spin(app)
        assert dock.isFloating()
        assert btn.glyph() == "dock_back"
        btn.click()
        _spin(app)
        assert not dock.isFloating()
        assert btn.glyph() == "detach"
        assert main.dockWidgetArea(dock) == Qt.DockWidgetArea.RightDockWidgetArea
    main.close()


def test_buttons_emit_and_split_checked(app) -> None:
    bar = PreviewZoomBar()
    seen = []
    bar.duplicate_window_requested.connect(lambda: seen.append("dup"))
    bar.split_window_requested.connect(lambda: seen.append("split"))
    bar._window_buttons.duplicate_button.click()
    bar._window_buttons.split_button.click()
    assert seen == ["dup", "split"]
    bar.set_split_checked(False)
    assert not bar._split_action.isChecked()


def test_hidden_with_actions_and_outside_dock(app) -> None:
    bar = PreviewZoomBar()
    bar.show()
    _spin(app)
    assert not bar._window_buttons.detach_button.isVisible()
    bar.set_actions_visible(False)
    assert not bar._window_buttons.isVisible()
    bar.close()
