"""Actions → Detach window / Put back in main window on the Preview dock."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDockWidget, QMainWindow, QVBoxLayout, QWidget

from repeatviewer.widgets.preview_controls import (
    DETACH_WINDOW_TEXT,
    DOCK_BACK_WINDOW_TEXT,
    AnnotationZoomBar,
    PreviewZoomBar,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _spin(app) -> None:
    for _ in range(3):
        app.processEvents()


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
    dock.setWidget(host)
    main.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    main.show()
    _spin(app)
    for bar in bars:
        action = bar._detach_action
        bar._actions_menu.aboutToShow.emit()
        assert action.isVisible() and action.text() == DETACH_WINDOW_TEXT
        action.trigger()
        _spin(app)
        assert dock.isFloating()
        bar._actions_menu.aboutToShow.emit()
        assert action.text() == DOCK_BACK_WINDOW_TEXT
        action.trigger()
        _spin(app)
        assert not dock.isFloating()
        assert main.dockWidgetArea(dock) == Qt.DockWidgetArea.RightDockWidgetArea
    main.close()


def test_hidden_outside_dock(app) -> None:
    bar = PreviewZoomBar()
    bar._actions_menu.aboutToShow.emit()
    assert not bar._detach_action.isVisible()
