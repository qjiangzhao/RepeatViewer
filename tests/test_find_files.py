"""File > Search Files…: name index, search ranking, and revealing results."""

from __future__ import annotations

import random
import time
from pathlib import Path

import pytest

from repeatviewer.backends.name_index import KIND_DIR, KIND_FILE, NameIndex


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(">a\nACGT\n")
    return path


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "TE_Database"
    _touch(root / "Pfam_LE" / "Ama_Cassandra_Beta_vulgaris_LTR__TRIM.fasta")
    _touch(root / "Pfam_LE" / "Beta_vulgaris_SINE.fasta")
    _touch(root / "BetaRepeatDB" / "Test with gap" / "gap_test.fa")
    _touch(root / "BetaRepeatDB" / "beta.gff")
    _touch(root / "Trimmed" / "cassandra_subfam1.fa")
    _touch(root / ".hidden" / "secret_beta.fa")
    _touch(root / ".beta_dotfile")
    _touch(root / "x_self_blast" / "beta_in_teaid_tmp.fa")
    (root / "Empty_beta_folder").mkdir()
    return root


def _index(*roots: Path) -> NameIndex:
    index = NameIndex()
    index.set_roots(roots)
    assert index.wait_idle(30)
    return index


def _names(result) -> list[str]:
    return [h.name for h in result.hits]


def test_finds_files_and_folders_recursively(tree: Path) -> None:
    index = _index(tree)
    names = _names(index.search("beta"))
    assert "beta.gff" in names
    assert "BetaRepeatDB" in names
    assert "Empty_beta_folder" in names
    assert "Ama_Cassandra_Beta_vulgaris_LTR__TRIM.fasta" in names
    # Hidden things the panels never show stay out.
    assert not any("secret" in n or "dotfile" in n or "teaid" in n for n in names)
    _roots, n_dirs, n_files = index.counts()
    assert n_dirs == 5 and n_files == 5


def test_ranking_exact_then_prefix_then_word(tree: Path) -> None:
    index = _index(tree)
    names = _names(index.search("beta"))
    # "beta.gff" (stem equals query) before "BetaRepeatDB" (prefix) before a
    # word inside a name before a match in the middle of a word.
    assert names.index("beta.gff") < names.index("BetaRepeatDB")
    assert names.index("BetaRepeatDB") < names.index("Ama_Cassandra_Beta_vulgaris_LTR__TRIM.fasta")
    hit = index.search("beta").hits[0]
    assert hit.spans == ((0, 4),)


def test_several_words_and_folder_prefix(tree: Path) -> None:
    index = _index(tree)
    assert _names(index.search("ltr cassandra")) == [
        "Ama_Cassandra_Beta_vulgaris_LTR__TRIM.fasta"
    ]
    assert _names(index.search("trimmed/cass")) == ["cassandra_subfam1.fa"]
    assert "gap_test.fa" in _names(index.search("with gap/test"))
    # The folder part must not match the user's home path above the workspace.
    assert _names(index.search(f"{tree.parent.name}/beta")) == []


def test_fuzzy_letters_in_order(tree: Path) -> None:
    index = _index(tree)
    result = index.search("bvltr")
    assert _names(result) == ["Ama_Cassandra_Beta_vulgaris_LTR__TRIM.fasta"]
    assert len(result.hits[0].spans) >= 2


def test_kind_filter_and_accept(tree: Path) -> None:
    index = _index(tree)
    assert all(h.is_dir for h in index.search("beta", kind=KIND_DIR).hits)
    assert not any(h.is_dir for h in index.search("beta", kind=KIND_FILE).hits)
    result = index.search("beta", accept=lambda p, d: not p.name.endswith(".gff"))
    assert "beta.gff" not in _names(result)


def test_roots_added_removed_and_refreshed(tree: Path, tmp_path: Path) -> None:
    other = tmp_path / "Other"
    _touch(other / "zebra.fa")
    index = _index(tree)
    assert _names(index.search("zebra")) == []
    index.set_roots([tree, other])
    assert index.wait_idle(30)
    assert _names(index.search("zebra")) == ["zebra.fa"]
    index.set_roots([tree])
    assert _names(index.search("zebra")) == []

    _touch(tree / "Trimmed" / "new_output_xyz.fa")
    index.mark_stale(tree / "Trimmed")
    index.refresh(older_than=30)
    assert index.wait_idle(30)
    assert _names(index.search("new_output_xyz")) == ["new_output_xyz.fa"]


