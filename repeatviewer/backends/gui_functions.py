import contextlib
import functools
import logging
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from collections.abc import Callable
from pathlib import Path

from repeatviewer.backends.job_cancel import (
    JobCancelledError,
    check_cancelled,
    run_subprocess_with_cancel,
)
from repeatviewer.external_process import run_logged_process
import pandas as pd
from Bio import SeqIO
from Bio.SeqRecord import SeqRecord

special_character = {
    '/': '__',
    '\\': '__',
    ' ': '_',
    '|': '_',
    '<': '_',
    ':': '_',
    '"': '_',
    '*': '_',
    '?': '_',
    '#': '_',
}

# Characters that break NCBI BLAST when present in a *full path* used as argv.
# Do NOT include ``/`` or ``\`` — every absolute path has separators, and treating
# them as unsafe forced all jobs into a shared temp link named from the basename
# (e.g. ``ungapped.fa``), which races under parallel feature detection.
_BLAST_UNSAFE_PATH_CHARS = frozenset(' |<>:"*?#')

_blast_db_locks: dict[str, threading.Lock] = {}
_blast_db_locks_guard = threading.Lock()

# Cache genome FASTA records to avoid re-reading huge genome files
# on every Extend/Blast extraction call.
_GENOME_FASTA_CACHE: dict[str, tuple[float, dict[str, SeqRecord]]] = {}
_GENOME_FASTA_CACHE_LOCK = threading.Lock()

def check_cmd_in_path(cmd):
    from repeatviewer.conda_tools import which_tool

    return which_tool(cmd) is not None


def get_original_file_path():
    """Package directory containing bundled BLAST binaries (repeatviewer/backends/)."""
    if hasattr(sys, '_MEIPASS'):
        return os.path.join(sys._MEIPASS, 'repeatviewer', 'backends')
    return os.path.dirname(os.path.abspath(__file__))


def sanitize_name(name):
    for char, replacement in special_character.items():
        name = name.replace(char, replacement)
    return name


def _blast_db_lock(key: str) -> threading.Lock:
    with _blast_db_locks_guard:
        if key not in _blast_db_locks:
            _blast_db_locks[key] = threading.Lock()
        return _blast_db_locks[key]


def blast_database_basename(genome_file: str | os.PathLike) -> str:
    """Safe BLAST database basename (``#`` and path separators break BLAST index lookup)."""
    return sanitize_name(os.path.basename(str(genome_file)))


def _blast_path_has_unsafe_chars(path: str) -> bool:
    """True when BLAST may mis-parse the path (spaces, ``#``, etc.).

    Path separators are allowed; only characters that break BLAST's path
    tokenization are treated as unsafe.
    """
    return any(ch in path for ch in _BLAST_UNSAFE_PATH_CHARS)


# Bundled NCBI BLAST+ .exe files are not long-path aware: an argv path longer
# than MAX_PATH (260) fails with ``Argument "out". File is not accessible`` even
# when Windows long paths are enabled. Keep a margin below 260.
_IS_WINDOWS = sys.platform == "win32"
_WINDOWS_BLAST_PATH_LIMIT = 240


def _blast_path_too_long(path: str | os.PathLike) -> bool:
    """True when BLAST on Windows cannot open ``path`` because it is too long."""
    return _IS_WINDOWS and len(os.path.abspath(str(path))) > _WINDOWS_BLAST_PATH_LIMIT


def _python_io_path(path: str) -> str:
    """Path Python itself can open on Windows even past MAX_PATH (``\\\\?\\`` form)."""
    if os.name != "nt":
        return path
    full = os.path.abspath(path)
    if len(full) < _WINDOWS_BLAST_PATH_LIMIT or full.startswith("\\\\?\\"):
        return path
    if full.startswith("\\\\"):
        return "\\\\?\\UNC\\" + full[2:]
    return "\\\\?\\" + full


@contextlib.contextmanager
def blast_short_paths(query_path, out_path):
    """Yield ``(query, out)`` paths a BLAST .exe can open on Windows.

    Normally yields the paths unchanged. When either is too long, BLAST runs in
    a short temp folder (``%TEMP%\\rvb_*``) and the output is moved to
    ``out_path`` afterwards, so callers still get their usual file.
    """
    query_path = str(query_path)
    out_path = str(out_path)
    if not (_blast_path_too_long(query_path) or _blast_path_too_long(out_path)):
        yield query_path, out_path
        return
    scratch = tempfile.mkdtemp(prefix="rvb_")
    try:
        query_arg = query_path
        if _blast_path_too_long(query_path):
            query_arg = os.path.join(scratch, "query.fa")
            shutil.copyfile(_python_io_path(query_path), query_arg)
        out_arg = out_path
        if _blast_path_too_long(out_path):
            out_arg = os.path.join(scratch, "out.b")
        yield query_arg, out_arg
        if out_arg != out_path and os.path.isfile(out_arg):
            shutil.move(out_arg, _python_io_path(out_path))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _blast_safe_fasta_for_makeblastdb(genome_file: str) -> tuple[str, str | None]:
    """Return ``(in_path, cleanup_path)`` for makeblastdb ``-in``.

    NCBI makeblastdb often fails when ``-in`` contains spaces even if argv is
    correctly quoted. Use a same-directory symlink/hardlink with a sanitized
    name when needed. ``cleanup_path`` is removed after the run when set.
    """
    import hashlib

    genome_abs = os.path.abspath(str(genome_file))
    if not _blast_path_has_unsafe_chars(genome_abs):
        return genome_abs, None

    parent = os.path.dirname(genome_abs)
    safe_base = blast_database_basename(genome_abs)
    # Unique per absolute path so parallel jobs never share one link target
    # (all MSA rows used to collide on ``ungapped.fa``).
    path_tag = hashlib.sha1(genome_abs.encode("utf-8")).hexdigest()[:10]
    link_name = f".repeatviewer_blast_in_{safe_base}_{path_tag}"
    link_path = os.path.join(parent, link_name)

    # Prefer a space-free parent; otherwise fall back to the system temp dir.
    if _blast_path_has_unsafe_chars(parent):
        safe_dir = os.path.join(tempfile.gettempdir(), "repeatviewer_blast")
        os.makedirs(safe_dir, exist_ok=True)
        link_path = os.path.join(safe_dir, link_name)

    if os.path.lexists(link_path):
        try:
            os.remove(link_path)
        except OSError:
            pass
    # Prefer a hard link so BLAST never has to resolve a spaced realpath.
    try:
        os.link(genome_abs, link_path)
    except OSError:
        try:
            os.symlink(genome_abs, link_path)
        except OSError:
            # Last resort: copying whole genomes is too heavy; try original path.
            return genome_abs, None
    return link_path, link_path


