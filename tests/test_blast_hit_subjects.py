"""Subject names from every BLAST+ output format (backends/blast_hit_subjects.py)."""

from __future__ import annotations

import gzip
import os
import random
import subprocess
from pathlib import Path

import pytest

from repeatviewer.backends.blast_hit_subjects import (
    FMT_CSV,
    FMT_JSON,
    FMT_PAIRWISE,
    FMT_SAM,
    FMT_TABULAR,
    FMT_TABULAR_COMMENTED,
    FMT_XML,
    FMT_XML2,
    BlastOutputError,
    iter_blast_hits,
    looks_like_blast_output,
    read_blast_subject_ids,
    resolve_ordinal_ids,
)

WANT = ["ctg2", "ctg4", "ctg1"]
# Subject positions of those hits in the real-BLAST test (1-based, strand).
REGIONS = [("ctg2", 101, 700, "+"), ("ctg4", 1001, 1500, "+"), ("ctg1", 201, 600, "-")]

TAB = (
    "q1\tctg2\t100.000\t600\t0\t0\t1\t600\t101\t700\t0.0\t1109\n"
    "q2\tctg4\t100.000\t500\t0\t0\t1\t500\t1001\t1500\t0.0\t924\n"
    "q2\tctg1\t100.000\t402\t0\t0\t499\t900\t199\t600\t0.0\t743\n"
    "q2\tctg4\t90.000\t50\t5\t0\t1\t50\t1\t50\t1e-5\t60\n"
)

SAMPLES = {
    "t.out": (TAB, FMT_TABULAR),
    "t.csv": (TAB.replace("\t", ","), FMT_CSV),
    "c.txt": (
        "# BLASTN 2.16.0+\n# Query: q1\n# Database: db\n"
        "# Fields: query acc.ver, subject acc.ver, % identity, evalue\n"
        "# 1 hits found\nq1\tctg2\t100.000\t0.0\n"
        "# BLASTN 2.16.0+\n# Query: q2\n# Database: db\n"
        "# Fields: query acc.ver, subject acc.ver, % identity, evalue\n"
        "# 2 hits found\nq2\tctg4\t100.000\t0.0\nq2\tctg1\t100.000\t0.0\n"
        "# BLAST processed 2 queries\n",
        FMT_TABULAR_COMMENTED,
    ),
    "h_bn.txt": (
        "qseqid\tsseqid\tpident\tlength\tmismatch\tgapopen\tqstart\tqend\tsstart\t"
        "send\tevalue\tbitscore\n" + TAB,
        FMT_TABULAR,
    ),
    "swap.tsv": ("sseqid\tqseqid\tevalue\nctg2\tq1\t0\nctg4\tq2\t0\nctg1\tq2\t0\n", FMT_TABULAR),
    "custom.out": (
        "q1\tctg2\t100.000\t600\t1\t600\t101\t700\t0.0\t1109\tctg2 some words\n"
        "q2\tctg4\t100.000\t500\t1\t500\t1001\t1500\t0.0\t924\tctg4 some words\n"
        "q2\tctg1\t100.000\t402\t499\t900\t199\t600\t0.0\t743\tctg1 some words\n",
        FMT_TABULAR,
    ),
    "p.txt": (
        "BLASTN 2.16.0+\n\nQuery= q1\n\nLength=600\n"
        "                                                                      Score     E\n"
        "Sequences producing significant alignments:                          (Bits)  Value\n\n"
        "ctg2 some description words len=3000                                  1109    0.0\n\n\n"
        "> ctg2 some description words len=3000\nLength=3000\n\n"
        "Query= q2\n\nSequences producing significant alignments:\n\n"
        "ctg4 some description words                                           924     0.0\n"
        "ctg1 some description words                                           743     0.0\n\n\n"
        "> ctg4 some description words\nLength=3000\n\n> ctg1 some description words\n",
        FMT_PAIRWISE,
    ),
    "a.xml": (
        '<?xml version="1.0"?>\n<BlastOutput>\n<BlastOutput_iterations>\n'
        "<Iteration><Iteration_hits>\n"
        "<Hit><Hit_num>1</Hit_num><Hit_id>gnl|BL_ORD_ID|1</Hit_id>"
        "<Hit_def>ctg2 some words</Hit_def></Hit>\n"
        "</Iteration_hits></Iteration>\n<Iteration><Iteration_hits>\n"
        "<Hit><Hit_id>ctg4</Hit_id><Hit_def>ctg4 some words</Hit_def></Hit>\n"
        "<Hit><Hit_id>Subject_1</Hit_id><Hit_def>ctg1 some words</Hit_def></Hit>\n"
        "</Iteration_hits></Iteration>\n</BlastOutput_iterations>\n</BlastOutput>\n",
        FMT_XML,
    ),
    "b.xml": (
        '<?xml version="1.0"?>\n<BlastXML2 xmlns="http://www.ncbi.nlm.nih.gov">\n'
        "<Hit><description><HitDescr><id>gnl|BL_ORD_ID|1</id><title>ctg2 a</title>"
        "</HitDescr></description></Hit>\n"
        "<Hit><description><HitDescr><id>ctg4</id></HitDescr></description></Hit>\n"
        "<Hit><description><HitDescr><id>ctg1</id></HitDescr></description></Hit>\n"
        "</BlastXML2>\n",
        FMT_XML2,
    ),
    "j.json": (
        '{"BlastOutput2": [{"report": {"results": {"search": {"hits": ['
        '{"num": 1, "description": [{"id": "gnl|BL_ORD_ID|1", "title": "ctg2 w"}]}]}}}},'
        '{"report": {"results": {"search": {"hits": ['
        '{"description": [{"id": "ctg4", "title": "ctg4 w"}]},'
        '{"description": [{"id": "ctg1", "title": "ctg1 w"}]}]}}}}]}\n',
        FMT_JSON,
    ),
    "s.sam": (
        "@HD\tVN:1.2\tSO:coordinate\tGO:reference\n@SQ\tSN:Query_1\tLN:600\n"
        "@PG\tID:0\tVN:2.16.0+\tPN:blastn\n"
        "ctg2\t0\tQuery_1\t1\t255\t600M\t*\t0\t0\t*\t*\n"
        "ctg4\t0\tQuery_2\t1\t255\t500M\t*\t0\t0\t*\t*\n"
        "ctg1\t0\tQuery_2\t499\t255\t402M\t*\t0\t0\t*\t*\n",
        FMT_SAM,
    ),
}


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_formats(tmp_path: Path, name: str) -> None:
    text, fmt = SAMPLES[name]
    path = tmp_path / name
    path.write_text(text)
    result = read_blast_subject_ids(path)
    assert result.format == fmt
    assert result.ids == WANT
    assert looks_like_blast_output(path)


