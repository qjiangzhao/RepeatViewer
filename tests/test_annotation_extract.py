"""Extract sequences from GFF3 / GTF / BED (backends/annotation_extract.py)."""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from repeatviewer.backends.annotation_extract import (
    BED_TYPE,
    NAME_LOCATION,
    AnnotationExtractError,
    ExtractOptions,
    default_output_name,
    extract_annotation_sequences,
    is_extractable_annotation,
    parse_filter_values,
    scan_annotation,
)

# chr1 = 0123456789 repeated (60 bp, 1-based position p has digit (p-1)%10),
# written with A/C/G/T so reverse complement can be checked.
_BASES = "ACGTTGCAAC"
CHR1 = _BASES * 6
CHR2 = "GGGGGAAAAATTTTTCCCCC"


def _rc(s: str) -> str:
    return s.translate(str.maketrans("ACGTacgt", "TGCAtgca"))[::-1]


@pytest.fixture()
def genome(tmp_path: Path) -> Path:
    path = tmp_path / "genome.fa"
    lines = [">chr1 test", CHR1[:25], CHR1[25:50], CHR1[50:], ">chr2", CHR2]
    path.write_text("\n".join(lines) + "\n")
    return path


def _read_fasta(path: Path) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for line in path.read_text().splitlines():
        if line.startswith(">"):
            out.append((line[1:], ""))
        elif out:
            out[-1] = (out[-1][0], out[-1][1] + line)
    return out


GFF = """##gff-version 3
chr1\tsrc\tgene\t5\t20\t.\t+\t.\tID=gene1;Name=Alpha%3Bone
chr1\tsrc\tmRNA\t5\t20\t.\t+\t.\tID=tx1;Parent=gene1
chr1\tsrc\tCDS\t5\t8\t.\t+\t0\tID=cds1a;Parent=tx1
chr1\tsrc\tCDS\t15\t20\t.\t+\t0\tID=cds1b;Parent=tx1
chr1\tsrc\tgene\t30\t40\t.\t-\t.\tID=gene2;family=LTR/Gypsy
chr1\tsrc\tCDS\t38\t40\t.\t-\t0\tID=cds2b;Parent=tx2
chr1\tsrc\tCDS\t30\t33\t.\t-\t0\tID=cds2a;Parent=tx2
chrX\tsrc\tgene\t1\t5\t.\t+\t.\tID=missing
##FASTA
>junk
ACGT
"""


def test_scan_counts_types_and_keys(tmp_path: Path) -> None:
    ann = tmp_path / "a.gff3"
    ann.write_text(GFF)
    s = scan_annotation(ann)
    assert s.type_counts == {"gene": 3, "mRNA": 1, "CDS": 4}
    assert "Parent" in s.attribute_keys and "family" in s.attribute_keys
    assert s.has_parts
    assert s.seqids == ["chr1", "chrX"]


def test_gff_genes_strand_and_missing(genome: Path, tmp_path: Path) -> None:
    ann = tmp_path / "a.gff3"
    ann.write_text(GFF)
    out = tmp_path / "out.fa"
    res = extract_annotation_sequences(
        genome, ann, out, ExtractOptions(feature_types=frozenset({"gene"}))
    )
    recs = _read_fasta(out)
    assert res.written == 2
    assert res.missing_seqids == {"chrX": 1}
    assert recs[0][0] == "chr1:4-20(+) gene gene1"
    assert recs[0][1] == CHR1[4:20]
    assert recs[1][0] == "chr1:29-40(-) gene gene2"
    assert recs[1][1] == _rc(CHR1[29:40])


def test_no_strand_keeps_forward(genome: Path, tmp_path: Path) -> None:
    ann = tmp_path / "a.gff3"
    ann.write_text(GFF)
    out = tmp_path / "out.fa"
    extract_annotation_sequences(
        genome, ann, out,
        ExtractOptions(feature_types=frozenset({"gene"}), strand_aware=False,
                       filter_key="family", filter_values=("gypsy",)),
    )
    recs = _read_fasta(out)
    assert len(recs) == 1
    assert recs[0][0].split()[0] == "chr1:29-40(+)"  # not reverse-complemented
    assert recs[0][1] == CHR1[29:40]


