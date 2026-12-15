# RepeatViewer

RepeatViewer is a cross-platform desktop application for **inspecting, annotating, curating, and visualizing** 
repetitive DNAs, especially transposable elements (TEs). It works on Linux, macOS, and Windows.


RepeatViewer is developed by Jiangzhao Qian and [Abdullah EI-nagish](https://github.com/aelnagish)



<p align="center">
  <a href="https://aelnagish.github.io/RepeatViewer/"><b>Website</b></a> ·
  <a href="#installation"><b>Install</b></a> ·
  <a href="docs/manual/"><b>User manual</b></a>
</p>

<p align="center">
  <img src="docs/assets/shots/main-window.webp" width="900" alt="RepeatViewer main window with folders, files and an annotated overview of sugar beet retrotransposons">
</p>

---

**Main features**

- Detect TE structural features (LTRs, TIRs, tandem repeats) and ORFs interactively
- Search user-defined protein, DNA, and HMM databases (e.g. Pfam, Dfam, REXdb, Repbase, CDD)
- Edit annotations visually and export GFF
- Run a one-click (or custom) consensus curation workflow
- Visualize TE sequences and genome-wide annotations (dot plots, abundance, divergence, density)
- Extract sequences from GFF/GTF/BED annotations or BLAST hits
- View Sanger chromatograms (`.ab1`, `.scf`) with base qualities, and check reads against a reference
- Extend the app with plugins, command wrappers, and workflows

---

## Installation

There are two ways to get RepeatViewer:

- **Prebuilt packages** (recommended): download, unpack and start. No Python needed.
- **Install from source**: install the latest code from the
  [GitHub repository](https://github.com/qjiangzhao/RepeatViewer) with Python and pip.
  Use this to develop RepeatViewer, or to get fixes before the next release.

### Prebuilt packages

Download the package for your system from the
[latest release](https://github.com/qjiangzhao/RepeatViewer/releases/latest).
The links below are for **v1.3.0**; older versions are on the
[Releases](https://github.com/qjiangzhao/RepeatViewer/releases) page.

| Platform | Download |
|----------|----------|
| **macOS** (Apple Silicon) | [RepeatViewer-1.3.0-macos-arm64.dmg](https://github.com/qjiangzhao/RepeatViewer/releases/download/v1.3.0/RepeatViewer-1.3.0-macos-arm64.dmg) |
| **macOS** (Intel) | [RepeatViewer-1.3.0-macos-x86_64.dmg](https://github.com/qjiangzhao/RepeatViewer/releases/download/v1.3.0/RepeatViewer-1.3.0-macos-x86_64.dmg) |
| **Windows** (64-bit) | [RepeatViewer-1.3.0-windows-x64.zip](https://github.com/qjiangzhao/RepeatViewer/releases/download/v1.3.0/RepeatViewer-1.3.0-windows-x64.zip) |
| **Linux** (x86_64) | [RepeatViewer-1.3.0-linux-x86_64.tar.gz](https://github.com/qjiangzhao/RepeatViewer/releases/download/v1.3.0/RepeatViewer-1.3.0-linux-x86_64.tar.gz) |

- **macOS:** open the `.dmg`, drag RepeatViewer to Applications, then launch it.
- **Windows:** unzip the archive and run `RepeatViewer.exe` (or the app shortcut inside).
- **Linux:** unpack the `.tar.gz` and run the `RepeatViewer` binary from the extracted folder.
  The build runs on glibc 2.28 or newer (RHEL/Rocky 8+, Ubuntu 20.04+, Debian 11+).

The packages are built for all three systems by
[GitHub Actions](https://github.com/qjiangzhao/RepeatViewer/actions/workflows/build.yml)
from the release tag. See [CHANGELOG.md](CHANGELOG.md) for what is new in each version
(1.3.0 adds the Sanger chromatogram viewer, sequence extraction from GFF/GTF/BED/BLAST,
file search and faster TE feature detection).

---

### Install from source

**Requirements:** Python **3.10 or later** and [git](https://git-scm.com/downloads).

Source installs come from the GitHub repository
([github.com/qjiangzhao/RepeatViewer](https://github.com/qjiangzhao/RepeatViewer)),
so you get the latest code on the `main` branch. Please do not use the
**Source code** archives attached to a release: they are snapshots for archiving
(for example on Zenodo) and do not receive fixes.

#### macOS and Linux

**1. Clone the repository**

```bash
git clone https://github.com/qjiangzhao/RepeatViewer.git
cd RepeatViewer
```

**2. Create an environment and install**

```bash
# Create and activate a conda environment (Python 3.10 or newer)
conda create -n repeatviewer "python>=3.10" -y
conda activate repeatviewer

# Install RepeatViewer from the cloned repository
pip install -e .
```

**Run:**

```bash
conda activate repeatviewer
repeatviewer
```

`python -m repeatviewer` works too.

**Update** to the latest code later:

```bash
cd RepeatViewer
git pull
pip install -e .
```

If you do not need a copy of the code, pip can install straight from GitHub
instead of steps 1 and 2 (inside the activated environment):

```bash
pip install "git+https://github.com/qjiangzhao/RepeatViewer.git"
```

**Optional RepeatMasker and FastGA** (only if you need those features, e.g.
Repeat Quantify or FastGA alignment):

```bash
conda activate repeatviewer
conda install -c bioconda -c conda-forge repeatmasker fastga -y
```

Then point RepeatViewer at this environment under
**File → Setting → External tools (conda)** (env name `repeatviewer`, or the
full path to the env).

---

#### Windows (from source)

Install with **native Windows Python** (not inside WSL). Use **PowerShell**
(Start → `PowerShell`, or Windows Terminal → PowerShell; not Command Prompt / WSL).
Place the source in a user-writable folder such as `Documents`, not under
`C:\Program Files`.

**1. Prerequisites**

- [Python 3.10 or later](https://www.python.org/downloads/) for Windows, from **python.org**.
  During setup, keep **"py launcher"** ticked and enable **"Add python.exe to PATH"**.
  Other Pythons on the same computer (from Rtools, MSYS2, Git for Windows, Cygwin) do not work:
  they create environments without a `Scripts` folder, and PySide6 cannot be installed in them.
  The steps below use the `py` launcher, which always picks a python.org Python.
- [Git for Windows](https://git-scm.com/download/win), or from PowerShell:
  ```powershell
  winget install -e --id Git.Git
  ```
- Microsoft Visual Studio Build Tools with the C++ workload are required to install orfipy, which is used as a dependency by this repository.
  The required build tools can be installed from a PowerShell terminal using:
  ```powershell
  winget install -e --id Microsoft.VisualStudio.BuildTools --override "--passive --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
  ```

Open a new PowerShell window after installing these, so it finds `git` and `py`.

**2. Clone the repository**

```powershell
cd $HOME\Documents
git clone https://github.com/qjiangzhao/RepeatViewer.git
cd RepeatViewer
```

No git? On the [repository page](https://github.com/qjiangzhao/RepeatViewer) use the
green **Code** → **Download ZIP** button, unzip it to `Documents`, and
`cd $HOME\Documents\RepeatViewer-main` instead. You then download a new ZIP to update.

Confirm you are in the right place (a `repeatviewer` folder and `pyproject.toml` should be listed):

```powershell
dir
```

Check that a python.org Python is available (this lists every Python the launcher can use):

```powershell
py -0p
```

If the command is not found or the list is empty, install Python from python.org first (step 1).

**3. Create a virtual environment and install with pip**

Always create a **virtual environment** first. It is the same idea as a named
conda env (`conda create -n ...`): an isolated place for packages. With venv, that
"name" is simply a **folder** next to the project, here `.venv`.

> **Do not name the environment `repeatviewer`.** The project already has a folder
> called `repeatviewer` that holds the program code. A venv with that name is written
> into the code folder, and deleting it deletes RepeatViewer itself.

Create the environment:

```powershell
py -3 -m venv .venv
```

Check it. This must print `win-amd64` (or `win-arm64`):

```powershell
.\.venv\Scripts\python.exe -c "import sysconfig; print(sysconfig.get_platform())"
```

If PowerShell says `.venv\Scripts\python.exe` does not exist, the environment was made by a
non-Windows Python (see step 1). Remove only the `.venv` folder (`Remove-Item -Recurse -Force .venv`),
install Python from python.org, and try again.

Install RepeatViewer:

```powershell
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e .
```

**Run**:

```powershell
.\.venv\Scripts\python.exe -m repeatviewer
```

These commands call the environment's Python directly, so no activation is needed.
If you prefer to activate it (then `repeatviewer` alone starts the app):

```powershell
.\.venv\Scripts\Activate.ps1
repeatviewer
```

If PowerShell blocks script activation, run once:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Each new PowerShell session starts in your home folder: `cd` into the RepeatViewer folder again
(step 2), then run or activate as above.

**Update** to the latest code later, from the RepeatViewer folder:

```powershell
git pull
.\.venv\Scripts\python.exe -m pip install -e .
```

**4. Optional — WSL2 + conda for RepeatMasker and FastGA**


This step is **optional**. Core RepeatViewer features (browse, annotate, BLAST,
align with bundled tools, most plots) work without it. Install WSL2 only if you
want **extra** Linux-only tools such as RepeatMasker and FastGA.

1. Install [WSL2](https://learn.microsoft.com/windows/wsl/install) (e.g. Ubuntu).
2. Inside the **WSL** terminal, install conda/mamba, then:

   ```bash
   conda create -n repeatviewer "python>=3.10" -y
   conda activate repeatviewer
   
   # Add the tools you need
   conda install -c bioconda -c conda-forge repeatmasker fastga -y
   ```

3. In RepeatViewer (the Windows app): **File → Setting → External tools (conda / WSL2)**
   → set `repeatviewer` (or the full path to that WSL env, e.g.
   `~/miniconda3/envs/repeatviewer`).
4. Click **Test** — status should show that WSL2 conda is used.

---

## Quick start

1. **Get example data** — download the TEtrimmer test files from
   [github.com/qjiangzhao/TEtrimmer/tree/main/tests](https://github.com/qjiangzhao/TEtrimmer/tree/main/tests)
   (use **Download raw file** for individual FASTAs, or clone/download the TEtrimmer
   repository ZIP and open the `tests` folder).
2. **Import the folder** — in RepeatViewer, drag the downloaded `tests` folder into
   the Folders panel (or add it via the folder context menu).
3. **Select a FASTA** — click a sequence in the Files panel; Preview opens Text /
   Annotation / Dotplot tabs.
4. **Define genome** — **File → Define genome** (single FASTA or pan-genome list)
   when you need BLAST or genome plots.
5. **Annotate** — run Auto annotation and/or Similarity annotation; edit features on
   the Annotation tab; **Save**.
6. **Curate** — run BLAST / Extend / Align / MSA clean / Consensus, or a saved workflow.
7. **Visualize** — Flexidot, TE abundance, divergence, density, or TE-Aid as needed.

Background jobs show progress in the status bar; **Stop** cancels the active task.

---

## Interface overview

| Panel | Purpose |
|-------|---------|
| **Folders** | Workspace roots and subfolders; back / forward / up; filter by name |
| **Files** | Sortable table (name, length, GC%, sequence count); multi-select; context actions |
| **Preview** | FASTA (Text · Annotation · Dotplot), HTML reports, alignments, PDFs, images |

---

## Documentation

| Guide | Contents |
|-------|----------|
| [User Manual](docs/manual/) | Illustrated manual: every tool, window and output ([PDF](docs/manual/RepeatViewer_User_Manual.pdf)); also under Help in the app |
| [Plugins](docs/PLUGINS.md) | Extending RepeatViewer with plugins |

---

## Citation

If you use RepeatViewer, please cite:

> Qian J, El-nagish A, Szatkowski S, Maiwald S, Sultana N, Costard D, Rudzinski A, Schmidt N, Heitkam T. 2026. RepeatViewer: a platform for explorative analysis of repetitive DNAs. bioRxiv, https://doi.org/10.64898/2026.11.23.768287

---

## License

RepeatViewer is free software: you can redistribute it and/or modify it under
the terms of the [GNU General Public License](LICENSE) as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version. It is distributed WITHOUT ANY WARRANTY; see the [LICENSE](LICENSE)
for details.

The prebuilt packages bundle Qt and PySide6 under the LGPL v3 and other
third-party tools under their own licences; see
[THIRD_PARTY_NOTICES](packaging/licenses/THIRD_PARTY_NOTICES.md).

---

## Project structure

```
RepeatViewer/
  repeatviewer/            # the app (start with `repeatviewer` or `python -m repeatviewer`)
    cli.py                 # command-line entry point
    main_window.py         # browser UI, menus, job runner
    project.py             # genome, pan-genome, database settings
    backends/              # analysis engines (BLAST, TE-Aid, Flexidot, …)
    views/                 # tool and settings dialogs
    widgets/               # folder tree, file table, preview tabs
    plugins/               # plugin API
  docs/                    # user manual
  packaging/               # native package build scripts (used by GitHub Actions)
  .github/workflows/       # builds for Windows, macOS and Linux
  examples/                # sample plugin
```

---

**Recommended pairing:**
generate libraries with [TEtrimmer](https://github.com/qjiangzhao/TEtrimmer), then inspect and refine them in
RepeatViewer.

**Citation**


**Authors:** 
Jiangzhao Qian, Abdullah El-nagish, Shlok Szatkowski, Sophie Maiwald, Nusrat Sultana, Daniel Costard, Anna Rudzinski, Nicola Schmidt, Tony Heitkam 