_FLEXIDOT_UNSAFE_ID_CHARS = frozenset("/\\")


def prepare_flexidot_input_fasta(input_file: str | os.PathLike, work_dir: str | os.PathLike) -> tuple[str, str | None]:
    """
    Flexidot names PNGs after sequence IDs; ``/`` in headers becomes invalid paths.

    Returns ``(path_to_run, temp_path_or_none)``. Caller should delete the temp file when done.
    """
    input_path = os.path.abspath(str(input_file))
    work = os.path.abspath(str(work_dir))
    os.makedirs(work, exist_ok=True)

    records = list(SeqIO.parse(input_path, "fasta"))
    if not records:
        raise RuntimeError(f"No sequences in {os.path.basename(input_path)}.")

    needs_copy = any(any(ch in rec.id for ch in _FLEXIDOT_UNSAFE_ID_CHARS) for rec in records)
    if not needs_copy:
        return input_path, None

    seen: dict[str, int] = {}
    for record in records:
        safe = sanitize_name(record.id)
        count = seen.get(safe, 0)
        seen[safe] = count + 1
        if count:
            safe = f"{safe}_{count + 1}"
        record.id = safe
        record.description = safe

    stem = sanitize_name(os.path.splitext(os.path.basename(input_path))[0]) or "flexidot_input"
    temp_path = os.path.join(work, f".repeatviewer_flexidot_{stem}.fa")
    SeqIO.write(records, temp_path, "fasta")
    return temp_path, temp_path


def _makeblastdb_executable(
    blast_dir: str,
    os_type: str,
    *,
    use_system_blast: bool,
) -> str:
    if use_system_blast and check_cmd_in_path("makeblastdb"):
        return "makeblastdb"
    if os_type == "Linux":
        return os.path.join(blast_dir, "makeblastdb_linux")
    if os_type == "Darwin":
        return os.path.join(blast_dir, "makeblastdb_mac")
    return os.path.join(blast_dir, "makeblastdb.exe")


def _blast_safe_db_parent(preferred_dir: str | None = None) -> str:
    """Return a directory safe for NCBI BLAST ``-out`` / ``-db`` prefixes.

    makeblastdb fails with ``Please provide a database name using -out`` when the
    ``-out`` path contains spaces, even if argv is correctly quoted.
    """
    import tempfile

    safe_root = os.path.join(tempfile.gettempdir(), "repeatviewer_blast")
    os.makedirs(safe_root, exist_ok=True)
    if preferred_dir is None:
        return safe_root
    preferred_abs = os.path.abspath(str(preferred_dir))
    if not _blast_path_has_unsafe_chars(preferred_abs):
        os.makedirs(preferred_abs, exist_ok=True)
        return preferred_abs
    # Keep uniqueness when callers pass a temp work dir under a spaced path.
    unique = sanitize_name(os.path.basename(preferred_abs.rstrip(os.sep))) or "db"
    relocated = os.path.join(safe_root, unique)
    os.makedirs(relocated, exist_ok=True)
    return relocated


def check_database(
        genome_file,
        output_dir=None,
        os_type='Darwin',
        use_system_blast=False,
        cancel=None,
):
    #script_dir = get_original_file_path()
    #blast_dir = os.path.join(script_dir, 'blast')

    script_dir = get_original_file_path()

    blast_dir = os.path.join(script_dir, "blast")
    # Define database path (sanitize basename: ``#`` / spaces break BLAST index files)
    genome_n = blast_database_basename(genome_file)
    genome_dir = os.path.dirname(os.path.abspath(str(genome_file)))
    if output_dir is None:
        database_path = os.path.join(_blast_safe_db_parent(genome_dir), genome_n)
    else:
        database_path = os.path.join(_blast_safe_db_parent(str(output_dir)), genome_n)

    database_file = f'{database_path}.nin'
    lock_key = os.path.abspath(database_path)

    with _blast_db_lock(lock_key):
        if not os.path.isfile(database_file):
            in_path, cleanup_in = _blast_safe_fasta_for_makeblastdb(str(genome_file))
            try:

                makeblastdb_cmd = [
                    _makeblastdb_executable(
                        blast_dir, os_type, use_system_blast=use_system_blast
                    ),
                    "-in",
                    in_path,
                    "-dbtype",
                    "nucl",
                    "-out",
                    str(database_path),
                ]

                run_logged_process(
                    makeblastdb_cmd,
                    tool="makeblastdb",
                    inputs=[genome_file],
                    cwd=os.path.dirname(database_path) or None,
                    check=True,
                    output_path=database_path,
                    cancel=cancel,
                )

            except FileNotFoundError:
                logging.error(
                    f"'makeblastdb' command not found. Please ensure 'makeblastdb' is installed correctly.\n"
                    f'{traceback.format_exc()}'
                )
                return 'makeblastdb_not_found'

            except JobCancelledError:
                raise

            except subprocess.CalledProcessError as e:
                logging.error(
                    f'makeblastdb failed with exit code {e.returncode} \n'
                    f'{traceback.format_exc()}'
                )
                logging.error(e.stderr)
                return 'makeblastdb_got_error'
            finally:
                if cleanup_in and os.path.lexists(cleanup_in):
                    try:
                        os.remove(cleanup_in)
                    except OSError:
                        pass
        return database_path