def test_gzip_and_not_blast(tmp_path: Path) -> None:
    gz = tmp_path / "t.out.gz"
    gz.write_bytes(gzip.compress(TAB.encode()))
    assert read_blast_subject_ids(gz).ids == WANT
    rm = tmp_path / "x.out"  # RepeatMasker .out is not BLAST
    rm.write_text(
        "   SW  perc perc perc  query      position in query    matching   repeat\n"
        "score  div. del. ins.  sequence    begin     end    (left)    repeat  class/family\n\n"
        "  463   1.3  0.0  0.0  chr1        10001    10468 (248945954) +  (TAACCC)n "
        "Simple_repeat  1  468  (0)  1\n"
    )
    assert not looks_like_blast_output(rm)
    with pytest.raises(BlastOutputError, match="does not look like BLAST"):
        read_blast_subject_ids(rm)
    empty = tmp_path / "e_bn.txt"
    empty.write_text("")
    with pytest.raises(BlastOutputError, match="empty"):
        read_blast_subject_ids(empty)
    fasta = tmp_path / "x.txt"
    fasta.write_text(">a\nACGT\n")
    assert not looks_like_blast_output(fasta)


def test_sam_ordinals_resolved_from_subject_fasta(tmp_path: Path) -> None:
    fa = tmp_path / "subj.fa"
    fa.write_text("".join(f">ctg{i} d\nACGT\n" for i in range(1, 6)))
    sam = tmp_path / "o.sam"
    sam.write_text(
        "@HD\tVN:1.2\n"
        "BL_ORD_ID:1\t0\tQuery_1\t1\t255\t4M\t*\t0\t0\t*\t*\n"
        "Subject_4\t0\tQuery_2\t1\t255\t4M\t*\t0\t0\t*\t*\n"
        "BL_ORD_ID:0\t0\tQuery_2\t1\t255\t4M\t*\t0\t0\t*\t*\n"
    )
    result = read_blast_subject_ids(sam)
    assert result.ordinals
    assert resolve_ordinal_ids(result, fa).ids == WANT


def _bundled_blast() -> tuple[Path, Path] | None:
    import platform

    blast_dir = Path(__file__).resolve().parents[1] / "repeatviewer" / "backends" / "blast"
    suffix = {"Linux": "_linux", "Darwin": "_mac"}.get(platform.system())
    if suffix is None:
        return None
    blastn, makedb = blast_dir / f"blastn{suffix}", blast_dir / f"makeblastdb{suffix}"
    if not (blastn.is_file() and makedb.is_file() and os.access(blastn, os.X_OK)):
        return None
    return blastn, makedb


@pytest.mark.skipif(_bundled_blast() is None, reason="bundled BLAST not available")
def test_real_blast_every_outfmt(tmp_path: Path) -> None:
    blastn, makedb = _bundled_blast()  # type: ignore[misc]
    rng = random.Random(3)
    subs = {f"ctg{i}": "".join(rng.choice("ACGT") for _ in range(3000)) for i in range(1, 6)}
    subj = tmp_path / "subj.fa"
    subj.write_text("".join(f">{n} some description words\n{s}\n" for n, s in subs.items()))
    query = tmp_path / "q.fa"
    rc = str.maketrans("ACGT", "TGCA")
    query.write_text(
        ">q1\n" + subs["ctg2"][100:700] + "\n>q2\n"
        + subs["ctg4"][1000:1500] + subs["ctg1"][200:600][::-1].translate(rc) + "\n"
    )
    subprocess.run([str(makedb), "-in", str(subj), "-dbtype", "nucl", "-out",
                    str(tmp_path / "db")], check=True, capture_output=True)
    for outfmt in ("0", "1", "3", "5", "6", "7", "10", "13", "14", "15", "16", "17",
                   "6 qseqid sseqid pident length evalue bitscore stitle",
                   "7 qseqid saccver evalue"):
        for target in (["-db", str(tmp_path / "db")], ["-subject", str(subj)]):
            out = tmp_path / f"o_{outfmt.replace(' ', '_')}_{target[0][1:]}.out"
            subprocess.run([str(blastn), "-query", str(query), *target, "-outfmt", outfmt,
                            "-out", str(out)], check=True, capture_output=True)
            result = resolve_ordinal_ids(read_blast_subject_ids(out), subj)
            assert result.ids == WANT, (outfmt, target[0], result.ids)
            assert looks_like_blast_output(out)
            hits = [(h.subject, h.start, h.end, h.strand) for h in iter_blast_hits(out)]
            if any(h[1] for h in hits):  # formats with subject positions
                assert hits == REGIONS, (outfmt, target[0], hits)
