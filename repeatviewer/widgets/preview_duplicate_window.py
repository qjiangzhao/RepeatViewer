"""Standalone floating window that copies the current FASTA Preview."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Slot
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from repeatviewer.ui.window_geometry import ensure_widget_on_screen
from repeatviewer.widgets.preview_controls import (
    AnnotationZoomBar,
    PreviewHeaderBar,
    PreviewZoomBar,
)
from repeatviewer.widgets.preview_tabs import FilePreviewPage, PreviewTabWidget
from repeatviewer.widgets.task_progress import TaskProgressPanel


class PreviewDuplicateWindow(QWidget):
    """Independent Preview window; file-list clicks in the main app do not change it.

    A normal window parented to the main window so it closes with the app; the
    main window raises it again when RepeatViewer is activated
    (``_raise_preview_duplicate_windows``).
    """

    # A normal window, not Qt.Tool: on macOS Tool windows are utility panels
    # with smaller close/minimize/zoom buttons than the main window.
    _WINDOW_FLAGS = (
        Qt.WindowType.Window
        | Qt.WindowType.CustomizeWindowHint
        | Qt.WindowType.WindowTitleHint
        | Qt.WindowType.WindowSystemMenuHint
        | Qt.WindowType.WindowMinMaxButtonsHint
        | Qt.WindowType.WindowCloseButtonHint
    )

    def __init__(
        self,
        source: FilePreviewPage,
        *,
        source_tabs: PreviewTabWidget,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, self._WINDOW_FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        # Keep the tool window visible with the main app on macOS.
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)
        self.setWindowTitle(f"Preview — {source.path.name}")
        # Allow shrinking; toolbar overflow hides controls when narrow.
        self.setMinimumSize(320, 240)
        self.resize(max(640, source.width()), max(420, source.height()))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetNoConstraint)

        self._zoom_bar = PreviewZoomBar()
        self._annotation_zoom_bar = AnnotationZoomBar()
        # Duplicate windows are sticky copies — no Actions / Duplicate again.
        self._zoom_bar.set_actions_visible(False)
        self._annotation_zoom_bar.set_actions_visible(False)
        try:
            self._zoom_bar.set_values(
                source_tabs._zoom_bar.current_zoom_percent(),
                source_tabs._zoom_bar.current_fit_mode(),
            )
        except Exception:
            pass

        # Title strip for Text font size only. Overview mounts AnnotationZoomBar
        # in its own toolbar (Select/Fit/…); keep this host collapsed then so it
        # does not leave a blank gray band above the tabs.
        self._zoom_host = QWidget(self)
        self._zoom_host.setObjectName("PreviewFloatingZoomHost")
        self._zoom_host.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        zoom_layout = QHBoxLayout(self._zoom_host)
        zoom_layout.setContentsMargins(6, 0, 6, 0)
        zoom_layout.setSpacing(6)
        zoom_layout.addStretch(1)
        zoom_layout.addWidget(self._zoom_bar)
        self._collapse_zoom_host()

        self._header = PreviewHeaderBar(
            self._zoom_bar,
            self,
            annotation_zoom_bar=self._annotation_zoom_bar,
        )
        self._tabs = PreviewTabWidget(
            zoom_bar=self._zoom_bar,
            header_bar=self._header,
            annotation_zoom_bar=self._annotation_zoom_bar,
        )
        self._tabs.setObjectName("PreviewDuplicateTabs")
        # Hide open-file tab strip — this window is a single sticky preview.
        self._tabs.tabBar().hide()
        self._tabs.currentChanged.connect(lambda _i: self._sync_title_zoom_host())
        self._header.fasta_tab_changed.connect(lambda _i: self._sync_title_zoom_host())

        layout.addWidget(self._zoom_host)
        layout.addWidget(self._header)
        layout.addWidget(self._tabs, stretch=1)

        # Local status strip: Overview/Annotation jobs must show progress here when
        # this window is on another screen (MainWindow's bar is not visible there).
        self._job_running = False
        self._job_work_steps = 1
        self._status_bar = QStatusBar(self)
        self._status_bar.setSizeGripEnabled(False)
        self._status_bar.setFixedHeight(26)
        self._task_progress = TaskProgressPanel()
        # No stretch — same as MainWindow: keep label+bar packed next to Stop.
        # stretch=1 expands the panel across the status strip and leaves the bar
        # floating in the middle.
        self._status_bar.addPermanentWidget(self._task_progress)
        self._stop_btn = QPushButton("Stop")
        self._stop_btn.setToolTip("Stop the currently running job")
        self._stop_btn.setMaximumHeight(22)
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._stop_current_job)
        self._status_bar.addPermanentWidget(self._stop_btn)
        self._status_bar.hide()
        layout.addWidget(self._status_bar)

        # Keep a weak snapshot of source overview features so the duplicate can
        # mirror in-memory annotations if disk sidecars are empty.
        self._source_overview_features = self._snapshot_source_features(source)

        fasta_tab = source.current_fasta_tab_index()
        self._tabs.open_file(source.path, replace=True)
        # After open_file's own deferred tab open, bind chrome + load features.
        QTimer.singleShot(0, lambda idx=fasta_tab: self._finish_open(idx))
        # Second pass catches races where the first run bound before Overview
        # finished constructing its toolbar slot.
        QTimer.singleShot(50, lambda idx=fasta_tab: self._finish_open(idx))

        ensure_widget_on_screen(self)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(320, 240)

    def confirm_close(self) -> bool:
        """Unsaved edits made in this window: Save / Don't Save / Cancel."""
        try:
            return self._tabs.confirm_close_pages(self._tabs.unsaved_pages())
        except RuntimeError:
            return True

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if not self.confirm_close():
            event.ignore()
            return
        super().closeEvent(event)

    @staticmethod
    def _snapshot_source_features(source: FilePreviewPage) -> dict | None:
        overview = getattr(source, "_annotation_overview", None)
        if overview is None:
            return None
        features = getattr(overview, "_features", None)
        if not isinstance(features, dict) or not any(features.values()):
            return None
        try:
            from repeatviewer.widgets.multi_sequence_overview import (
                _clone_features_by_id,
            )

            return _clone_features_by_id(features)
        except Exception:
            return {rid: list(feats or []) for rid, feats in features.items()}

    def _collapse_zoom_host(self) -> None:
        self._zoom_host.hide()
        self._zoom_host.setFixedHeight(0)
        self._zoom_bar.hide()

    def _expand_zoom_host(self) -> None:
        self._zoom_host.setFixedHeight(22)
        self._zoom_host.show()
        self._zoom_bar.show()

    def _finish_open(self, fasta_tab: int) -> None:
        """Apply source tab, bind Overview chrome, and hide empty title strip."""
        page = self._tabs.currentWidget()
        if not isinstance(page, FilePreviewPage):
            self._sync_title_zoom_host()
            return
        if fasta_tab >= 0:
            # Force Overview/Annotation content even if the stack is already there
            # (set_fasta_tab_index no-ops when the index is unchanged).
            if fasta_tab == 1 or page.is_annotation_preview_active():
                page._open_annotation_tab()
            if page._fasta_stack.currentIndex() != fasta_tab:
                page.set_fasta_tab_index(fasta_tab)
        # Re-bind zoom bar after the page is visible so Select/Fit/Cons appear.
        if page.is_multi_fasta_preview() and page.is_annotation_preview_active():
            overview = getattr(page, "_annotation_overview", None)
            if overview is not None:
                overview.bind_annotation_zoom_bar(self._annotation_zoom_bar)
            page._ensure_annotation_data_loaded(
                progress_detail="Loading annotations…"
            )
            self._apply_source_features_if_needed(page)
        elif (
            page.is_single_record_fasta_preview()
            and page.is_annotation_preview_active()
        ):
            panel = getattr(page, "_annotation_panel", None)
            if panel is not None:
                panel.bind_annotation_zoom_bar(self._annotation_zoom_bar)
            page._ensure_annotation_data_loaded(
                progress_detail="Loading annotations…"
            )
        self._tabs._sync_zoom_bar_enabled()
        # Keep header controls host collapsed — Overview owns the map toolbar.
        if hasattr(self._header, "annotation_controls_host"):
            self._header.annotation_controls_host().hide()
            if hasattr(self._header, "_update_header_height"):
                self._header._update_header_height()
        self._sync_title_zoom_host()

    def _apply_source_features_if_needed(self, page: FilePreviewPage) -> None:
        """If disk reload found no features, copy the source Overview's tracks."""
        snapshot = self._source_overview_features
        if not snapshot:
            return
        overview = getattr(page, "_annotation_overview", None)
        if overview is None:
            return
        current = getattr(overview, "_features", None) or {}
        if any(current.values()):
            return
        overview._features = {
            rid: list(feats or []) for rid, feats in snapshot.items()
        }
        bars = getattr(overview, "_bars", None)
        if bars is not None and hasattr(bars, "set_features_in_place"):
            bars.set_features_in_place(snapshot)

    def _sync_title_zoom_host(self) -> None:
        """Show title zoom only for Text; Overview owns its toolbar below the tabs."""
        page = self._tabs.currentWidget()
        if not isinstance(page, FilePreviewPage):
            self._collapse_zoom_host()
            return
        if page.is_annotation_preview_active() or page.is_dotplot_preview_active():
            # Annotation/Overview chrome lives in the map toolbar, not here.
            self._collapse_zoom_host()
            return
        self._expand_zoom_host()
        if hasattr(self._zoom_bar, "set_chrome_mode"):
            self._zoom_bar.set_chrome_mode("text")

    @staticmethod
    def _running_job_title(job_title: str) -> str:
        title = str(job_title or "job").strip() or "job"
        if title.lower().startswith("running "):
            return title if title.endswith("…") else f"{title}…"
        return f"Running {title}…"

    @staticmethod
    def _parse_progress_filename(label: str) -> str:
        if ": " in label:
            part = label.split(": ", 1)[1]
        elif label.lower().startswith("aligning "):
            part = label[9:]
        else:
            return ""
        part = part.removesuffix("…").strip()
        if not part or part.lower() in {"finished", "alignment finished."}:
            return ""
        return part

    def _show_job_progress(self, job_title: str, total_steps: int) -> None:
        """Match MainWindow's job-progress API for Overview batch jobs."""
        self._job_running = True
        self._job_work_steps = max(1, int(total_steps))
        self._status_bar.show()
        if self._task_progress is not None:
            self._task_progress.start(
                self._running_job_title(job_title),
                self._job_work_steps + 1,
            )
        if self._stop_btn is not None:
            self._stop_btn.setEnabled(True)

    @Slot(int, str)
    def _on_job_progress(self, value: int, label: str) -> None:
        if self._task_progress is None:
            return
        work = getattr(self, "_job_work_steps", self._task_progress._total)
        capped = min(max(0, int(value)), max(0, int(work)))
        detail = self._parse_progress_filename(label)
        if not detail and label:
            detail = label.split(": ", 1)[-1].strip() if ": " in label else label
            detail = detail.removesuffix("…").strip()
        self._task_progress.update(capped, detail)

    def _hide_job_progress(self) -> None:
        self._job_running = False
        if self._task_progress is not None:
            self._task_progress.reset()
        if self._stop_btn is not None:
            self._stop_btn.setEnabled(False)
        self._status_bar.hide()

    def _stop_current_job(self) -> None:
        """Cancel Overview annotation jobs running in this duplicate window."""
        from repeatviewer.widgets.multi_sequence_overview import (
            MultiSequenceOverviewPanel,
        )
        from repeatviewer.widgets.sequence_map_viewer import SequenceMapPanel

        for panel in self.findChildren(SequenceMapPanel):
            if (
                panel.cancel_auto_annotation()
                or panel.cancel_similarity_annotation()
                or panel.cancel_transfer_annotation()
            ):
                if self._stop_btn is not None:
                    self._stop_btn.setEnabled(False)
                return

        for panel in self.findChildren(MultiSequenceOverviewPanel):
            if panel.cancel_auto_annotation() or panel.cancel_similarity_annotation():
                if self._stop_btn is not None:
                    self._stop_btn.setEnabled(False)
                return

        if self._stop_btn is not None:
            self._stop_btn.setEnabled(False)