def _blast(
    input_file,
    blast_database,
    blast_out_dir,
    e_value=1e-40,
    bed_file=False,
    self_blast=False,
    word_size=11,
    gap_open=5,
    gap_extend=2,
    penalty=-3,
    percent_identity=0.0,
    query_coverage_hsp=0.0,
    program="blastn",
    os_type='Darwin',
    num_threads=1,
    use_system_blast=False,
    output_label=None,
    cancel=None,
    progress: Callable[[int, int, str], None] | None = None,
    _scratch_dirs: list[str] | None = None,
):
    from repeatviewer.job_options import normalize_blast_evalue

    program = str(program).lower()
    if program not in {"blastn", "blastp", "blastx"}:
        raise ValueError(f"Unsupported BLAST program: {program}")
    e_value = normalize_blast_evalue(e_value)
    script_dir = get_original_file_path()
    blast_dir = os.path.join(script_dir, 'blast')

    base_name = os.path.basename(input_file)
    label_suffix = f"_{output_label}" if output_label else ""

    query_path = os.path.abspath(str(input_file))
    cleanup_query = None
    if _blast_path_has_unsafe_chars(query_path):
        query_path, cleanup_query = _blast_safe_fasta_for_makeblastdb(query_path)

    # When the caller’s output dir has spaces, BLAST ``-out`` must use a
    # space-free temp file; final header/TE-Aid tables are written from that file.
    blast_run_out_dir = str(blast_out_dir)
    if _blast_path_has_unsafe_chars(os.path.abspath(blast_run_out_dir)):
        blast_run_out_dir = _blast_safe_db_parent(str(blast_out_dir))

    from repeatviewer.backends.blast_output_names import local_blast_run_tag

    output_tag = local_blast_run_tag(program)
    # Define BLAST output without header.
    blast_out_file = os.path.join(
        blast_run_out_dir, f'{base_name}{label_suffix}_{output_tag}_no_header.b'
    )
    # Define BLAST output with header (always in the caller-requested directory).
    blast_out_file_header = os.path.join(
        blast_out_dir, f'{base_name}{label_suffix}_{output_tag}.txt'
    )

    # Windows: when the raw ``-out`` (or the query) path is too long for the
    # BLAST .exe, BLAST works in a short temp folder (e.g. ``%TEMP%\\rvb_x1y2``).
    # Final outputs are still written under their normal names and folders.
    raw_out_file = blast_out_file
    blast_cwd = blast_run_out_dir
    if _blast_path_too_long(blast_out_file) or _blast_path_too_long(query_path):
        scratch_dir = tempfile.mkdtemp(prefix="rvb_")
        if _scratch_dirs is not None:
            _scratch_dirs.append(scratch_dir)
        blast_cwd = scratch_dir
        raw_out_file = os.path.join(scratch_dir, "out.b")
        if _blast_path_too_long(query_path):
            short_query = os.path.join(scratch_dir, "query.fa")
            shutil.copyfile(_python_io_path(query_path), short_query)
            query_path = short_query
        logging.info(
            "BLAST output path is too long for Windows; running in %s and "
            "writing results to %s",
            scratch_dir,
            blast_out_file_header,
        )

    # Use the requested system executable when enabled, otherwise the bundled copy.
    if use_system_blast and check_cmd_in_path(program):
        blast_executable = program
    else:
        if os_type == "Linux":
            blast_executable = os.path.join(blast_dir, f"{program}_linux")
        elif os_type == "Darwin":
            blast_executable = os.path.join(blast_dir, f"{program}_mac")
        else:
            blast_executable = os.path.join(blast_dir, f"{program}.exe")

    if sys.platform == "win32" and os.path.isfile(blast_executable):
        # Guard against accidentally selecting a Linux/macOS binary (WinError 193).
        try:
            with open(blast_executable, "rb") as handle:
                magic = handle.read(2)
            if magic != b"MZ":
                raise RuntimeError(
                    f"Bundled BLAST binary is not a Windows executable: {blast_executable}. "
                    "Install BLAST+ for Windows, or enable 'Use system BLAST' in Settings."
                )
        except OSError as exc:
            raise RuntimeError(f"Cannot read BLAST binary {blast_executable}: {exc}") from exc

    def _build_blast_cmd(query: str, out_path: str) -> list[str]:
        # -outfmt 6 use "\t" as deliminator. -outfmt 10 use "," as deliminator
        cmd = [
            str(blast_executable),
            "-query", query,
            "-db", blast_database,
            "-max_target_seqs", str(10000),
            "-outfmt", "6 qseqid sseqid pident length mismatch gapopen qstart qend sstart send sstrand evalue bitscore",
            "-evalue", str(e_value),
            "-out", out_path,
            "-num_threads", str(num_threads),
        ]
        if self_blast:
            cmd.extend([
                "-word_size", str(max(4, min(25, int(word_size)))),
                "-gapopen", "5",
                "-gapextend", "2",
                "-reward", "2",
                "-penalty", "-3",
            ])
        elif program == "blastn":
            cmd.extend([
                "-word_size", str(max(4, int(word_size))),
                "-gapopen", str(max(0, int(gap_open))),
                "-gapextend", str(max(0, int(gap_extend))),
                "-penalty", str(min(0, int(penalty))),
                "-perc_identity", str(max(0.0, min(100.0, float(percent_identity)))),
                "-qcov_hsp_perc", str(max(0.0, min(100.0, float(query_coverage_hsp)))),
            ])
        else:
            cmd.extend([
                "-word_size", str(max(2, int(word_size))),
                "-gapopen", str(max(0, int(gap_open))),
                "-gapextend", str(max(0, int(gap_extend))),
                "-qcov_hsp_perc", str(max(0.0, min(100.0, float(query_coverage_hsp)))),
            ])
        return cmd

    def _emit_progress(completed: int, total: int, detail: str) -> None:
        if progress is not None:
            progress(completed, total, detail)

    def _run_blast_query(query: str, out_path: str) -> None:
        run_logged_process(
            _build_blast_cmd(query, out_path),
            tool=program,
            inputs=[input_file, blast_database],
            cwd=blast_cwd,
            check=True,
            output_path=out_path,
            cancel=cancel,
        )

    single_seq_phases = False
    try:
        records = list(SeqIO.parse(query_path, "fasta"))
        total_seq = max(1, len(records))
        if len(records) <= 1:
            from repeatviewer.backends.job_phases import BLAST_PHASES, emit_phase

            single_seq_phases = True
            emit_phase(progress, 0, BLAST_PHASES, f"{base_name}: preparing BLAST…")
            emit_phase(progress, 1, BLAST_PHASES, f"{base_name}: running BLAST…")
            _run_blast_query(query_path, raw_out_file)
            emit_phase(
                progress, 2, BLAST_PHASES, f"{base_name}: writing BLAST outputs…"
            )
        else:
            # One BLAST run per sequence so the progress bar can advance by seq.
            with tempfile.TemporaryDirectory(prefix="repeatviewer_blast_") as tmp:
                tmp_dir = Path(tmp)
                partials: list[str] = []
                for index, record in enumerate(records):
                    check_cancelled(cancel)
                    rid = str(record.id or f"seq_{index + 1}")
                    _emit_progress(
                        index,
                        total_seq,
                        f"{base_name}: sequence {index + 1}/{total_seq} ({rid})",
                    )
                    temp_fa = tmp_dir / f"query_{index}.fa"
                    SeqIO.write(record, str(temp_fa), "fasta")
                    partial = tmp_dir / f"hits_{index}.b"
                    _run_blast_query(str(temp_fa), str(partial))
                    if partial.is_file() and partial.stat().st_size > 0:
                        partials.append(str(partial))
                    _emit_progress(
                        index + 1,
                        total_seq,
                        f"{base_name}: sequence {index + 1}/{total_seq} ({rid})",
                    )
                with open(raw_out_file, "wb") as merged:
                    for partial_path in partials:
                        with open(partial_path, "rb") as handle:
                            shutil.copyfileobj(handle, merged)
                if not partials:
                    # Keep an empty file so downstream empty-hit handling is unchanged.
                    open(raw_out_file, "wb").close()

    except FileNotFoundError:
        logging.error(
            f"'{program}' command not found. Please ensure '{program}' is installed correctly.\n"
            f'{traceback.format_exc()}'
        )
        return ('blastn_not_found' if program == 'blastn' else 'blastp_not_found'), False

    except JobCancelledError:
        raise

    except subprocess.CalledProcessError as e:
        logging.error(f'An error occurred during BLAST: \n {traceback.format_exc()}')
        logging.error(f'\nBLAST failed with error code {e.returncode}')
        # Print the error generated from the BLAST itself
        logging.error(e.stderr)
        return ('blastn_got_error' if program == 'blastn' else 'blastp_got_error'), False

    finally:
        if cleanup_query and os.path.lexists(cleanup_query):
            try:
                os.remove(cleanup_query)
            except OSError:
                pass

    # Check if the blast hit number is 0
    if os.path.isfile(raw_out_file) and os.path.getsize(raw_out_file) == 0:
        # Zero hits: the empty raw ``*_no_header.b`` is scratch, never a result.
        # Leaving it behind showed up as a stray ``.b`` file next to the query.
        try:
            os.remove(raw_out_file)
        except OSError:
            pass
        return ('blast_n_zero' if program == 'blastn' else 'blastp_zero_hits'), False

    if not os.path.isfile(raw_out_file):
        logging.error(f"BLAST produced no output file: {raw_out_file}")
        return ('blastn_got_error' if program == 'blastn' else 'blastp_got_error'), False

    def _finish_single_seq_phases() -> None:
        if not single_seq_phases:
            return
        from repeatviewer.backends.job_phases import BLAST_PHASES, emit_phase

        emit_phase(
            progress, BLAST_PHASES, BLAST_PHASES, f"{base_name}: BLAST finished"
        )

    try:
        # Always produce one canonical BLAST table with header.
        header = [
            'qseqid',
            'sseqid',
            'pident',
            'length',
            'mismatch',
            'gapopen',
            'qstart',
            'qend',
            'sstart',
            'send',
            'sstrand',
            'evalue',
            'bitscore',
        ]
        # TE-Aid expects V1–V13 column names in a comma-separated table (TEtrimmer format).
        if not bed_file:
            col_n = [
                "V1", "V2", "V3", "V4", "V5", "V6", "V7", "V8", "V9", "V10", "V11", "V12", "V13",
            ]
            blast_out_teaid_file = f"{blast_out_file}_TEAid.b"
            blast_data_teaid_df = pd.read_csv(
                raw_out_file, delimiter="\t", header=None, names=col_n
            )
            blast_data_teaid_df.to_csv(
                _python_io_path(blast_out_teaid_file), sep=",", index=False
            )
            try:
                os.remove(raw_out_file)
            except OSError:
                pass
            _finish_single_seq_phases()
            return blast_out_teaid_file, False

        blast_out_file_df = pd.read_csv(
            raw_out_file, delimiter="\t", header=None, names=header
        )
        blast_out_file_df.to_csv(
            _python_io_path(blast_out_file_header), sep="\t", index=False
        )
        if program in ("blastp", "blastx"):
            # Protein hits: no strand/BED, just the tabular text output.
            try:
                os.remove(raw_out_file)
            except OSError:
                pass
            _finish_single_seq_phases()
            return False, blast_out_file_header

        blast_out_bed_file = f'{blast_out_file}.bed'
        blast_data_bed_df = pd.read_csv(raw_out_file, delimiter='\t', header=None)

        # Define a function to determine the strand and adjust columns accordingly
        def process_row(row):
            if 'plus' in row[10]:
                return [row[1], row[8], row[9], row[0], 0, '+']
            else:
                return [row[1], row[9], row[8], row[0], 0, '-']

        # Apply the function to each row and create a new DataFrame
        blast_data_bed_df_processed = blast_data_bed_df.apply(
            process_row, axis=1, result_type='expand'
        )

        # Drop duplicate rows
        blast_data_bed_df_processed_unique = (
            blast_data_bed_df_processed.drop_duplicates()
        )

        # Save bed file
        blast_data_bed_df_processed_unique.to_csv(
            _python_io_path(blast_out_bed_file), sep='\t', index=False, header=False
        )

        try:
            os.remove(raw_out_file)
        except OSError:
            pass
        _finish_single_seq_phases()
        return blast_out_bed_file, blast_out_file_header

    except Exception:
        logging.error(
            f'An error occurred while processing BLAST output files:\n{traceback.format_exc()}'
        )
        return False, False