def test_join_cds_by_parent(genome: Path, tmp_path: Path) -> None:
    ann = tmp_path / "a.gff3"
    ann.write_text(GFF)
    out = tmp_path / "out.fa"
    extract_annotation_sequences(
        genome, ann, out,
        ExtractOptions(feature_types=frozenset({"CDS"}), join_parts=True),
    )
    recs = dict(_read_fasta(out))
    # Location first (outer span) so Extend works; type, transcript, pieces follow.
    assert list(recs) == ["chr1:4-20(+) CDS tx1 joined=2", "chr1:29-40(-) CDS tx2 joined=2"]
    seqs = list(recs.values())
    assert seqs[0] == CHR1[4:8] + CHR1[14:20]
    assert seqs[1] == _rc(CHR1[29:33] + CHR1[37:40])
    assert "joined=2" in list(recs)[0]


def test_flanks_are_strand_aware_and_clipped(genome: Path, tmp_path: Path) -> None:
    ann = tmp_path / "a.gff3"
    ann.write_text(GFF)
    out = tmp_path / "out.fa"
    res = extract_annotation_sequences(
        genome, ann, out,
        ExtractOptions(feature_types=frozenset({"gene"}), upstream=10, downstream=2),
    )
    recs = _read_fasta(out)
    # + strand: 10 left (clipped at 1), 2 right
    assert recs[0][1] == CHR1[0:22]
    # - strand: upstream is to the right
    assert recs[1][1] == _rc(CHR1[27:50])
    assert res.clipped == 1


def test_gtf_join_by_transcript(genome: Path, tmp_path: Path) -> None:
    ann = tmp_path / "a.gtf"
    ann.write_text(
        'chr2\tsrc\texon\t1\t3\t.\t+\t.\tgene_id "g1"; transcript_id "t1";\n'
        'chr2\tsrc\texon\t11\t13\t.\t+\t.\tgene_id "g1"; transcript_id "t1";\n'
        'chr2\tsrc\texon\t6\t8\t.\t+\t.\tgene_id "g2"; transcript_id "t2";\n'
    )
    out = tmp_path / "out.fa"
    extract_annotation_sequences(genome, ann, out, ExtractOptions(join_parts=True))
    recs = _read_fasta(out)
    # t1 (joined) is named by its outer span, t2 (one exon) by its interval
    assert [r[0].split()[0] for r in recs] == ["chr2:0-13(+)", "chr2:5-8(+)"]
    assert recs[0][1] == CHR2[0:3] + CHR2[10:13]
    assert recs[1][1] == CHR2[5:8]


def test_bed_and_bed12_and_chr_alias(genome: Path, tmp_path: Path) -> None:
    ann = tmp_path / "a.bed"
    ann.write_text(
        "track name=x\n"
        "chr1\t0\t5\tfirst\t0\t-\n"
        "2\t0\t20\tblocks\t0\t+\t0\t20\t0\t2\t3,4,\t0,10,\n"  # 2 -> chr2
        "chr1\t10\t12\n"
    )
    assert scan_annotation(ann).type_counts == {BED_TYPE: 3}
    out = tmp_path / "out.fa"
    extract_annotation_sequences(genome, ann, out, ExtractOptions())
    recs = _read_fasta(out)
    assert recs[0][0].split()[:3] == ["chr1:0-5(-)", "BED", "first"] and recs[0][1] == _rc(CHR1[0:5])
    assert recs[1][1] == CHR2
    assert recs[2][0].split() == ["chr1:10-12(+)", "BED"] and recs[2][1] == CHR1[10:12]
    extract_annotation_sequences(genome, ann, out, ExtractOptions(join_parts=True))
    recs = _read_fasta(out)
    assert recs[1][1] == CHR2[0:3] + CHR2[10:14]


def test_gzip_genome_and_annotation(genome: Path, tmp_path: Path) -> None:
    gz = tmp_path / "genome.fa.gz"
    gz.write_bytes(gzip.compress(genome.read_bytes()))
    ann = tmp_path / "a.gff3.gz"
    ann.write_bytes(gzip.compress(GFF.encode()))
    assert is_extractable_annotation(ann)
    out = tmp_path / "out.fa"
    res = extract_annotation_sequences(
        gz, ann, out,
        ExtractOptions(feature_types=frozenset({"gene"}), name_key=NAME_LOCATION),
    )
    recs = _read_fasta(out)
    assert res.written == 2
    assert recs[0][0] == "chr1:4-20(+) gene"
    assert recs[1][1] == _rc(CHR1[29:40])


def test_duplicate_names_are_numbered(genome: Path, tmp_path: Path) -> None:
    ann = tmp_path / "d.bed"
    ann.write_text("chr1\t0\t3\tdup\nchr1\t0\t3\tdup\n")
    out = tmp_path / "out.fa"
    extract_annotation_sequences(genome, ann, out, ExtractOptions())
    assert [r[0].split()[0] for r in _read_fasta(out)] == ["chr1:0-3(+)", "chr1:0-3(+)_2"]


