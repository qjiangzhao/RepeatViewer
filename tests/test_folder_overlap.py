"""Add Folder… overlap check: same folder, subfolder, or parent of listed folders."""

from __future__ import annotations

from pathlib import Path

from repeatviewer.views.folder_overlap import find_folder_overlap


def test_exact_match() -> None:
    o = find_folder_overlap(Path("/a/b"), [Path("/a/b"), Path("/c")])
    assert o.exact and o.inside is None and o.children == []


def test_subfolder_reports_deepest_listed_parent() -> None:
    o = find_folder_overlap(Path("/a/b/c/d"), [Path("/a"), Path("/a/b"), Path("/x")])
    assert not o.exact
    assert o.inside == Path("/a/b")


def test_parent_of_listed_folders() -> None:
    o = find_folder_overlap(Path("/a"), [Path("/a/b"), Path("/a/c/d"), Path("/ab")])
    assert o.inside is None
    assert o.children == [Path("/a/b"), Path("/a/c/d")]


def test_sibling_with_shared_prefix_is_not_overlap() -> None:
    o = find_folder_overlap(Path("/data/run"), [Path("/data/run2")])
    assert not o.exact and o.inside is None and o.children == []
