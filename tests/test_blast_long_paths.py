"""Windows long paths: BLAST runs on short temp names, results keep full names.

Simulates Windows by patching ``_IS_WINDOWS`` and a small path limit, so the
test runs on any OS.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from repeatviewer.backends import gui_functions as gf


def _fake_blast_runner(seen: list[list[str]]):
    def run(cmd, **kwargs):
        cmd = [str(c) for c in cmd]
        seen.append(cmd)
        out = cmd[cmd.index("-out") + 1]
        Path(out).write_text(
            "q1\ts1\t95.0\t100\t1\t0\t1\t100\t11\t110\tplus\t1e-30\t180\n",
            encoding="utf-8",
        )
        return None

    return run


@pytest.fixture
def windows_limit(monkeypatch):
    monkeypatch.setattr(gf, "_IS_WINDOWS", True)
    monkeypatch.setattr(gf, "_WINDOWS_BLAST_PATH_LIMIT", 120)


def _long_dir(tmp_path: Path) -> Path:
    out_dir = tmp_path / ("very_long_output_folder_name_" * 3)
    out_dir.mkdir()
    return out_dir


def _query(tmp_path: Path, name: str) -> Path:
    query = tmp_path / name
    query.write_text(">q1\nACGT\n", encoding="utf-8")
    return query


@pytest.mark.parametrize("program", ["blastn", "blastx"])
def test_long_out_path_runs_short_and_keeps_full_name(
    tmp_path, monkeypatch, windows_limit, program
):
    seen: list[list[str]] = []
    monkeypatch.setattr(gf, "run_logged_process", _fake_blast_runner(seen))
    out_dir = _long_dir(tmp_path)
    query = _query(tmp_path, "CL000299.100bp_extended_" + "x" * 60 + ".fa")

    bed, table = gf.blast(
        str(query), "db", str(out_dir), bed_file=True, program=program, os_type="Linux"
    )

    out_arg = seen[0][seen[0].index("-out") + 1]
    assert len(os.path.abspath(out_arg)) <= 120
    assert os.path.basename(os.path.dirname(out_arg)).startswith("rvb_")
    # Scratch folder is gone; the user's table keeps its normal name and folder.
    assert not os.path.exists(os.path.dirname(out_arg))
    assert Path(table).parent == out_dir
    assert Path(table).is_file()
    assert "q1" in Path(table).read_text(encoding="utf-8")
    if program == "blastn":
        assert Path(bed).is_file()


def test_long_query_path_is_copied_short(tmp_path, monkeypatch, windows_limit):
    seen: list[list[str]] = []
    monkeypatch.setattr(gf, "run_logged_process", _fake_blast_runner(seen))
    deep = tmp_path / ("nested_query_folder_" * 5)
    deep.mkdir()
    query = _query(deep, "q.fa")

    gf.blast(str(query), "db", str(tmp_path), bed_file=True, os_type="Linux")

    query_arg = seen[0][seen[0].index("-query") + 1]
    assert len(os.path.abspath(query_arg)) <= 120


def test_short_paths_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(gf, "_IS_WINDOWS", True)
    seen: list[list[str]] = []
    monkeypatch.setattr(gf, "run_logged_process", _fake_blast_runner(seen))
    query = _query(tmp_path, "q.fa")

    _, table = gf.blast(str(query), "db", str(tmp_path), bed_file=True, os_type="Linux")

    out_arg = seen[0][seen[0].index("-out") + 1]
    assert os.path.dirname(out_arg) == str(tmp_path)
    assert Path(table).is_file()


def test_not_windows_never_relocates(tmp_path, monkeypatch):
    monkeypatch.setattr(gf, "_IS_WINDOWS", False)
    monkeypatch.setattr(gf, "_WINDOWS_BLAST_PATH_LIMIT", 10)
    with gf.blast_short_paths(tmp_path / "q.fa", tmp_path / "o.b") as (q, o):
        assert q == str(tmp_path / "q.fa")
        assert o == str(tmp_path / "o.b")


def test_blast_short_paths_moves_output_back(tmp_path, windows_limit):
    out_dir = _long_dir(tmp_path)
    final = out_dir / "result.blastn.tsv"
    query = _query(tmp_path, "q.fa")
    with gf.blast_short_paths(query, final) as (q, o):
        assert q == str(query)
        assert len(o) <= 120
        Path(o).write_text("hit\n", encoding="utf-8")
        scratch = os.path.dirname(o)
    assert final.read_text(encoding="utf-8") == "hit\n"
    assert not os.path.exists(scratch)
