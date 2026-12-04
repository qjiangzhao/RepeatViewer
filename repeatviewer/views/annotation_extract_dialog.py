"""Sequence > Extract Sequences (GFF/GTF/BED/BLAST), BLAST-style window.

Inputs are GFF3 / GTF / BED annotations or BLAST output in any -outfmt; for
BLAST, either the hit regions or the whole subject sequences are written.

Inputs (the annotation files) / Settings / Options, with Cancel / Save / Run
like BLAST. The genome always opens on the Manage Database reference genome; a
different genome picked here is used for that run only. Extraction is
RepeatViewer's own code (backends/annotation_extract.py), checked to give the
same sequences as ``bedtools getfasta -s`` (and ``-split`` for joined pieces).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from repeatviewer.backends import large_fasta
from repeatviewer.backends.annotation_extract import (
    GENE_TYPE_GROUPS,
    NAME_AUTO,
    AnnotationExtractError,
    AnnotationSummary,
    FORMAT_BLAST,
    ExtractCancelled,
    ExtractOptions,
    default_output_name,
    extract_annotation_sequences,
    RAW_TYPE_PREFIX,
    gene_type_groups,
    is_extractable_annotation,
    parse_filter_values,
    scan_annotation,
    types_for_groups,
)
from repeatviewer.job_options import (
    ALIGN_INPUT_DEFINE,
    ALIGN_INPUT_SELECTED,
    DIALOG_TAB_OPTIONS,
    _load_settings_group,
    _save_settings_group,
    _to_bool,
)
from repeatviewer.views.tool_dialogs import (
    TOOL_PARAMS_FIELD_WIDTH,
    TeMultiInputFilesWidget,
    _form_section_separator,
    dialog_should_run,
    make_cancel_save_run_bar,
    make_process_output_box,
    sync_form_field_column_spacers,
    tool_params_dialog_width,
)
from repeatviewer.widgets.combo_boxes import NoWheelComboBox as QComboBox
from repeatviewer.widgets.help_button import field_with_help
from repeatviewer.widgets.selected_inputs_label import with_selected_inputs_labels
from repeatviewer.widgets.spin_boxes import NoWheelSpinBox as QSpinBox

TITLE = "Extract Sequences"
TAB_EXTRACT = "extract"
_BROWSE = "__browse__"
_ANNOTATION_FILTER = (
    "Annotation or BLAST output (*.gff *.gff3 *.gtf *.bed *.gz *.txt *.tsv *.tab *.csv "
    "*.out *.blast *.blastn *.m8 *.xml *.json *.sam);;All files (*)"
)
_FASTA_FILTER = "FASTA (*.fa *.fasta *.fna *.fas *.fa.gz *.fasta.gz *.fna.gz);;All files (*)"
_NAME_CHOICES = ("Auto", "ID", "Name", "gene_id", "transcript_id", "Parent", "Location")

_INPUTS_HELP = (
    "<b>Use selected files</b> (default): the GFF3, GTF, BED or BLAST output files "
    "selected in the Files panel when you click Run.<br><br>"
    "<b>Define inputs</b>: choose other annotation files for this run only (click "
    "in Files/Folders or Browse). Paths are not remembered next time.<br><br>"
    "Each file gives one FASTA, written beside it.<br><br>"
    "BLAST output can be any <code>-outfmt</code>: tabular (6, 7, 10), text "
    "report (0-4), XML (5, 14, 16), JSON (13, 15) or SAM (17)."
)
_BLAST_HELP = (
    "<b>Hit regions</b>: the aligned part of each subject (sstart..send), named "
    "chrom:start-end(strand) so MSA Extend can extend it; minus-strand hits are "
    "reverse-complemented. Flanks add sequence around each hit.<br><br>"
    "<b>Whole subject sequences</b>: every subject that was hit, once, named as "
    "in the FASTA (for example whole contigs or reads). SAM and text reports "
    "-outfmt 1-4 have no subject positions, so only this choice works for them."
)
_SETTINGS_HELP = (
    "Same result as <code>bedtools getfasta -s</code>: minus-strand features are "
    "reverse-complemented, BED starts are 0-based, features past the end of their "
    "sequence are skipped. Flanks stop at sequence ends, like "
    "<code>bedtools slop</code>. Joining pieces gives the same sequence as "
    "<code>getfasta -split</code> on a BED12 transcript."
)
SETTINGS_GROUP = "annotation_extract"


@dataclass
class AnnotationExtractSettings:
    """What the window remembers between runs (never the genome or inputs)."""

    type_groups: list[str] = field(default_factory=lambda: ["gene"])
    filter_text: str = ""
    name_key: str = NAME_AUTO
    upstream: int = 0
    downstream: int = 0
    strand_aware: bool = True
    #: On by default (qian, 2026-12-04): exons / CDS / UTRs of one transcript
    #: come out as one spliced sequence.
    join_parts: bool = True
    #: BLAST inputs: whole subject sequences instead of the hit regions.
    blast_whole: bool = False
    last_dialog_tab: str = TAB_EXTRACT
    show_process_window: bool = False
    close_process_window_when_finished: bool = True


def load_annotation_extract_settings() -> AnnotationExtractSettings:
    raw = _load_settings_group(SETTINGS_GROUP)
    d = AnnotationExtractSettings()
    known = {k for k, *_ in GENE_TYPE_GROUPS}
    groups = raw.get("type_groups", d.type_groups)
    if isinstance(groups, str):
        groups = [g for g in groups.split(",") if g]
    try:
        return AnnotationExtractSettings(
            type_groups=[
                g for g in (groups or []) if g in known or g.startswith(RAW_TYPE_PREFIX)
            ] or d.type_groups,
            filter_text="",  # Attribute filter removed from the window (qian)
            name_key=str(raw.get("name_key", d.name_key) or d.name_key),
            upstream=max(0, int(raw.get("upstream", 0) or 0)),
            downstream=max(0, int(raw.get("downstream", 0) or 0)),
            strand_aware=_to_bool(raw.get("strand_aware"), d.strand_aware),
            join_parts=_to_bool(raw.get("join_pieces"), d.join_parts),
            blast_whole=_to_bool(raw.get("blast_whole"), d.blast_whole),
            last_dialog_tab=str(raw.get("last_dialog_tab", TAB_EXTRACT)),
            show_process_window=_to_bool(raw.get("show_process_window"),
                                         d.show_process_window),
            close_process_window_when_finished=_to_bool(
                raw.get("close_process_window_when_finished"),
                d.close_process_window_when_finished,
            ),
        )
    except (TypeError, ValueError):
        return d


def save_annotation_extract_settings(s: AnnotationExtractSettings) -> None:
    _save_settings_group(SETTINGS_GROUP, {
        "type_groups": ",".join(s.type_groups),
        "filter_text": s.filter_text,
        "name_key": s.name_key,
        "upstream": int(s.upstream),
        "downstream": int(s.downstream),
        "strand_aware": bool(s.strand_aware),
        "join_pieces": bool(s.join_parts),
        "blast_whole": bool(s.blast_whole),
        "last_dialog_tab": s.last_dialog_tab if s.last_dialog_tab != DIALOG_TAB_OPTIONS
        else TAB_EXTRACT,
        "show_process_window": bool(s.show_process_window),
        "close_process_window_when_finished": bool(s.close_process_window_when_finished),
    })


def extract_options_for(summary: AnnotationSummary | None,
                        s: AnnotationExtractSettings) -> ExtractOptions:
    """ExtractOptions for one input file (types resolved against that file)."""
    key, _, values = s.filter_text.partition("=")
    key = key.strip() if values.strip() else ""
    blast = summary is not None and summary.fmt == FORMAT_BLAST
    groups = gene_type_groups(summary) if summary is not None and not blast else []
    types = types_for_groups(summary, set(s.type_groups)) if groups else frozenset()
    whole = blast and (s.blast_whole or not summary.has_coordinates)
    return ExtractOptions(
        whole_sequences=whole,
        feature_types=types,
        filter_key=key,
        filter_values=parse_filter_values(values) if key else (),
        strand_aware=s.strand_aware,
        upstream=int(s.upstream),
        downstream=int(s.downstream),
        join_parts=s.join_parts,
        name_key=s.name_key or NAME_AUTO,
    )


def subject_fasta_beside(table: Path) -> Path | None:
    """The FASTA a RepeatViewer BLAST run searched (``*.lnk.fa`` link beside it)."""
    for link in sorted(Path(table).parent.glob("*.lnk.fa")):
        try:
            target = link.resolve()
        except OSError:
            continue
        if target.is_file():
            return target
    return None


# --------------------------------------------------------------------------
# Widgets
# --------------------------------------------------------------------------


class _GenomeCombo(QComboBox):
    """Reference genome first, then Manage Database genomes, then Browse."""

    def __init__(self, genomes: list[tuple[str, Path]], reference: Path | None,
                 parent=None) -> None:
        super().__init__(parent)
        self.setFixedWidth(TOOL_PARAMS_FIELD_WIDTH)
        self._prev = 0
        self.user_chosen = False
        self.reload(genomes, reference, keep=None)
        self.activated.connect(self._on_activated)

    def reload(self, genomes: list[tuple[str, Path]], reference: Path | None,
               *, keep: str | None) -> None:
        """Refill (after Manage Database); keep the current genome when listed."""
        self.blockSignals(True)
        try:
            self.clear()
            seen: set[str] = set()
            for label, path in genomes:
                if str(path) in seen:
                    continue
                seen.add(str(path))
                shown = (f"{label} (reference)"
                         if reference is not None and path == reference else label)
                self.addItem(shown, str(path))
                self.setItemData(self.count() - 1, str(path), Qt.ItemDataRole.ToolTipRole)
            if not self.count():
                self.addItem("No genome chosen", "")
            self.addItem("Choose FASTA file…", _BROWSE)
            self._prev = 0
            self.setCurrentIndex(0)
        finally:
            self.blockSignals(False)
        if keep:
            self.select_path(keep)

    def _on_activated(self, index: int) -> None:
        self.user_chosen = True
        if self.itemData(index) != _BROWSE:
            self._prev = index
            return
        path, _ = QFileDialog.getOpenFileName(self, "Choose genome FASTA",
                                              str(Path.home()), _FASTA_FILTER)
        if not path:
            self.setCurrentIndex(self._prev)
            return
        self.select_path(str(Path(path).expanduser().resolve()))

    def select_path(self, key: str) -> None:
        found = self.findData(key)
        if found < 0 and key:
            self.insertItem(self.count() - 1, Path(key).name, key)
            found = self.findData(key)
        if found >= 0:
            self.setCurrentIndex(found)
            self._prev = found

    def path(self) -> Path | None:
        data = self.currentData()
        return Path(str(data)) if data and data != _BROWSE else None


def _spin(value: int, parent) -> QSpinBox:
    spin = QSpinBox(parent)
    spin.setRange(0, 10_000_000)
    spin.setSingleStep(100)
    spin.setSuffix(" bp")
    spin.setValue(int(value))
    spin.setFixedWidth(TOOL_PARAMS_FIELD_WIDTH)
    return spin


# --------------------------------------------------------------------------
# The window
# --------------------------------------------------------------------------


@with_selected_inputs_labels
class AnnotationExtractDialog(QDialog):
    """BLAST-style: Inputs, Settings (Extract tab), Options; Cancel / Save / Run."""

    def __init__(
        self,
        *,
        initial: AnnotationExtractSettings | None = None,
        genomes: list[tuple[str, Path]] | None = None,
        reference: Path | None = None,
        inputs: list[Path] | None = None,
        panel_files: list[Path] | None = None,
        project=None,
        genome_source=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{TITLE} parameters")
        self._project = project
        #: Callable giving (genomes, reference) again after Manage Database.
        self._genome_source = genome_source
        self._db_manager = None
        s = initial or AnnotationExtractSettings()
        self._compact_size: QSize | None = None
        self._panel_files = [Path(p) for p in (panel_files or [])]
        self._scan_cache: dict[tuple[str, float], AnnotationSummary | None] = {}
        self._wanted_groups = set(s.type_groups)
        self._blast_only = False

        # ---- Inputs --------------------------------------------------------
        self._input_selected = QRadioButton("Use selected files", self)
        self._input_define = QRadioButton("Define inputs", self)
        group = QButtonGroup(self)
        group.addButton(self._input_selected)
        group.addButton(self._input_define)
        self._define_inputs = TeMultiInputFilesWidget(
            self,
            initial=[Path(p) for p in inputs] if inputs else None,
            start_empty=not inputs,
            placeholder="Click in Files/Folders or Browse…",
            browse_title="Choose a GFF3, GTF, BED or BLAST output file",
            file_filter=_ANNOTATION_FILTER,
            add_button_label="Add another input",
            add_button_tooltip="Add another GFF3 / GTF / BED / BLAST file.",
            path_mode="file",
        )
        use_define = bool(inputs) and not self._same_as_panel(inputs)
        (self._input_define if use_define else self._input_selected).setChecked(True)
        self._input_selected.toggled.connect(lambda: self._on_inputs_changed())
        self._define_inputs.paths_changed.connect(lambda: self._on_inputs_changed())

        self._inputs_panel = QWidget(self)
        self._inputs_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        inputs_form = QFormLayout(self._inputs_panel)
        inputs_form.setContentsMargins(16, 10, 16, 0)
        inputs_form.setVerticalSpacing(4)
        inputs_form.setHorizontalSpacing(12)
        inputs_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        inputs_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self._inputs_form = inputs_form
        inputs_form.addRow(QLabel("<b>Inputs</b>", self._inputs_panel))
        radios = QWidget(self._inputs_panel)
        rl = QVBoxLayout(radios)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(2)
        rl.addWidget(field_with_help(self._input_selected, "Extract inputs", _INPUTS_HELP,
                                     stretch=True))
        rl.addWidget(self._input_define)
        self._inputs_radios_label = QLabel("")
        self._inputs_define_label = QLabel("")
        inputs_form.addRow(self._inputs_radios_label, radios)
        inputs_form.addRow(self._inputs_define_label, self._define_inputs)
        inputs_form.addRow(_form_section_separator())

        # ---- Settings (Extract tab) ----------------------------------------
        self._genome = _GenomeCombo(list(genomes or []), reference, self)
        self._genome_field = QWidget(self)
        gl = QVBoxLayout(self._genome_field)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.setSpacing(6)
        gl.addWidget(self._genome)
        manage = QPushButton("Manage Database", self._genome_field)
        manage.clicked.connect(self._manage_databases)
        gl.addWidget(manage, 0, Qt.AlignmentFlag.AlignLeft)

        self._blast_regions = QRadioButton("Hit regions", self)
        self._blast_whole = QRadioButton("Whole subject sequences", self)
        blast_group = QButtonGroup(self)
        blast_group.addButton(self._blast_regions)
        blast_group.addButton(self._blast_whole)
        (self._blast_whole if s.blast_whole else self._blast_regions).setChecked(True)
        self._blast_regions.toggled.connect(self._on_blast_mode)
        self._blast_box = QWidget(self)
        bl = QVBoxLayout(self._blast_box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(2)
        bl.addWidget(field_with_help(self._blast_regions, "BLAST hits", _BLAST_HELP,
                                     stretch=True))
        bl.addWidget(self._blast_whole)

        self._types_box = QWidget(self)
        self._types_grid = QGridLayout(self._types_box)
        self._types_grid.setContentsMargins(0, 0, 0, 0)
        self._types_grid.setHorizontalSpacing(16)
        self._types_grid.setVerticalSpacing(2)
        self._type_checks: dict[str, QCheckBox] = {}
        self._types_more: QPushButton | None = None
        self._types_expanded = False
        self._types_note = QLabel(self)
        self._types_note.setObjectName("ToolHintLabel")
        # One line, no wrapping: a wrapped label in a form row is measured
        # before its width is known and gets clipped (qian, 2026-12-04).
        self._types_note.setWordWrap(False)

        self._filter = QLineEdit(s.filter_text, self)
        self._filter.setPlaceholderText("Optional, e.g. gene_biotype=protein_coding")
        self._filter.setToolTip(
            "Keep features whose attribute contains any of the values "
            "(case-insensitive). Format: key=value1, value2"
        )
        self._name_by = QComboBox(self)
        self._name_by.setEditable(True)
        self._name_by.setFixedWidth(TOOL_PARAMS_FIELD_WIDTH)
        for choice in _NAME_CHOICES:
            self._name_by.addItem(choice)
        self._name_by.setCurrentText(s.name_key or NAME_AUTO)
        self._name_by.setToolTip(
            "Each sequence is named chrom:start-end(strand), so MSA Extend can "
            "extend it. This attribute is added after it as a label. Auto: ID, "
            "Name, transcript_id, … (BED: the name column). Location: no label."
        )
        self._upstream = _spin(s.upstream, self)
        self._downstream = _spin(s.downstream, self)
        self._strand = QCheckBox("Reverse-complement minus-strand features", self)
        self._strand.setChecked(s.strand_aware)
        self._join = QCheckBox("Join exon / CDS / UTR pieces of one transcript", self)
        self._join.setChecked(s.join_parts)
        self._join.setToolTip(
            "GFF3: pieces with the same Parent. GTF: same transcript_id. BED12: the "
            "blocks of each line. Joined in genome order, then reverse-complemented "
            "on the minus strand (spliced CDS / transcript)."
        )
        # Output name is not shown in the window (qian, 2026-12-04); kept as a
        # hidden label only so tests/tools can still read the planned name.
        self._out_note = QLabel(self)
        self._out_note.setObjectName("ToolHintLabel")
        self._out_note.hide()
        for w in (self._strand, self._join):
            w.toggled.connect(self._update_note)
        for w in (self._upstream, self._downstream):
            w.valueChanged.connect(self._update_note)

        self._settings_forms: list[QFormLayout] = []
        extract_page = QWidget(self)
        extract_page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        root = QVBoxLayout(extract_page)
        root.setContentsMargins(16, 0, 16, 10)
        root.setSpacing(4)
        root.setAlignment(Qt.AlignmentFlag.AlignTop)
        basic = QWidget(extract_page)
        form = QFormLayout(basic)
        form.setContentsMargins(0, 0, 0, 0)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(4)
        heading = QLabel("<b>Settings</b>", basic)
        heading.setToolTip(_SETTINGS_HELP)
        form.addRow(heading)
        form.addRow("Genome:", self._genome_field)
        self._blast_label = QLabel("BLAST hits:")
        form.addRow(self._blast_label, self._blast_box)
        self._types_label = QLabel("Feature types:")
        form.addRow(self._types_label, self._types_box)
        self._types_note_label = QLabel("")
        form.addRow(self._types_note_label, self._types_note)
        # Attribute filter removed from the window (qian, 2026-12-04).
        self._filter.setText("")
        self._filter.hide()
        form.addRow("Label sequences by:", self._name_by)
        form.addRow("Upstream flank:", self._upstream)
        form.addRow("Downstream flank:", self._downstream)
        form.addRow("", self._strand)
        form.addRow("", self._join)
        self._settings_forms.append(form)
        self._form = form
        root.addWidget(basic)
        self._extract_page = extract_page

        # ---- Options --------------------------------------------------------
        process_box, self._show_process_window, self._close_process_window = (
            make_process_output_box(
                self,
                tool_name="the extraction",
                checked=bool(s.show_process_window),
                close_when_finished=bool(s.close_process_window_when_finished),
            )
        )
        options_tab = QWidget(self)
        ol = QVBoxLayout(options_tab)
        ol.setContentsMargins(16, 14, 16, 14)
        ol.setSpacing(14)
        ol.setAlignment(Qt.AlignmentFlag.AlignTop)
        ol.addWidget(process_box)
        about = QLabel(
            "Sequences are cut by RepeatViewer itself (no external program). Output "
            "matches <code>bedtools getfasta -s</code>; joined pieces match "
            "<code>-split</code>. BLAST hit regions are named like RepeatViewer's own "
            "BLAST sequences, so MSA Extend works on them.", options_tab)
        about.setWordWrap(True)
        about.setObjectName("ToolHintLabel")
        ol.addWidget(about)
        self._options_tab = options_tab

        # ---- tabs + buttons -------------------------------------------------
        self._tab_keys = [TAB_EXTRACT, DIALOG_TAB_OPTIONS]
        self._tabs = QTabBar(self)
        self._tabs.setExpanding(False)
        self._tabs.setDocumentMode(True)
        self._tabs.setDrawBase(False)
        self._tabs.addTab("Extract")
        self._tabs.addTab("Options")
        self._stack = QStackedWidget(self)
        self._stack.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self._stack.addWidget(extract_page)
        self._stack.addWidget(options_tab)

        restore = QPushButton("Restore Defaults", self)
        restore.clicked.connect(self._restore_defaults)
        self._button_box = make_cancel_save_run_bar(self, left_widgets=[restore], include_run=True)
        self._run_check = self._validate_for_run

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self._tabs, 0)
        layout.addWidget(self._inputs_panel, 0)
        layout.addWidget(self._stack, 0)
        layout.addSpacing(8)
        layout.addWidget(self._button_box, 0)

        self._tabs.setCurrentIndex(0)
        self._tabs.currentChanged.connect(self._on_tab_changed)
        self._on_inputs_changed(resize=False)
        self.resize(tool_params_dialog_width(define_inputs=self._input_define.isChecked()), 420)

    # ------------------------------------------------------------- inputs

    def _same_as_panel(self, inputs: list[Path]) -> bool:
        try:
            return {Path(p).resolve() for p in inputs} == {p.resolve() for p in self._panel_files}
        except OSError:
            return False

    def input_source(self) -> str:
        return ALIGN_INPUT_DEFINE if self._input_define.isChecked() else ALIGN_INPUT_SELECTED

    def run_files(self, *, panel_files: list[Path] | None = None) -> list[Path]:
        if self.input_source() == ALIGN_INPUT_DEFINE:
            paths = [Path(p) for p in self._define_inputs.paths() if str(p).strip()]
        else:
            paths = list(panel_files if panel_files is not None else self._panel_files)
        return [p for p in paths if p.is_file() and is_extractable_annotation(p)]

    def set_panel_files(self, files: list[Path]) -> None:
        self._panel_files = [Path(p) for p in files]
        if self.input_source() == ALIGN_INPUT_SELECTED:
            self._refresh_types()

    def apply_path_from_panel(self, path: Path) -> bool:
        path = Path(path)
        if self._tabs.currentIndex() == 1 or not path.is_file():
            return False
        if path.name.lower().endswith(large_fasta.FASTA_SUFFIXES) or (
            path.name.lower().endswith(".gz")
            and path.name.lower()[:-3].endswith(large_fasta.FASTA_SUFFIXES)
        ):
            self._genome.select_path(str(path.expanduser().resolve()))
            return True
        if not is_extractable_annotation(path):
            return False
        if self.input_source() == ALIGN_INPUT_DEFINE:
            return self._define_inputs.accept_path(path)
        return False

    def apply_folder_from_panel(self, folder: Path) -> bool:
        del folder
        return False

    def summary_for(self, path: Path) -> AnnotationSummary | None:
        try:
            key = (str(path.resolve()), path.stat().st_mtime)
        except OSError:
            return None
        if key not in self._scan_cache:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self._scan_cache[key] = scan_annotation(path)
            except (AnnotationExtractError, ExtractCancelled, OSError):
                self._scan_cache[key] = None
            finally:
                QApplication.restoreOverrideCursor()
        return self._scan_cache[key]

    def _on_inputs_changed(self, *, resize: bool = True) -> None:
        define = self.input_source() == ALIGN_INPUT_DEFINE
        self._inputs_form.setRowVisible(self._define_inputs, define)
        self._inputs_define_label.setVisible(define)
        self._define_inputs.setVisible(define)
        if define:
            self._define_inputs.setMinimumHeight(0)
            self._define_inputs.setMaximumHeight(16777215)
        else:
            self._define_inputs.setFixedHeight(0)
        self._refresh_types()
        self._sync_field_column()
        if resize and self.isVisible():
            self._compact_size = None
            QTimer.singleShot(0, self._fit_to_content)

    def _refresh_types(self) -> None:
        """Checkboxes for the gene-model kinds found in the inputs (with counts)."""
        for box in self._type_checks.values():
            if box.isChecked():
                self._wanted_groups.add(self._key_of(box))
            else:
                self._wanted_groups.discard(self._key_of(box))
            box.setParent(None)
            box.deleteLater()
        self._type_checks.clear()
        counts: dict[str, int] = {}
        labels: dict[str, str] = {}
        files = self.run_files()
        blast_files: list[Path] = []
        blast_no_coords = 0
        annotation_files = 0
        for path in files:
            summary = self.summary_for(path)
            if summary is None:
                continue
            if summary.fmt == FORMAT_BLAST:
                blast_files.append(path)
                blast_no_coords += 0 if summary.has_coordinates else 1
                continue
            annotation_files += 1
            for key, label, n, _types in gene_type_groups(summary):
                counts[key] = counts.get(key, 0) + n
                labels[key] = label
        order = [k for k, *_ in GENE_TYPE_GROUPS if k in counts]
        raw = [k for k in counts if k.startswith(RAW_TYPE_PREFIX)]
        order += raw
        # A file's own types (no gene features): tick all unless some of
        # them were chosen before.
        tick_all_raw = not any(k in self._wanted_groups for k in raw)
        genes = [k for k in order if not k.startswith(RAW_TYPE_PREFIX)]
        tick_gene = not any(k in self._wanted_groups for k in genes)
        if self._types_more is not None:
            self._types_more.setParent(None)
            self._types_more.deleteLater()
            self._types_more = None
        boxes: list[QCheckBox] = []
        for key in order:
            box = QCheckBox(f"{labels[key]}  ({counts[key]:,})", self._types_box)
            box.ensurePolished()
            boxes.append(box)
        # As many columns as fit without one label covering the next.
        widest = max((b.sizeHint().width() for b in boxes), default=0) + 16
        room = max(TOOL_PARAMS_FIELD_WIDTH + 120, 380)
        columns = max(1, min(3, room // widest)) if widest else 1
        for i, (key, box) in enumerate(zip(order, boxes)):
            box.setMinimumWidth(box.sizeHint().width())
            box.setProperty("group_key", key)
            box.setChecked(key in self._wanted_groups
                           or (tick_all_raw and key.startswith(RAW_TYPE_PREFIX))
                           or (tick_gene and key == (genes[0] if genes else "")))
            box.toggled.connect(self._update_note)
            self._types_grid.addWidget(box, i // columns, i % columns)
            self._type_checks[key] = box
        # Many types: show the first rows only, with More… for the rest.
        limit = max(4, columns * 2)
        hidden = len(boxes) - limit
        if hidden > 0:
            for box in boxes[limit:]:
                box.setVisible(self._types_expanded)
            more = QPushButton(self._types_box)
            more.setFlat(True)
            more.setCursor(Qt.CursorShape.PointingHandCursor)
            more.setStyleSheet("QPushButton { color: palette(link); border: none; "
                               "padding: 0; text-align: left; }")
            more.setText("Fewer" if self._types_expanded else f"More… ({hidden} more)")
            more.clicked.connect(self._toggle_more_types)
            shown = len(boxes) if self._types_expanded else limit
            row = (shown + columns - 1) // columns
            self._types_grid.addWidget(more, row, 0, 1, columns,
                                       Qt.AlignmentFlag.AlignLeft)
            self._types_more = more
        if not files:
            note = "Select a GFF, GTF, BED or BLAST file first."
        elif not order and not blast_files:
            note = "No features found in the input."
        elif blast_no_coords and blast_no_coords == len(blast_files) and not annotation_files:
            note = "No hit positions in this file: whole sequences only."
        else:
            note = ""
        self._types_note.setText(note)
        self._types_note.setToolTip(
            "SAM and BLAST text reports -outfmt 1-4 do not give subject positions."
            if "positions" in note else ""
        )
        show_types = bool(order)
        self._form.setRowVisible(self._types_label, show_types)
        # Without checkboxes the note takes the Feature types row itself.
        self._types_note_label.setText(
            "Feature types:" if note and not blast_files else ""
        )
        self._types_box.setVisible(bool(order))
        self._form.setRowVisible(self._types_note_label, bool(note))
        self._form.setRowVisible(self._blast_label, bool(blast_files))
        all_no_coords = bool(blast_files) and blast_no_coords == len(blast_files)
        self._blast_only = bool(blast_files) and not annotation_files
        self._blast_regions.setEnabled(not all_no_coords)
        if all_no_coords:
            self._blast_whole.setChecked(True)
        self._form.setRowVisible(self._join, not self._blast_only)
        if blast_files and not self._genome.user_chosen:
            subject = subject_fasta_beside(blast_files[0])
            if subject is not None:
                self._genome.select_path(str(subject))
        self._on_blast_mode()
        if self.isVisible():  # rows came or went: shrink/grow to fit
            self._compact_size = None
            QTimer.singleShot(0, self._fit_to_content)

    # ------------------------------------------------------ Manage Database

    def _manage_databases(self) -> None:
        """Same Manage Database window as BLAST; a picked genome is selected here."""
        from repeatviewer.views.blast_database_dialog import BlastDatabaseManagerDialog

        if self._project is None:
            return
        existing = self._db_manager
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return
        dialog = BlastDatabaseManagerDialog(self._project, parent=self)
        self._db_manager = dialog
        dialog.references_changed.connect(lambda: self._reload_genomes())
        dialog.finished.connect(self._on_manager_finished)
        dialog.set_pick_mode(True, callback=self._on_database_picked,
                             role_filter="blast", compatible="blast_nucl")
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_database_picked(self, payload) -> None:
        from repeatviewer.views.manage_references_dialog import fasta_path_from_database_pick

        path = fasta_path_from_database_pick(payload)
        if path is None:
            return
        self._reload_genomes(keep=str(Path(path).expanduser().resolve()))
        self._genome.user_chosen = True

    def _on_manager_finished(self, _result: int = 0) -> None:
        self._db_manager = None
        self._reload_genomes()

    def _reload_genomes(self, keep: str | None = None) -> None:
        if self._genome_source is None:
            if keep:
                self._genome.select_path(keep)
            return
        genomes, reference = self._genome_source()
        current = self._genome.currentData()
        self._genome.reload(list(genomes), reference,
                            keep=keep or (str(current) if current and current != _BROWSE
                                          else None))

    def _toggle_more_types(self) -> None:
        self._types_expanded = not self._types_expanded
        self._refresh_types()

    def _on_blast_mode(self, *_a) -> None:
        """Hit-region settings do not apply to whole subject sequences."""
        whole_only = (
            self._blast_only
            and (self._blast_whole.isChecked() or not self._blast_regions.isEnabled())
        )
        for w in (self._upstream, self._downstream, self._strand, self._filter,
                  self._name_by):
            w.setEnabled(not whole_only)
        self._update_note()

    @staticmethod
    def _key_of(box: QCheckBox) -> str:
        return str(box.property("group_key"))

    def _checked_groups(self) -> list[str]:
        if not self._type_checks:
            return sorted(self._wanted_groups)
        return [k for k, b in self._type_checks.items() if b.isChecked()]

    def _update_note(self, *_a) -> None:
        files = self.run_files()
        if not files:
            self._out_note.setText("Written beside each input.")
            return
        first = files[0]
        opts = extract_options_for(self.summary_for(first), self.settings())
        more = f" (and {len(files) - 1} more)" if len(files) > 1 else ""
        self._out_note.setText(f"Output: {default_output_name(first, opts)}{more}, beside the input")

    # --------------------------------------------------------------- state

    def should_run(self) -> bool:
        return dialog_should_run(self)

    def genome_path(self) -> Path | None:
        return self._genome.path()

    def settings(self) -> AnnotationExtractSettings:
        return AnnotationExtractSettings(
            type_groups=self._checked_groups(),
            filter_text=self._filter.text().strip(),
            name_key=self._name_by.currentText().strip() or NAME_AUTO,
            upstream=self._upstream.value(),
            downstream=self._downstream.value(),
            strand_aware=self._strand.isChecked(),
            join_parts=self._join.isChecked(),
            blast_whole=self._blast_whole.isChecked(),
            last_dialog_tab=self._tab_keys[self._tabs.currentIndex()],
            show_process_window=self._show_process_window.isChecked(),
            close_process_window_when_finished=self._close_process_window.isChecked(),
        )

    def _restore_defaults(self) -> None:
        d = AnnotationExtractSettings()
        self._wanted_groups = set(d.type_groups)
        for key, box in self._type_checks.items():
            box.setChecked(key in self._wanted_groups)
        self._filter.setText(d.filter_text)
        self._name_by.setCurrentText(d.name_key)
        self._upstream.setValue(d.upstream)
        self._downstream.setValue(d.downstream)
        self._strand.setChecked(d.strand_aware)
        self._join.setChecked(d.join_parts)
        self._blast_regions.setChecked(not d.blast_whole)
        self._show_process_window.setChecked(d.show_process_window)
        self._close_process_window.setChecked(d.close_process_window_when_finished)

    def _validate_for_run(self, _dialog: QDialog) -> str | None:
        genome = self.genome_path()
        if genome is None or not genome.is_file():
            return "Choose a genome FASTA."
        files = self.run_files()
        if not files:
            return ("Select one or more GFF3, GTF, BED or BLAST output files in the "
                    "Files panel, or add them under Define inputs.")
        if self._type_checks and not self._checked_groups():
            return "Tick at least one feature type."
        text = self._filter.text().strip()
        if text and ("=" not in text or not text.partition("=")[2].strip()):
            return "Write the attribute filter as key=value, e.g. gene_biotype=protein_coding."
        return None

    # -------------------------------------------------------------- layout

    def prepare_for_show(self) -> None:
        self._sync_field_column()
        self._fit_to_content()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_field_column()
        if not getattr(self, "_refit_on_show_done", False):
            # Rows hidden before the first show (BLAST / types) are only
            # measured right once visible: fit again so no gap is left.
            self._refit_on_show_done = True
            self._compact_size = None
            QTimer.singleShot(0, self._fit_to_content)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self._compact_size or super().sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        if self._compact_size is not None:
            return QSize(self._compact_size.width(), 0)
        return super().minimumSizeHint()

    def _on_tab_changed(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        self._inputs_panel.setVisible(index == 0)
        self._compact_size = None
        if self.isVisible():
            QTimer.singleShot(0, self._fit_to_content)
        else:
            self._fit_to_content()

    def _sync_field_column(self) -> None:
        sync_form_field_column_spacers(
            self,
            [self._inputs_radios_label, self._inputs_define_label],
            list(self._settings_forms),
        )

    def _fit_to_content(self) -> None:
        self._sync_field_column()
        width = tool_params_dialog_width(
            define_inputs=self._inputs_panel.isVisible()
            and self.input_source() == ALIGN_INPUT_DEFINE
        )
        self.setMinimumWidth(width)
        page = self._stack.currentWidget()
        for i in range(self._stack.count()):
            w = self._stack.widget(i)
            if w is page:
                w.setMinimumHeight(0)
                w.setMaximumHeight(16777215)
                w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
            else:
                w.setFixedHeight(0)
                w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        page.ensurePolished()
        if page.layout() is not None:
            page.layout().invalidate()
            page.layout().activate()
        page_h = max(page.minimumSizeHint().height(), page.sizeHint().height())
        self._stack.setFixedHeight(page_h)
        inputs_h = 0
        if self._inputs_panel.isVisible():
            self._inputs_panel.ensurePolished()
            inputs_h = max(self._inputs_panel.minimumSizeHint().height(),
                           self._inputs_panel.sizeHint().height())
        m = self.layout().contentsMargins()
        chrome = (m.top() + m.bottom() + max(24, self._tabs.sizeHint().height())
                  + self._button_box.sizeHint().height() + 8)
        screen = self.screen().availableGeometry() if self.screen() else None
        max_h = screen.height() - 40 if screen is not None else 10_000
        height = min(max(chrome + inputs_h + page_h, 200), max_h)
        self.setMinimumHeight(0)
        self.setMaximumHeight(height)
        self.resize(width, height)
        self.setMaximumHeight(16777215)
        self._compact_size = QSize(width, height)


# --------------------------------------------------------------------------
# Background job (main window job runner: progress bar, Stop, process window)
# --------------------------------------------------------------------------


class AnnotationExtractWorker(QObject):
    progress = Signal(int, str)
    log_line = Signal(str)
    finished = Signal(dict)
    failed = Signal(str)

    def __init__(self, jobs: list[tuple[Path, Path]], settings: AnnotationExtractSettings,
                 genome: Path, *, cancel=None, cancelled_message: str = "") -> None:
        super().__init__()
        self._jobs = list(jobs)  # (annotation, output)
        self._settings = settings
        self._genome = genome
        self._cancel = cancel
        self._cancelled_message = cancelled_message

    @Slot()
    def run(self) -> None:
        cancel = self._cancel
        stop = (lambda: cancel.requested) if cancel is not None else None
        written: list[str] = []
        notes: list[str] = []
        total = len(self._jobs)
        try:
            for n, (annotation, output) in enumerate(self._jobs):
                self.log_line.emit(f"{annotation.name} -> {output.name}")
                try:
                    summary = scan_annotation(annotation, cancel=stop)
                except AnnotationExtractError as exc:
                    notes.append(f"{annotation.name}: {exc}")
                    continue
                opts = extract_options_for(summary, self._settings)

                def _progress(done: int, tot: int, msg: str, n=n) -> None:
                    frac = (done / tot) if tot else 0.0
                    self.progress.emit(int((n + frac) * 100 / total), f"{msg} {annotation.name}")

                try:
                    res = extract_annotation_sequences(
                        self._genome, annotation, output, opts,
                        progress=_progress, cancel=stop,
                    )
                except AnnotationExtractError as exc:
                    notes.append(f"{annotation.name}: {exc}")
                    continue
                written.append(str(res.output))
                self.log_line.emit(
                    f"  {res.written:,} sequence(s), {res.total_bases:,} bp"
                )
                if res.missing_seqids:
                    names = ", ".join(list(res.missing_seqids)[:5])
                    notes.append(
                        f"{annotation.name}: {sum(res.missing_seqids.values()):,} feature(s) "
                        f"on sequences not in the genome were skipped ({names})."
                    )
                if res.beyond_end:
                    notes.append(
                        f"{annotation.name}: {res.beyond_end:,} feature(s) run past the end "
                        "of their sequence and were skipped (as bedtools does)."
                    )
                if res.clipped:
                    notes.append(
                        f"{annotation.name}: {res.clipped:,} flank(s) stop at a sequence end."
                    )
        except ExtractCancelled:
            self.failed.emit(self._cancelled_message or "Job stopped by user")
            return
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        if not written:
            self.failed.emit("\n".join(notes) or "Nothing was written.")
            return
        self.progress.emit(100, "Done")
        self.finished.emit({"files": written, "notes": notes})


def managed_genome_choices(window) -> tuple[list[tuple[str, Path]], Path | None]:
    """(label, path) list with the reference genome first, and the reference."""
    reference = window._genome_path_resolved()
    genomes: list[tuple[str, Path]] = []
    for managed in getattr(window._project, "managed_genomes", ()) or ():
        try:
            path = Path(managed.path).expanduser().resolve()
        except OSError:
            continue
        if path.is_file():
            genomes.append((str(managed.name or path.name), path))
    if reference is not None:
        label = next((l for l, p in genomes if p == reference), reference.name)
        genomes = [(label, reference)] + [g for g in genomes if g[1] != reference]
    return genomes, reference


def planned_outputs(files: list[Path], settings: AnnotationExtractSettings,
                    dialog: AnnotationExtractDialog) -> list[tuple[Path, Path]]:
    """(annotation, proposed output) for each input."""
    out = []
    for path in files:
        opts = extract_options_for(dialog.summary_for(path), settings)
        out.append((path, path.with_name(default_output_name(path, opts))))
    return out
