# Sequences

## Viewing a sequence

Click a FASTA file with one sequence. Preview shows three sub-tabs.

### Text

The sequence as text, with its length and GC content in the status line. Use
**Actions → Edit text** to change it in place and **Actions → Save text** to
save. The font size is set in **File → Setting → General → Files & preview**.

![The Text view.](img/preview_text.png)

### Overview

A map of the sequence: a ruler, the bases (coloured, readable when you zoom
in), and the annotations as arrows in tracks. LTRs, TIRs, TSDs, ORFs, domains
and tandem repeats each have their own colour.

![The Overview of an LTR retrotransposon: LTRs (red), TSDs (blue ends), domains (blue arrows) and the gag-pol ORF (green).](img/annotation_view.png)

The bar above the map:

- **− / +** and the slider zoom; **Fit** shows the whole sequence.
- **Position … to …** shows the selected range; type numbers to select a range,
  **Select** selects it.
- **Length** and **GC** of the sequence.

Click a feature to select it; drag on the ruler to select a range;
double-click a position to zoom in to the bases. Hover a feature for its
details.

The side panel on the right has five tabs (click a tab again to hide the panel):

| Tab | Holds |
|-----|-------|
| **Display** | What is drawn and how: tracks, colours, sizes |
| **Annotation** | Feature detection, similarity annotation, manual features, transfer, Delete, Restore, Export, Save (see [Annotations](06-annotations.md)) |
| **Find** | Motif search in this sequence (see [Find](04-interface.md#find-and-go-to)) |
| **Others** | Reserved for extra options |
| **Primers** | Primers on this sequence and PCR (see [Primers and PCR](12-primers.md)) |

![The Display tab of the side panel.](img/rail_display.png)

**Display** has three sections:

- **Tracks**: **Show complement** (the second strand under the first), **Show
  translation** (amino acids in the reading frames you choose), **Split
  annotation by source** (one track per program or file that made the
  features), and **Displayed annotations**: **All**, then one tick per feature type in
  its colour (LTR, ORF, TSD, PBS, domain …). **Setting** chooses the colour of
  each type.
- **Color**: the colour scheme for bases (**Nucleotide**) and amino acids
  (**Protein**, for example Clustal).
- **Size**: font sizes of base and amino-acid letters, annotation labels and
  the ruler, and the thickness and spacing of annotation arrows.

### Dotplot (Self)

The sequence against itself. The main diagonal is the sequence matching
itself. Short diagonals parallel to it in the corners are direct terminal
repeats (LTRs); short lines at right angles are inverted repeats (TIRs);
blocks of parallel lines are tandem repeats.

![The self dotplot of the demo element.](img/dotplot_self.png)

In the **Display** panel: **Word size** (length of exact matches drawn;
smaller finds more and is noisier), **Line width**, **Show reverse** (inverted
matches) and **X** / **Y** ranges with **View** to zoom to a region.
**Export** saves the plot as a figure. Zooming and moving never recalculate the
plot; only a new word size does.

## Several sequences in one file

A FASTA with several records opens as an overview: one row per record, with the
record names on the left and their annotations on the right, all on one ruler.
Click a row to select a record; the side panel then works on that record.

![A multi-FASTA overview of 24 satellite monomers.](img/multi_fasta.png)

To work on one record by itself, right-click the file and choose **Separate
Sequence into N Files** (or **Folders**), or extract the records you want (see
below).

An aligned FASTA (all rows the same length, with gaps) opens in the alignment
viewer instead; see [Alignments](08-alignments.md#the-alignment-viewer).

## Large genomes and compressed files

A FASTA larger than 1 GB (256 MB when gzipped) does not load at once. Preview shows its **sequences** instead: the file is indexed once (a `.fai` next to it, the same index samtools writes; a progress bar shows how far it is) and every sequence is listed with its length and its number of saved annotations. Only the part you open is read from disk, so a 4 GB genome opens in seconds after the first index.

- **Double-click** a sequence: up to 100 Mb opens whole, a longer one opens its first 5 Mb.
- **Region**: type `scaffold_5:120,000,000-125,000,000`, a name alone (the whole sequence) or `1000-2000` (the selected sequence), then **Open Region**. At most 100 Mb.
- **Open Region** and **Open Whole Sequence** write the part next to the genome as `<genome>_<name>_<start>-<end>.fa` (whole sequence: `<genome>_<name>.fa`) and open it. The header keeps the genome positions (`>scaffold_5:120000001-125000000 from Csat_v1.fa.gz`). Opening the same region again reuses the file.
- **Extract to File** writes the region to a name you choose.

Compressed files: every FASTA name ending in `.gz` or `.bgz` (`.fa.gz`, `.fasta.gz`, `.fna.gz` ...) opens like the plain file, and compressed text files (`.gff3.gz`, `.tsv.gz` ...) open as text. A **bgzip** file (made by `bgzip` or `samtools`) opens regions as fast as a plain file (index `.fai` + `.gzi` next to it). A plain **gzip** file has to be read from its start for every region; Preview then offers **Convert to bgzip**, which writes `<name>_bgzip.fa.gz` once.

> **Tip.** `.fna`, `.ffn`, `.fsa`, `.afa` and `.mfa` files are FASTA too.

## Sequence operations

The **Sequence** menu holds operations that make new FASTA files.

### New Sequence

Type or paste a sequence, give it a name (required), a description and an
organism, choose **Nucleotide (DNA)** or **Protein**, and click **OK**. The file
is written into the current folder (`.fa` for DNA, `.faa` for protein).

![New Sequence.](img/new_sequence.png)

### Combine Sequences to One File

Select several FASTA files and merge them into one multi-FASTA, for example to
put curated consensus sequences together into a library.

### Extract Sequences from File

Picks records out of a multi-FASTA.

![Extract Sequences: tick the records to extract.](img/extract_sequences.png)

- **Pick from list**: tick records (filter by name, **Select all**,
  **Select none**).
- **From ID list**: give a text file with one name per line. Large files are
  read in the background.
- **Write all selected into one file**: one output (`<name>_extr.fa`) or one
  file per record.
- **Copy annotations for extracted sequences**: the features of each record go
  with it.

### Extract Sequences from GFF/GTF/BED/BLAST

One window cuts sequences out of a genome from an annotation (GFF3, GTF, BED)
or from BLAST output. Choose it from the Sequence menu, or right-click one of
those files and choose **Extract Sequences…**. The genome opens on the Manage
Database reference genome (for RepeatViewer BLAST results, on the FASTA the
search ran against); **Manage Database** under it adds or picks another one.

Every sequence has the same fixed name: `chrom:start-end(strand) type name`,
for example `>chr1:999-2500(+) gene AT1G01010`. The location has a 0-based
start, the same as `bedtools getfasta -s`, so **MSA Extend** can extend every
record and keeps the type and name. The name is the feature's ID (else Name,
transcript_id or gene_id; BED: the name column; BLAST: the query). Joined
transcripts give their outer span and `joined=N`; extending one returns the
genomic region. Whole BLAST subjects are `contig:0-length(+) BLAST_subject`.
A repeated location gets `_2`, `_3`. Output matches
bedtools: minus-strand features are reverse-complemented, flanks stop at
sequence ends like `bedtools slop`, joined pieces match `getfasta -split`.

| Setting | Meaning |
|---------|---------|
| Feature types | Gene, Transcript, Exon, CDS, UTR found in the file; files without gene features list their own types |
| BLAST hits | **Hit regions** (the aligned part of each subject) or **Whole subject sequences** (each subject hit, once) |
| Upstream / Downstream flank | Extra bases, strand aware |
| Join exon / CDS / UTR pieces | One spliced sequence per transcript |

BLAST output can be any `-outfmt`: tabular 6, 7 and 10 (any column order when
a `# Fields:` line or header row names the columns), text reports 0–4, XML 5,
14 and 16, JSON 13 and 15, and SAM 17. SAM and text reports 1–4 carry no
subject positions, so only whole subject sequences can be extracted from them.

### Reverse Complement

Writes `<name>_rc.fa`. Candidates are often built on the wrong strand; check
this before you curate the ends.

### ORF Prediction

Finds open reading frames and writes `<name>_orfs.fa`.

| Setting | Default | Meaning |
|---------|---------|---------|
| Min ORF length | 30 bp | Shortest ORF reported |
| Max ORF length | 10000 bp | Longest ORF reported |
| Add other start codons | none | Extra start codons besides ATG, for example `TTG, CTG` |
| Reading frames | all six | Which frames to search |

![ORF Prediction settings.](img/orf_prediction.png)

ORFs are also found by **Feature detection** in the Overview, which is usually
the better place to look at them.

### Translate

Writes the protein translation as `<name>_translated.faa`.

## Download from NCBI

**Tools → Download from NCBI** searches NCBI and downloads sequences, proteins
or whole genome assemblies into the current folder, like Geneious' NCBI search.

![Download from NCBI.](img/ncbi_download.png)

1. Choose the **Database**: Nucleotide, Protein or Genome Assembly.
2. Type accessions (separated by spaces, commas or new lines; they are found and
   ticked directly) or a search term. Entrez syntax works, for example
   `Crocus[Organism] AND satellite`. GCA_/GCF_ accessions switch to Genome
   Assembly by themselves.
3. Narrow the search with **Organism**, **Length**, **Molecule** and **RefSeq
   only**; click **Search**. Results load page by page as you scroll.
4. Tick the records you want, choose the **Format** and whether to save **One
   file** or **One file per record**, and click **Run**.

| Database | Formats |
|----------|---------|
| Nucleotide | FASTA (`.fa`), FASTA with NCBI annotations, GenBank (`.gb`) |
| Protein | FASTA (`.faa`), GenPept (`.gp`) |
| Genome Assembly | FASTA, optionally with the GFF3 annotation (`<name>.gff3`) |

**FASTA with NCBI annotations** turns NCBI's feature table into RepeatViewer
annotations, so the genes and features show in the Overview at once.

File names: one record → `<accession>.fa`; several in one file → named after
the search; genomes → `<GCA accession>_<assembly name>.fa`. If files with these
names exist, you are asked whether to overwrite or skip them.

Downloads run on their own, outside the normal job queue: each has its own
progress bar and **Stop** button in the status bar, and other tools keep
working. Further downloads wait in a queue.

On the **Options** tab, an NCBI API key raises the request limit from 3 to 10
per second, and the right-click action can download accessions copied to the
clipboard with the saved settings.