def test_errors(genome: Path, tmp_path: Path) -> None:
    ann = tmp_path / "a.gff3"
    ann.write_text("chrX\tsrc\tgene\t1\t5\t.\t+\t.\tID=x\n")
    out = tmp_path / "out.fa"
    with pytest.raises(AnnotationExtractError, match="sequence names"):
        extract_annotation_sequences(genome, ann, out, ExtractOptions())
    assert not out.exists() and not (tmp_path / "out.fa.part").exists()
    with pytest.raises(AnnotationExtractError, match="No features match"):
        extract_annotation_sequences(
            genome, ann, out, ExtractOptions(feature_types=frozenset({"CDS"}))
        )
    empty = tmp_path / "e.gff"
    empty.write_text("# nothing\n")
    with pytest.raises(AnnotationExtractError, match="No features"):
        scan_annotation(empty)


def test_helpers() -> None:
    assert parse_filter_values("a, b;c\n d") == ("a", "b", "c", "d")
    opts = ExtractOptions(feature_types=frozenset({"CDS"}), join_parts=True, upstream=100)
    assert default_output_name(Path("x/genes.gff3.gz"), opts) == "genes_CDS_joined_flank100-0.fa"


def test_feature_past_sequence_end_is_skipped_like_bedtools(genome: Path, tmp_path: Path) -> None:
    ann = tmp_path / "p.bed"
    ann.write_text("chr2\t10\t25\tpast\t0\t+\nchr2\t0\t5\tok\t0\t+\n")  # chr2 is 20 bp
    out = tmp_path / "out.fa"
    res = extract_annotation_sequences(genome, ann, out, ExtractOptions())
    assert res.beyond_end == 1
    assert [r[0].split()[2] for r in _read_fasta(out)] == ["ok"]
    # with flanks it is cut at the end instead (bedtools slop, then getfasta)
    res = extract_annotation_sequences(genome, ann, out, ExtractOptions(upstream=1))
    assert res.beyond_end == 0
    assert _read_fasta(out)[0][1] == CHR2[9:20]


def test_soft_mask_and_iupac_reverse_complement_like_bedtools(tmp_path: Path) -> None:
    g = tmp_path / "g.fa"
    g.write_text(">c\nACGTRYKMSWBDHVNacgtrykmswbdhvn\n")
    ann = tmp_path / "a.bed"
    ann.write_text("c\t0\t30\tall\t0\t-\n")
    out = tmp_path / "out.fa"
    extract_annotation_sequences(g, ann, out, ExtractOptions())
    # bedtools getfasta -s output for the same line
    assert _read_fasta(out)[0][1] == "nbdhvwskmryacgtNBDHVWSKMRYACGT"


def test_gene_type_groups(tmp_path: Path) -> None:
    from repeatviewer.backends.annotation_extract import gene_type_groups, types_for_groups

    ann = tmp_path / "g.gff3"
    ann.write_text(
        "c\ts\tgene\t1\t9\t.\t+\t.\tID=g\n"
        "c\ts\tmRNA\t1\t9\t.\t+\t.\tID=t;Parent=g\n"
        "c\ts\tlnc_RNA\t1\t9\t.\t+\t.\tID=l;Parent=g\n"
        "c\ts\tfive_prime_UTR\t1\t2\t.\t+\t.\tParent=t\n"
        "c\ts\tCDS\t3\t9\t.\t+\t0\tParent=t\n"
        "c\ts\tLTR_retrotransposon\t1\t9\t.\t+\t.\tID=te\n"
    )
    s = scan_annotation(ann)
    groups = {k: n for k, _label, n, _t in gene_type_groups(s)}
    te = tmp_path / "te.gff3"
    te.write_text("c\ts\tLTR_retrotransposon\t1\t9\t.\t+\t.\tID=a\n"
                  "c\ts\trepeat_region\t1\t9\t.\t+\t.\tID=b\n"
                  "c\ts\trepeat_region\t2\t9\t.\t+\t.\tID=c\n")
    st = scan_annotation(te)
    raw = {k: n for k, _l, n, _t in gene_type_groups(st)}
    assert raw == {"type:LTR_retrotransposon": 1, "type:repeat_region": 2}
    assert types_for_groups(st, {"type:repeat_region"}) == frozenset({"repeat_region"})
    assert groups == {"gene": 1, "transcript": 2, "cds": 1, "five_prime_utr": 1}
    assert types_for_groups(s, {"transcript"}) == frozenset({"mRNA", "lnc_RNA"})


