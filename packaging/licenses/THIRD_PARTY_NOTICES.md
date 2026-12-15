# Third-party notices

RepeatViewer is free software, licensed under the GNU General Public License,
version 3 or later (see `LICENSE`). The prebuilt packages also contain the
third-party software listed below, each under its own licence.

## Qt and Qt for Python (PySide6, Shiboken6)

The packages include the Qt libraries and PySide6 / Shiboken6 from
The Qt Company Ltd., used under the GNU Lesser General Public License,
version 3 (see `LGPL-3.0.txt` in this folder; the LGPL adds permissions to the
GNU GPL v3, whose text is in `LICENSE`).

- Source code: https://download.qt.io/official_releases/QtForPython/ and
  https://code.qt.io/cgit/pyside/pyside-setup.git/ , Qt: https://download.qt.io/
- The Qt and PySide6 libraries are shipped as separate shared libraries in the
  package and can be replaced with compatible versions you build yourself.

## Other components

The packages also bundle Python and the Python packages listed under
`dependencies` in `pyproject.toml` (Biopython, NumPy, pandas, matplotlib, Plotly,
scikit-learn, pysam, pyhmmer, primer3-py and others), plus command-line tools in
`repeatviewer/backends` (BLAST+, MAFFT, MUSCLE, IQ-TREE, minimap2, AliView).
Each is distributed under its own licence; see the project page of each tool.