@functools.wraps(_blast)
def blast(*args, **kwargs):
    """Run local BLAST; see :func:`_blast`. Cleans up any short-path scratch folder."""
    scratch_dirs: list[str] = []
    try:
        return _blast(*args, _scratch_dirs=scratch_dirs, **kwargs)
    finally:
        for scratch in scratch_dirs:
            shutil.rmtree(scratch, ignore_errors=True)


def select_top_longest_lines(lines, n):
    return sorted(lines, key=lambda line: int(line[2]) - int(line[1]), reverse=True)[:n]


def select_random_lines(n, remaining_lines):
    random.shuffle(remaining_lines)
    return remaining_lines[:n]


def process_bed_lines(
    input_file, output_dir, max_lines=100, top_longest_lines_count=70
):
    """
    Select desired line numbers from bed file.

    :param output_dir: str, the absolute path of output folder directory.
    :param max_lines: num default=100, the maximum line number for bed file to keep.
    :param top_longest_lines_count: num default=100 smaller or equal to max_lines.
    When the bed file line number is excess than the max_lines, sort bed file by sequence length and choose
    "top_longest_lines_count" lines. When this number is smaller than the max_lines, randomly choose the rest
    number of lines from the bed file.

    :return: the absolute selected bed file path.
    """
    # check if top_longest_lines_count is equal or smaller than max_lines.
    if top_longest_lines_count > max_lines:
        top_longest_lines_count = max_lines

    with open(input_file, 'r') as file:
        lines = [line.strip().split('\t') for line in file]

    bed_out_filter_file = os.path.join(
        output_dir, f'{os.path.basename(input_file)}_f.bed'
    )

    if len(lines) > max_lines:
        top_longest_lines = select_top_longest_lines(lines, top_longest_lines_count)

        # Eliminate selected lines
        remaining_lines = [line for line in lines if line not in top_longest_lines]

        # Randomly choose lines
        random_lines = select_random_lines(
            max_lines - top_longest_lines_count, remaining_lines
        )
        selected_lines = top_longest_lines + random_lines

        # Write the selected lines to the output file.
        with open(bed_out_filter_file, 'w') as file:
            for line in selected_lines:
                file.write('\t'.join(line) + '\n')
    else:
        # Copy the original file to the output directory with the new name to keep the file name consistency.
        shutil.copy(input_file, bed_out_filter_file)

    return bed_out_filter_file


