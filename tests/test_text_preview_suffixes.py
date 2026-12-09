"""Text-preview recognition for common bioinformatics sidecar files."""

import gzip
from pathlib import Path

import pytest

from repeatviewer.backends import large_fasta as lf
from repeatviewer.widgets import preview_tabs
from repeatviewer.widgets.preview_tabs import (
    _FASTA_SUFFIXES,
    _is_fasta_too_large_for_preview,
    _is_text_like_preview,
    _preview_kind,
    is_previewable_file,
)

_ALIGNED = ">a\nac-gt\n>b\nacagt\n"
_CLUSTAL = "CLUSTAL W (1.83) multiple sequence alignment\n\na    AC-GT\nb    ACAGT\n"


def _write(path: Path, text: str) -> Path:
    if path.name.lower().endswith((".gz", ".bgz")):
        with gzip.open(path, "wt") as handle:
            handle.write(text)
    else:
        path.write_text(text)
    return path


def test_chrom_sizes_file_is_previewed_as_text() -> None:
    path = Path("/tmp/KWS23200NT_v1.0.fasta.chrom.sizes")

    assert is_previewable_file(path)
    assert _is_text_like_preview(path)


@pytest.mark.parametrize(
    "name",
    ["x.afa", "x.mfa", "x.fna", "x.ffn", "x.fsa", "x.fa.gz", "x.fasta.gz",
     "x.afa.gz", "x.fa.bgz", "x.aln", "x.aln.gz"],
)
def test_fasta_types_open_in_the_fasta_viewer(tmp_path: Path, name: str) -> None:
    path = _write(tmp_path / name, _ALIGNED)

    assert is_previewable_file(path)
    assert _preview_kind(path) == "fasta_annotation"


def test_gzipped_alignment_is_shown_as_an_alignment(tmp_path: Path) -> None:
    pytest.importorskip("Bio")
    from repeatviewer.backends.sequence_features import is_aligned_fasta

    assert is_aligned_fasta(_write(tmp_path / "x.afa.gz", _ALIGNED))


def test_clustal_aln_opens_as_text(tmp_path: Path) -> None:
    path = _write(tmp_path / "x.aln", _CLUSTAL)

    assert is_previewable_file(path)
    assert _is_text_like_preview(path)
    assert _preview_kind(path) == "text"


@pytest.mark.parametrize("name", ["x.tsv.gz", "x.txt.gz", "x.txt.bgz"])
def test_compressed_text_opens_as_text(tmp_path: Path, name: str) -> None:
    path = _write(tmp_path / name, "a\tb\n")

    assert is_previewable_file(path)
    assert _is_text_like_preview(path)
    assert _preview_kind(path) == "text"


@pytest.mark.parametrize("name", ["x.zip", "x.tar.gz", "x.bam.gz", "x.gz"])
def test_other_archives_are_not_previewed(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    path.write_bytes(b"\x1f\x8b")

    assert not is_previewable_file(path)


def test_large_compressed_fasta_goes_to_the_sequence_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preview_tabs, "_FASTA_GZ_PREVIEW_MAX_BYTES", 10)
    packed = _write(tmp_path / "x.fa.gz", _ALIGNED * 20)
    plain = _write(tmp_path / "x.fa", _ALIGNED * 20)

    assert _is_fasta_too_large_for_preview(packed)
    assert not _is_fasta_too_large_for_preview(plain)


def test_preview_and_index_agree_on_fasta_names() -> None:
    assert _FASTA_SUFFIXES == set(lf.FASTA_SUFFIXES)
