"""Whole-genome annotations are refused before loading (would freeze the app)."""

from __future__ import annotations

from pathlib import Path

import pytest

from repeatviewer.backends.sequence_features import (
    AnnotationTooLargeError,
    annotation_too_large_for_import,
    count_annotation_feature_rows,
    import_annotation_as_rv_gff3,
)


def _write_gff(path: Path, rows: int, *, extra: str = "") -> Path:
    lines = ["##gff-version 3"]
    lines += [f"chr1\tsrc\tgene\t{i * 10 + 1}\t{i * 10 + 5}\t.\t+\t.\tID=g{i}" for i in range(rows)]
    path.write_text("\n".join(lines) + "\n" + extra, encoding="utf-8")
    return path


def _write_fasta(path: Path) -> Path:
    path.write_text(">chr1\n" + "A" * 2000 + "\n", encoding="utf-8")
    return path


def test_count_skips_comments_and_fasta_section(tmp_path):
    gff = _write_gff(tmp_path / "a.gff3", 5, extra="##FASTA\n>chr1\nACGT\nACGT\n")
    assert count_annotation_feature_rows(gff) == 5


def test_count_skips_bed_headers(tmp_path):
    bed = tmp_path / "a.bed"
    bed.write_text("browser position chr1\ntrack name=x\nchr1\t0\t10\n\nchr1\t20\t30\n")
    assert count_annotation_feature_rows(bed) == 2


def test_count_stops_early(tmp_path):
    gff = _write_gff(tmp_path / "a.gff3", 50)
    assert count_annotation_feature_rows(gff, stop_after=10) == 11


def test_too_large_refused_before_parsing(tmp_path):
    fasta = _write_fasta(tmp_path / "g.fa")
    gff = _write_gff(tmp_path / "g.gff3", 30)
    assert annotation_too_large_for_import(gff, limit=20)
    with pytest.raises(AnnotationTooLargeError) as info:
        import_annotation_as_rv_gff3(fasta, gff, max_features=20)
    assert "github.com/qjiangzhao/EditBrowser" in str(info.value)
    assert not list(tmp_path.glob("*.json"))


def test_at_limit_still_imports(tmp_path):
    fasta = _write_fasta(tmp_path / "g.fa")
    gff = _write_gff(tmp_path / "g.gff3", 20)
    assert not annotation_too_large_for_import(gff, limit=20)
    result = import_annotation_as_rv_gff3(fasta, gff, max_features=20)
    assert result.feature_count == 20