# Generate bed file based on fasta header，this is used for the extend function
# The fasta header could look like
"""
> scaffold_1:343622-349068(+)
> scaffold_1:346171-347467(+)
> scaffold_1:346385-347665(+)
> scaffold_1:346200-347196(+)
"""


def fasta_header_to_bed(input_file, output_file):
    unique_lines = set()

    with open(input_file, 'r') as fasta, open(output_file, 'w') as bed:
        for line in fasta:
            if line.startswith('>'):
                header = line.strip().lstrip('>')  # Remove '>'
                parts = header.rsplit(':', 2)  # Split from the right side
                scaffold = parts[0]
                range_strand = parts[1].split('(')
                range_part = range_strand[0]
                strand = range_strand[1].split(')')[0]
                start, end = range_part.split('-')
                bed_line = f'{scaffold}\t{start}\t{end}\tTEtrimmer\t0\t{strand}\n'

                # Add the line to the set if it's not already present
                if bed_line not in unique_lines:
                    bed.write(bed_line)
                    unique_lines.add(bed_line)

    return output_file


def parse_extend_coordinate_header(
    header: str,
) -> tuple[str, int, int, str] | None:
    """Parse ``chrom:start-end(strand)`` from a FASTA header (first token)."""
    name = str(header or "").strip().lstrip(">").split()[0] if header else ""
    if not name or ":" not in name:
        return None
    try:
        scaffold, rest = name.rsplit(":", 1)
        if not scaffold or "(" not in rest or ")" not in rest:
            return None
        range_part, strand_part = rest.split("(", 1)
        strand = strand_part.split(")", 1)[0].strip() or "+"
        start_s, end_s = range_part.split("-", 1)
        start = int(start_s)
        end = int(end_s)
    except (TypeError, ValueError):
        return None
    if end < start:
        return None
    if strand not in {"+", "-"}:
        strand = "+"
    return scaffold, start, end, strand


def extend_sequences_by_header(
    input_fasta: str,
    genome_fasta: str,
    left_extension: int,
    right_extension: int,
    chrom_sizes: dict[str, int],
    output_fasta: str,
) -> tuple[int, list[str]]:
    """Extend sequences whose names encode genome coordinates.

    Extends every header that can be resolved in ``chrom_sizes`` / the genome
    FASTA. Sequences that cannot be extended are written unchanged and their
    names are returned for a short reminder.

    Returns ``(extended_count, kept_original_names)``.
    Raises ``RuntimeError`` when the input FASTA has no sequences.
    """
    left_extension = max(0, int(left_extension))
    right_extension = max(0, int(right_extension))
    genome = _load_genome_records_cached(genome_fasta)
    extended = 0
    kept_original: list[str] = []
    seen_bed: set[str] = set()
    total = 0

    with open(output_fasta, "w") as out_fasta:
        for record in SeqIO.parse(input_fasta, "fasta"):
            total += 1
            header_id = str(record.id or "").strip() or f"sequence_{total}"
            parsed = parse_extend_coordinate_header(header_id)
            write_original = False
            if parsed is None:
                write_original = True
            else:
                chrom, start, end, strand = parsed
                chrom_len = chrom_sizes.get(chrom)
                if chrom_len is None or chrom not in genome:
                    write_original = True
                else:
                    if strand == "+":
                        new_start = max(0, start - left_extension)
                        new_end = min(chrom_len, end + right_extension)
                    else:
                        new_start = max(0, start - right_extension)
                        new_end = min(chrom_len, end + left_extension)
                    bed_key = f"{chrom}:{new_start}-{new_end}({strand})"
                    if bed_key in seen_bed:
                        # Same extended interval already written; keep this copy
                        # of the input as-is so the sequence is not dropped.
                        write_original = True
                    else:
                        seen_bed.add(bed_key)
                        sequence = genome[chrom].seq[new_start:new_end]
                        if strand == "-":
                            sequence = sequence.reverse_complement()
                        # Keep the rest of the header (e.g. "gene AT1G01010"
                        # from Extract Sequences); only the location changes.
                        desc = str(record.description or "").strip()
                        desc = desc[len(header_id):].strip() if desc.startswith(header_id) else ""
                        # Extend returns the genomic span, so it is no longer spliced.
                        desc = " ".join(t for t in desc.split() if not t.startswith("joined="))
                        SeqIO.write(
                            SeqRecord(sequence, id=bed_key, description=desc),
                            out_fasta,
                            "fasta",
                        )
                        extended += 1
            if write_original:
                kept_original.append(header_id)
                desc = str(record.description or "").strip()
                if desc == header_id:
                    desc = ""
                SeqIO.write(
                    SeqRecord(record.seq, id=header_id, description=desc),
                    out_fasta,
                    "fasta",
                )

    if total <= 0:
        raise RuntimeError("No sequences found in the input FASTA.")
    if extended <= 0:
        raise RuntimeError(
            "No sequences could be extended from their names "
            f"(kept {len(kept_original)} unchanged)."
        )
    return extended, kept_original