def test_extracted_sequences_can_be_extended(genome: Path, tmp_path: Path) -> None:
    """Names are chrom:start-end(strand), which MSA Extend reads."""
    from repeatviewer.backends.gui_functions import extend_sequences_by_header

    ann = tmp_path / "a.gff3"
    ann.write_text(GFF)
    out = tmp_path / "out.fa"
    extract_annotation_sequences(
        genome, ann, out, ExtractOptions(feature_types=frozenset({"gene", "CDS"}))
    )
    ext = tmp_path / "ext.fa"
    sizes = {"chr1": len(CHR1), "chr2": len(CHR2)}
    n, kept = extend_sequences_by_header(str(out), str(genome), 3, 2, sizes, str(ext))
    assert kept == [] and n == len(_read_fasta(out))
    recs = dict(_read_fasta(ext))
    assert recs["chr1:1-22(+) gene gene1"] == CHR1[1:22]  # 3 left, 2 right; type kept
    assert recs["chr1:27-43(-) gene gene2"] == _rc(CHR1[27:43])  # (-): mirrored
    # Extending by 0 gives back exactly the extracted sequence.
    same = tmp_path / "same.fa"
    extend_sequences_by_header(str(out), str(genome), 0, 0, sizes, str(same))
    assert [r[1] for r in _read_fasta(same)] == [r[1] for r in _read_fasta(out)]


# ---------------------------------------------------------------- BLAST input

BLAST6 = (
    "q1\tchr1\t100.000\t16\t0\t0\t1\t16\t5\t20\t1e-5\t30\n"   # + strand
    "q2\tchr1\t100.000\t11\t0\t0\t1\t11\t40\t30\t1e-4\t22\n"  # - strand (sstart > send)
    "q3\tchr2\t100.000\t5\t0\t0\t1\t5\t1\t5\t1e-2\t10\n"
)


def test_blast_table_is_an_input(genome: Path, tmp_path: Path) -> None:
    from repeatviewer.backends.annotation_extract import FORMAT_BLAST, annotation_format

    table = tmp_path / "hits_bn.txt"
    table.write_text(BLAST6)
    assert is_extractable_annotation(table) and annotation_format(table) == FORMAT_BLAST
    summary = scan_annotation(table)
    assert summary.has_coordinates and summary.feature_count == 3
    out = tmp_path / "out.fa"
    extract_annotation_sequences(genome, table, out, ExtractOptions())
    recs = _read_fasta(out)
    assert [r[0] for r in recs] == [
        "chr1:4-20(+) BLAST_hit q1",
        "chr1:29-40(-) BLAST_hit q2",
        "chr2:0-5(+) BLAST_hit q3",
    ]
    assert recs[0][1] == CHR1[4:20] and recs[1][1] == _rc(CHR1[29:40])
    assert default_output_name(table, ExtractOptions()) == "hits_bn_hits.fa"
    # whole subjects, once each, named by location so Extend still works
    whole = ExtractOptions(whole_sequences=True)
    extract_annotation_sequences(genome, table, out, whole)
    assert _read_fasta(out) == [
        (f"chr1:0-{len(CHR1)}(+) BLAST_subject", CHR1),
        (f"chr2:0-{len(CHR2)}(+) BLAST_subject", CHR2),
    ]
    assert default_output_name(table, whole) == "hits_bn_subjects.fa"
    # filter by query
    extract_annotation_sequences(
        genome, table, out, ExtractOptions(filter_key="query", filter_values=("q3",))
    )
    assert [r[0].split()[0] for r in _read_fasta(out)] == ["chr2:0-5(+)"]


def test_blast_sam_needs_whole_subjects(genome: Path, tmp_path: Path) -> None:
    sam = tmp_path / "hits.sam"
    sam.write_text(
        "@HD\tVN:1.2\n@PG\tID:0\tPN:blastn\n"
        "Subject_2\t0\tQuery_1\t1\t255\t5M\t*\t0\t0\t*\t*\n"   # 2nd sequence: chr2
        "BL_ORD_ID:0\t0\tQuery_1\t1\t255\t5M\t*\t0\t0\t*\t*\n"  # 1st sequence: chr1
    )
    assert not scan_annotation(sam).has_coordinates
    out = tmp_path / "out.fa"
    with pytest.raises(AnnotationExtractError, match="Whole subject"):
        extract_annotation_sequences(genome, sam, out, ExtractOptions())
    extract_annotation_sequences(genome, sam, out, ExtractOptions(whole_sequences=True))
    assert [r[0].split(":")[0] for r in _read_fasta(out)] == ["chr2", "chr1"]
    assert all(r[0].endswith("(+) BLAST_subject") for r in _read_fasta(out))