def test_typing_on_gives_same_results_as_a_fresh_search(tmp_path: Path) -> None:
    rnd = random.Random(7)
    words = ["beta", "ltr", "sine", "cassandra", "trim", "gap", "quinoa", "ty1"]
    root = tmp_path / "W"
    for i in range(400):
        name = "_".join(rnd.sample(words, 3)) + f"_{i}.fa"
        _touch(root / f"d{i % 13}" / name)
    index = _index(root)
    for query in ["b", "be", "bet", "beta", "beta l", "beta lt", "beta ltr", "q", "qn", "qnt"]:
        typed = index.search(query)  # may reuse the previous answer
        index._last = None
        fresh = index.search(query)
        assert [h.path for h in typed.hits] == [h.path for h in fresh.hits], query


def test_large_tree_is_quick(tmp_path: Path) -> None:
    root = tmp_path / "Big"
    for d in range(40):
        folder = root / f"sample_{d}"
        folder.mkdir(parents=True)
        for f in range(500):
            (folder / f"TE_{f}_Beta_vulgaris_LTR_{d}.fa").touch()
    t0 = time.perf_counter()
    index = _index(root)
    build = time.perf_counter() - t0
    assert build < 5
    index._last = None
    result = index.search("ltr_7")
    assert result.hits and result.seconds < 0.5


# ---------------------------------------------------------------- Qt window

pytest.importorskip("PySide6")


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_find_window_reveals_file_and_folder(app, tree: Path) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence
    from PySide6.QtTest import QTest

    from repeatviewer.main_window import MainWindow

    window = MainWindow()
    try:
        window._add_root_folder(tree, select=True)
        window._update_directory_watchers()
        assert window._name_index.wait_idle(30)
        app.processEvents()

        file_items = {}
        edit_items = []
        for top in window.menuBar().actions():
            menu = top.menu()
            if menu is None:
                continue
            if top.text().replace("&", "") == "File":
                file_items = {a.text(): a for a in menu.actions()}
            elif menu.objectName() == "EditMenu":
                edit_items = [a.text() for a in menu.actions()]
        action = file_items["Search Files…"]
        assert action.shortcut() == QKeySequence("Ctrl+Shift+F")
        assert not any("Files and Folders" in t for t in edit_items)

        window._show_find_files()
        dialog = window._find_files_dialog
        assert dialog.isVisible()
        QTest.keyClicks(dialog.query_edit(), "gap_te")
        dialog.run_search()
        assert dialog.current_hit().name == "gap_test.fa"
        QTest.keyClick(dialog.query_edit(), Qt.Key.Key_Return)
        app.processEvents()
        # The window stays open (only Close closes it; Esc does not).
        assert dialog.isVisible()
        QTest.keyClick(dialog.query_edit(), Qt.Key.Key_Escape)
        assert dialog.isVisible()
        # The title-bar close button (a close event) does close it.
        dialog.close()
        app.processEvents()
        assert not dialog.isVisible()
        window._show_find_files()
        assert dialog.isVisible()
        assert dialog.parentWidget() is window
        target = (tree / "BetaRepeatDB" / "Test with gap").resolve()
        assert window._current_folder == target
        assert [p.resolve() for p in window._selected_files()] == [
            (target / "gap_test.fa").resolve()
        ]

        # A folder result selects that folder in the tree.
        window._show_find_files()
        dialog.query_edit().setText("trimmed")
        dialog.run_search()
        assert dialog.current_hit().is_dir
        dialog.show_current()
        app.processEvents()
        assert window._current_folder == (tree / "Trimmed").resolve()

        # Down arrow in the box moves through the results.
        window._show_find_files()
        dialog.query_edit().setText("beta")
        dialog.run_search()
        first = dialog.current_hit()
        QTest.keyClick(dialog.query_edit(), Qt.Key.Key_Down)
        assert dialog.current_hit() != first
        dialog.close()
    finally:
        window._name_index.close()
        window.close()
        window.deleteLater()