# Avoid to use bedtools slop and getfasta to make it compatible with Windows system
def extend_bed_regions(
    bed_file, left_extension, right_extension, chrom_sizes, output_bed
):
    with open(bed_file, 'r') as infile, open(output_bed, 'w') as outfile:
        for line in infile:
            parts = line.strip().split()
            chrom, start, end, strand = parts[0], int(parts[1]), int(parts[2]), parts[5]
            if chrom not in chrom_sizes:
                continue

            # Adjust extensions based on strand
            if strand == '+':
                new_start = max(0, start - left_extension)
                new_end = min(chrom_sizes[chrom], end + right_extension)
            else:  # For anti sense strand
                new_start = max(
                    0, start - right_extension
                )  # Extend "start" less, as it's the "end"
                new_end = min(
                    chrom_sizes[chrom], end + left_extension
                )  # Extend "end" more, as it's the "start"

            # Write the extended region to the output BED file
            outfile.write(f'{chrom}\t{new_start}\t{new_end}\tTEtrimmer\t0\t{strand}\n')
    return output_bed


def read_bed(bed_file):
    with open(bed_file, 'r') as file:
        for line in file:
            parts = line.strip().split('\t')
            if len(parts) < 6:
                continue
            yield {
                'chrom': parts[0],
                'start': int(parts[1]),
                'end': int(parts[2]),
                'strand': parts[5],
            }


def _load_genome_records_cached(genome_fasta: str) -> dict[str, SeqRecord]:
    """Load genome FASTA into memory once per file mtime."""
    key = os.path.abspath(genome_fasta)
    try:
        mtime = os.path.getmtime(key)
    except OSError:
        mtime = -1.0
    with _GENOME_FASTA_CACHE_LOCK:
        cached = _GENOME_FASTA_CACHE.get(key)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        records = SeqIO.to_dict(SeqIO.parse(genome_fasta, 'fasta'))
        _GENOME_FASTA_CACHE[key] = (mtime, records)
        return records


def extract_fasta_from_bed(genome_fasta, bed_file, output_fasta):
    genome = _load_genome_records_cached(genome_fasta)
    with open(output_fasta, 'w') as out_fasta:
        for region in read_bed(bed_file):
            chrom = region['chrom']
            start = region['start']
            end = region['end']
            strand = region['strand']
            if chrom in genome:
                sequence = genome[chrom].seq[start:end]
                if strand == '-':
                    sequence = (
                        sequence.reverse_complement()
                    )  # Reverse complement if on negative strand
                seq_record = SeqRecord(
                    sequence, id=f'{chrom}:{start}-{end}({strand})', description=''
                )
                SeqIO.write(seq_record, out_fasta, 'fasta')
    return output_fasta


def flexidot_command() -> list[str] | None:
    """Return argv prefix to launch Flexidot (works in frozen macOS apps too)."""
    # PyInstaller / frozen app: re-enter this binary in Flexidot mode.
    # Prefer in-process execution via ``_run_flexidot_argv`` when frozen so macOS
    # does not flash a second Dock icon; this prefix remains for logging / probes.
    if getattr(sys, "frozen", False):
        return [sys.executable, "--repeatviewer-flexidot"]

    exe = flexidot_executable()
    return [exe] if exe else None


