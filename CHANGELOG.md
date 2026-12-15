# Changelog

All notable changes to RepeatViewer. Versions follow
[semantic versioning](https://semver.org/). Prebuilt packages for each version
are on the [Releases](https://github.com/qjiangzhao/RepeatViewer/releases) page.

## [Unreleased]

### Changed

- The Sanger view no longer shades the low-quality ends; the good region is still
  given in the summary line.

## [1.3.0] - Unreleased

### New

- **Sanger results in Preview.** ABI `.ab1` and SCF `.scf` chromatograms show the
  four fluorescence traces with base calls, a Phred quality bar for every base
  (below Q20 marked red) and the low-quality ends shaded (Mott trimming), with a
  summary of length, quality and the good region. Phred `.phd.1` files show the
  calls and quality; a facility's `.seq` / `.fas` open as FASTA and `.qual` as text.
  Zoom with the slider, pinch or Shift+scroll; − / + change the peak height; view
  the reverse complement, find bases, copy a selection, and save the read or its
  good region as FASTA or FASTQ.
- **Align a Sanger read to a reference.** Align → the reference genome, a Manage
  Database genome or any FASTA: the read is found on either strand (reverse-primer
  reads are flipped), the reference is drawn above the base calls with mismatches,
  Ns and gaps highlighted, and ◀ ▶ step through the differences. Align Several
  Reads of One Clone opens them together in the contig view, with consensus and
  variants.
- **Extract Sequences from GFF/GTF/BED/BLAST** (Sequence menu, or right-click an
  annotation or BLAST file). Cuts feature sequences out of the reference genome
  with strand-aware flanks and optional joining of exon / CDS / UTR pieces. Output
  matches `bedtools getfasta -s` (and `-split`). BLAST output in any `-outfmt`
  (tabular 6/7/10, text 0–4, XML 5/14/16, JSON 13/15, SAM 17) gives either the hit
  regions or the whole subject sequences. Works on plain, gzip and bgzip genomes.
- **File → Search Files…** (⇧⌘F on macOS, Ctrl+Shift+F elsewhere): finds any file or folder in the
  workspace by name as you type, from an in-memory index, and selects it in the
  Folders and Files panels.
- **Help → Keyboard Shortcuts**: one table with every shortcut in the app.
- **Mapping: choose the database.** The Map to Reference window can map against
  any genome in Manage Database, not only the current reference.
- Tool windows (BLAST, Align, Dotplot, TE-Aid, Tree, Mapping, Samtools, Extract)
  now list the files selected in the Files panel under "Use selected files".
- Hovering a sequence in the Annotation overview shows its name and details.
- Preview opens aligned FASTA (`.afa`, `.mfa`, and FASTA `.aln` from MAFFT/MUSCLE,
  also gzipped) in the alignment view; Clustal `.aln` opens as text. `.fna`, `.ffn`
  and `.fsa` are recognised as FASTA.
- Warnings when adding a folder that is already in the Folders panel (or a
  subfolder or parent of one), and when a new folder name contains spaces.

### Faster

- TE structural feature detection (LTR / TIR / tandem repeats) is much faster,
  and batch annotation spreads the work over the available threads.
- MSA cleaning (remove gappy columns, crop ends by gap or divergence) uses new
  NumPy code paths that give the same result many times faster.
- Large alignments load faster in the Annotation view; features are mapped
  between alignment columns and ungapped sequence coordinates.

### Improved

- Split view and duplicate preview windows are easier to use, with extra
  preview controls and icons.
- Curation runs keep the chosen reference genome.

### Fixed

- BLAST, Repeat Quantify and terminal-repeat detection failed when file paths
  were long.
- minimap2 mapping could write several output files for one run.
- Dotplot of two sequences was built incorrectly.
- `pip install -e .` failed on Windows and macOS with "No module named
  'repeatviewer.cli'; 'repeatviewer' is not a package". The launcher script
  `RepeatViewer.py` in the repository root shadowed the `repeatviewer` package on
  case-insensitive file systems. It is gone: start RepeatViewer from source with
  `repeatviewer` or `python -m repeatviewer`.

### Documentation and packaging

- RepeatViewer is now licensed under the GNU General Public License v3 or later
  (`LICENSE`). The prebuilt packages include the licence and the Qt / PySide6
  LGPL notices in a `licenses` folder.
- README: prebuilt packages first; source installs now come from the GitHub
  repository (`git clone` or `pip install git+https://…`) instead of the release
  archives.
- bioRxiv citation added to the README, website and user manual; user manual
  brought up to date (installation, sequences, alignments, annotations).
- GitHub Actions builds every release for Windows (x64), macOS (Apple Silicon and
  Intel) and Linux (x86_64), checks that `pip install -e .` works on all three
  systems, and takes the release notes from this changelog.

## [1.2.0] - 2026-11-21

See the [v1.2.0 release](https://github.com/qjiangzhao/RepeatViewer/releases/tag/v1.2.0).