def _run_flexidot_inprocess(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Call bundled Flexidot in this process (no second .app / Dock icon)."""
    import io
    from contextlib import redirect_stderr, redirect_stdout

    old_argv = sys.argv[:]
    sys.argv = ["flexidot", *argv]
    stdout = io.StringIO()
    stderr = io.StringIO()
    code: int | object = 0
    try:
        from flexidot.app import main as flexidot_main

        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                result = flexidot_main()
                if isinstance(result, int):
                    code = result
            except SystemExit as exc:
                if exc.code is None:
                    code = 0
                else:
                    code = exc.code
    finally:
        sys.argv = old_argv

    returncode = code if isinstance(code, int) else (0 if code is None else 1)
    return subprocess.CompletedProcess(
        ["flexidot", *argv],
        returncode,
        stdout.getvalue(),
        stderr.getvalue(),
    )


def _run_flexidot_argv(
    argv: list[str],
    *,
    cancel=None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run Flexidot with CLI args (no executable). In-process when frozen."""
    from repeatviewer.backends.job_cancel import check_cancelled

    check_cancelled(cancel)
    if getattr(sys, "frozen", False):
        completed = _run_flexidot_inprocess(argv)
        check_cancelled(cancel)
        if check and completed.returncode != 0:
            raise subprocess.CalledProcessError(
                completed.returncode,
                completed.args,
                output=completed.stdout,
                stderr=completed.stderr,
            )
        return completed

    cmd_prefix = flexidot_command()
    if not cmd_prefix:
        raise FileNotFoundError(
            "Flexidot command not found. Install with: pip install flexidot "
            "(ensure the Python scripts directory is on PATH, e.g. "
            "~/Library/Python/3.x/bin on macOS)."
        )
    return run_subprocess_with_cancel(
        [*cmd_prefix, *argv],
        cancel=cancel,
        env=env,
        check=check,
    )


def flexidot_executable() -> str | None:
    """Resolve the Flexidot CLI (PATH, then common pip user ``bin`` locations)."""
    import glob

    if getattr(sys, "frozen", False):
        # Prefer the frozen re-entry command; string form is only for help probes.
        return sys.executable

    found = shutil.which("flexidot")
    if found:
        return found
    candidates: list[str] = []
    for pattern in (
        os.path.expanduser("~/Library/Python/*/bin/flexidot"),
        os.path.expanduser("~/.local/bin/flexidot"),
    ):
        candidates.extend(glob.glob(pattern))
    for base in (getattr(sys, "prefix", ""), os.path.expanduser("~/.local")):
        if base:
            candidates.append(os.path.join(base, "bin", "flexidot"))
    try:
        import site

        user_base = site.getuserbase()
        if user_base:
            candidates.append(os.path.join(user_base, "bin", "flexidot"))
    except Exception:  # noqa: BLE001
        pass
    for candidate in candidates:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


_flexidot_help_cache: dict[str, str] = {}


def _flexidot_help_text(exe: str | None = None) -> str:
    cache_key = "frozen" if getattr(sys, "frozen", False) else (exe or "")
    if cache_key in _flexidot_help_cache:
        return _flexidot_help_cache[cache_key]
    text = ""
    try:
        if getattr(sys, "frozen", False):
            result = _run_flexidot_inprocess(["-h"])
            text = ((result.stdout or "") + (result.stderr or "")).lower()
        else:
            cmd = flexidot_command()
            if not cmd:
                _flexidot_help_cache[cache_key] = ""
                return ""
            result = run_logged_process([*cmd, "-h"], tool="Flexidot", timeout=20)
            text = ((result.stdout or "") + (result.stderr or "")).lower()
    except Exception:  # noqa: BLE001
        text = ""
    _flexidot_help_cache[cache_key] = text
    return text


def flexidot_supports_html(exe: str | None = None) -> bool:
    """True if the installed Flexidot lists ``html`` among the ``-f`` choices.

    The stock PyPI Flexidot only offers png/pdf/svg; the forked build adds html
    (interactive dotplot with Go-to). We look for html as a filetype choice (in
    the ``{...}`` list) rather than anywhere in the text, to avoid false matches.
    """
    del exe  # kept for call-site compatibility
    # Frozen builds always ship the forked Flexidot with html support.
    if getattr(sys, "frozen", False):
        return True
    if not flexidot_command():
        return False
    help_text = _flexidot_help_text()
    return any(tok in help_text for tok in ("{html", "html}", ",html", "html,"))


def flexidot_supports_repeatviewer_integration(exe: str | None = None) -> bool:
    """True if the forked Flexidot exposes the ``--teviewer-integration`` flag."""
    del exe  # kept for call-site compatibility
    if getattr(sys, "frozen", False):
        return True
    if not flexidot_command():
        return False
    return "teviewer-integration" in _flexidot_help_text()


def effective_flexidot_filetype(requested: str) -> str:
    """Map a requested Flexidot output format to one the installed build supports.

    ``html`` requires the fork; if it is unavailable, fall back to ``png`` so the
    dotplot still renders (and output-file discovery uses the right extension).
    """
    ft = str(requested).strip().lower()
    if ft not in {"html", "png", "pdf", "svg"}:
        ft = "html"
    if ft == "html" and not flexidot_supports_html():
        return "png"
    return ft


def _normalize_flexidot_modes(mode: str | list[str] | tuple[str, ...]) -> list[str]:
    """Return ordered unique ``0/1/2`` mode tokens for Flexidot ``-m``."""
    if isinstance(mode, (list, tuple)):
        tokens = [str(m).strip() for m in mode]
    else:
        tokens = [t.strip() for t in str(mode or "").replace(" ", "").split(",")]
    ordered: list[str] = []
    for token in tokens:
        if token in {"0", "1", "2"} and token not in ordered:
            ordered.append(token)
    return ordered or ["0"]


def run_flexidot(
    input_file,
    output_dir,
    wordsize=3,
    mode='0',
    *,
    filetype: str = "html",
    sequence_type: str = "nuc",
    lcs_shading: bool = True,
    use_gff: bool = False,
    substitution_count: int = 0,
    wobble_conversion: bool = False,
    max_n_percentage: float = 10.0,
    include_reverse: bool = True,
    only_vs_first: bool = False,
    line_width: float = 1.0,
    length_scaling: bool = False,
    gff_source_fastas: list[str | os.PathLike] | None = None,
    gff_output_stem: str | None = None,
    cancel=None,
):
    """
    Generates dotplots using FlexiDot.

    :param input_file: str, path to the input FASTA file
    :param output_dir: str, directory where results will be saved
    :param wordsize: int, k-mer length (-k)
    :param mode: str or sequence, plotting mode(s) ('0'=self, '1'=paired, '2'=poly).
        Multiple modes are passed as repeated ``-m`` flags (Flexidot requirement).
    :param filetype: str, Flexidot output format (-f): 'html' (interactive,
        default), 'png', 'pdf', or 'svg'
    :param sequence_type: str, Flexidot ``-t``: ``nuc`` (DNA, default) or ``aa``
    :param lcs_shading: bool, add -x (LCS shading) for multi-sequence plots
    :param use_gff: bool, pass companion GFF files to Flexidot (-g / -G)
    :param gff_source_fastas: FASTA paths used to locate companion GFF3 files
    :param gff_output_stem: basename for generated ``*_flexidot.gff.colors.config``
    """
    out_dir = os.path.abspath(str(output_dir))
    os.makedirs(out_dir, exist_ok=True)
    run_path, temp_path = prepare_flexidot_input_fasta(input_file, out_dir)
    original_name = os.path.basename(os.path.abspath(str(input_file)))

    cmd_prefix = flexidot_command()
    if not cmd_prefix:
        raise FileNotFoundError(
            "Flexidot command not found. Install with: pip install flexidot "
            "(ensure the Python scripts directory is on PATH, e.g. "
            "~/Library/Python/3.x/bin on macOS)."
        )

    logging.info("FlexiDot is running for %s...", original_name)

    seq_type = str(sequence_type or "nuc").strip().lower()
    if seq_type not in {"nuc", "aa"}:
        seq_type = "nuc"

    modes = _normalize_flexidot_modes(mode)
    flexidot_argv: list[str] = [
        "-i",
        run_path,
    ]
    for mode_token in modes:
        flexidot_argv.extend(["-m", mode_token])
    flexidot_argv.extend(
        [
            "-k",
            str(wordsize),
            "-t",
            seq_type,
            "-f",
            filetype,
            "--outdir",
            out_dir,
        ]
    )
    if filetype == "html" and flexidot_supports_repeatviewer_integration():
        # Show "Go to <seq> <start>-<end>" buttons in the dotplot that jump the
        # Annotation view; only available in the forked Flexidot build.
        flexidot_argv.append("--teviewer-integration")
    mode_set = set(modes)
    if lcs_shading and mode_set & {"1", "2"}:
        flexidot_argv.append("-x")
    if substitution_count > 0:
        flexidot_argv.extend(["-S", str(int(substitution_count))])
    if wobble_conversion:
        flexidot_argv.extend(["-w", "--max_n", str(float(max_n_percentage))])
    # Reverse-complement matching is DNA-only.
    if seq_type == "aa" or not include_reverse:
        flexidot_argv.append("-r")
    if only_vs_first and "1" in mode_set:
        flexidot_argv.append("-O")
    # Length scaling only affects pairwise / all-vs-all plots.
    if length_scaling and mode_set & {"1", "2"}:
        flexidot_argv.append("-L")
    flexidot_argv.extend(["-A", str(float(line_width))])

    temp_gff_paths: list[str] = []
    if use_gff:
        from pathlib import Path

        from repeatviewer.backends.flexidot_gff import prepare_flexidot_gff_inputs

        source_fastas = [
            Path(str(path)).expanduser().resolve()
            for path in (gff_source_fastas or [input_file])
        ]
        stem = gff_output_stem or sanitize_name(os.path.splitext(original_name)[0]) or "flexidot"
        prepared = prepare_flexidot_gff_inputs(
            source_fastas,
            Path(out_dir),
            output_stem=stem,
        )
        if prepared is None:
            logging.warning(
                "Flexidot GFF shading enabled but no companion annotation GFF "
                "(.RV.gff3 / .features.gff3 / matching .gff) found for %s. "
                "Running without -g. BLAST hit tables (*_b.gff) are ignored.",
                original_name,
            )
        else:
            gff_paths, color_config, temp_gff_files = prepared
            flexidot_argv.extend(["-g", *gff_paths])
            flexidot_argv.extend(["-G", color_config])
            temp_gff_paths = [str(path) for path in temp_gff_files]

    env = os.environ.copy()
    exe_dir = os.path.dirname(str(cmd_prefix[0]))
    if exe_dir:
        env["PATH"] = exe_dir + os.pathsep + env.get("PATH", "")

    try:
        completed = _run_flexidot_argv(
            flexidot_argv,
            cancel=cancel,
            env=env,
            check=True,
        )
        if completed.stderr.strip():
            logging.debug("FlexiDot stderr: %s", completed.stderr.strip())
        logging.info("FlexiDot finished successfully.")

    except JobCancelledError:
        raise
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or str(e)).strip()
        logging.error("FlexiDot failed: %s", detail)
        hint = ""
        if temp_path is None and "/" in original_name:
            hint = (
                "\n\nIf the FASTA header contains '/', Flexidot cannot write output files; "
                "RepeatViewer should have sanitized IDs automatically — please report this case."
            )
        raise RuntimeError(
            f"Flexidot failed for {original_name} (exit {e.returncode}).\n\n{detail}{hint}"
        ) from e
    finally:
        if temp_path and os.path.isfile(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass
        for gff_path in temp_gff_paths:
            if not os.path.basename(gff_path).startswith(".repeatviewer_flexidot_"):
                continue
            if os.path.isfile(gff_path):
                try:
                    os.unlink(gff_path)
                except OSError:
                    pass

    return out_dir


def align_sequences(input_file, output_file, num_thread=5):
    """
    Aligns FASTA sequences using MAFFT

    :param input_file: str, input file path
    :param output_dir: str, output file directory
    :return: absolute path for multiple sequence alignment file
    """
    input_file_n = os.path.basename(input_file)

    logging.info("Mafft is running......")

    # Construct the command as a list of strings
    mafft_cmd = ['mafft', 
                 '--nuc', 
                 '--retree', '1', 
                 '--thread', str(num_thread),
                 input_file
                 ]

    try:
        # Execute the command
        result = run_logged_process(
            mafft_cmd,
            tool="MAFFT",
            inputs=[input_file],
            cwd=os.path.dirname(os.path.abspath(output_file)),
            check=True,
            stdout_is_result=True,
            output_path=output_file,
        )

    except FileNotFoundError as e:
        logging.error(
            "'mafft' command not found. Please ensure 'mafft' is installed correctly."
        )
        raise Exception from e

    except subprocess.CalledProcessError as e:
        error_message = e.stderr
        logging.error(f'\nMAFFT failed for {input_file_n} with error code {e.returncode}\n{e.stdout}\n{e.stderr}\n')

        if (
            'Killed' in error_message
            and 'disttbfast' in error_message
            and 'memopt' in error_message
        ):
            logging.error(
                'It seems insufficient RAM was available for MAFFT multiple sequence alignment. Please assign more '
                'RAM or reduce the thread number to solve this problem.\n'
            )
        raise Exception from e

    # Write the output to the file
    with open(output_file, 'w') as f:
        f.write(result.stdout)

    logging.info("Mafft is finished.")

    return output_file


def check_cdd_index_files(directory):
    """
    Check if the cdd index files exist in the provided directory.
    :param directory: str, the directory to search for the cdd index files.
    :return: boolean, 'True' if all cdd index files exist, 'False' otherwise.
    """
    # Define the list of cdd index files
    cdd_files = [
        'cdd_profile.24.freq',
        'cdd_profile.24.aux',
        'cdd_profile.24.rps',
        'cdd_profile.24.loo',
        'cdd_profile.24.ptf',
        'cdd_profile.24.pot',
        'cdd_profile.24.pdb',
        'cdd_profile.24.pos',
    ]

    # Check if all index files exist, store missing files in a list
    missing_files = []
    for file in cdd_files:
        if not os.path.isfile(os.path.join(directory, file)):
            missing_files.append(file)

    # Return True if all files exist, False otherwise
    if not missing_files:
        return True
    else:
        return False
