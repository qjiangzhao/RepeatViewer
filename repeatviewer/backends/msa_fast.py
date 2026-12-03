"""Fast NumPy kernels for MSA cleaning (gappy columns, row ends by gap / divergence).

Every function here reproduces the original pure-Python logic in
``remove_gap``, ``crop_end_gap`` and ``crop_end_divergence`` exactly, but works
on the alignment as one ``uint8`` matrix (rows x columns) instead of looping
over columns and characters in Python.

The FASTA reader/writer mirror Biopython's ``AlignIO.read(..., "fasta")`` and
``AlignIO.write(..., "fasta")`` byte for byte. Anything unusual (non-ASCII
bytes, unequal lengths, empty files, duplicate IDs, odd parameters) returns
``None`` so the caller can use the original code path and get the original
result or error.

Developer: Jiangzhao Qian
"""

from __future__ import annotations

import io
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from Bio.Seq import Seq
from Bio.SeqIO.FastaIO import FastaWriter
from Bio.SeqRecord import SeqRecord

GAP = 45  # ord("-")
_WRAP = 60  # Biopython FASTA line width


# ----------------------------------------------------------------------------
# Threads: NumPy releases the GIL in its loops, so independent row groups of a
# big alignment run in parallel. Small alignments stay single-threaded.
# REPEATVIEWER_MSA_THREADS=1 turns this off.
# ----------------------------------------------------------------------------
_PARALLEL_MIN_CELLS = 4_000_000
_pool_lock = threading.Lock()
_pool: ThreadPoolExecutor | None = None
_in_worker = threading.local()


def _n_threads() -> int:
    env = os.environ.get("REPEATVIEWER_MSA_THREADS", "").strip()
    if env.isdigit() and int(env) > 0:
        return int(env)
    return max(1, min(4, os.cpu_count() or 1))


def _worker_call(fn, item):
    _in_worker.active = True
    try:
        return fn(item)
    finally:
        _in_worker.active = False


def _parallel_map(fn, items) -> list:
    """``[fn(x) for x in items]``, on the shared thread pool when it helps.

    Calls made from inside a worker run serially (no nested waits on the pool).
    """
    global _pool
    items = list(items)
    if len(items) <= 1 or _n_threads() <= 1 or getattr(_in_worker, "active", False):
        return [fn(x) for x in items]
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=_n_threads(), thread_name_prefix="msa_fast")
        pool = _pool
    return list(pool.map(lambda x: _worker_call(fn, x), items))


def _row_groups(n_rows: int, n_cols: int, per_thread: int = 2) -> list[tuple[int, int]]:
    """Contiguous row ranges to process in parallel (one range when small).

    Window scans use ``per_thread=1``: each range repeats some fixed work
    (block filters), so fewer, larger ranges are faster there.
    """
    threads = _n_threads()
    if threads <= 1 or n_rows * n_cols < _PARALLEL_MIN_CELLS or getattr(_in_worker, "active", False):
        return [(0, n_rows)]
    parts = min(n_rows, threads * per_thread)
    edges = np.linspace(0, n_rows, parts + 1).astype(int)
    return [(int(a), int(b)) for a, b in zip(edges[:-1], edges[1:]) if b > a]


# ----------------------------------------------------------------------------
# FASTA I/O
# ----------------------------------------------------------------------------
class FastaAlignment:
    """Parsed alignment: titles as Biopython sees them + a uint8 matrix."""

    __slots__ = ("ids", "descriptions", "matrix")

    def __init__(self, ids, descriptions, matrix):
        self.ids = ids
        self.descriptions = descriptions
        self.matrix = matrix

    @property
    def has_duplicate_ids(self) -> bool:
        return len(set(self.ids)) != len(self.ids)


def read_fasta_alignment(path) -> FastaAlignment | None:
    """Read an aligned FASTA like ``AlignIO.read(path, "fasta")``.

    Returns ``None`` when the file is not plain ASCII, is empty, does not start
    with ``>`` or has rows of unequal length; the caller then falls back to
    Biopython, which raises the same error as before.
    """
    with open(path, "rb") as fh:
        data = fh.read()
    if not data or not data.isascii():
        return None
    # Universal newlines, as in text mode.
    if b"\r" in data:
        data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    if not data.startswith(b">"):
        return None
    matrix = None
    spans = _record_spans_uniform(data)
    if spans is not None:
        matrix = _uniform_bodies(data, _body_spans(spans))
    if matrix is None:
        spans = _record_spans_scan(data)
        body_spans = _body_spans(spans)
        matrix = _uniform_bodies(data, body_spans)
        if matrix is None:
            matrix = _generic_bodies(data, body_spans)
    if matrix is None:
        return None
    ids: list[str] = []
    descriptions: list[str] = []
    for start, head_end, _stop in spans:
        title = data[start + 1:head_end].decode("ascii").rstrip()
        parts = title.split(None, 1)
        ids.append(parts[0] if parts else "")
        descriptions.append(title)
    return FastaAlignment(ids, descriptions, matrix)


def _body_spans(spans):
    return [(min(head_end + 1, stop), stop) for _start, head_end, stop in spans]


def _record_spans_scan(data: bytes):
    """(start, header end, stop) of every record: a record starts at each ``\\n>``."""
    find = data.find
    starts = [0]
    pos = find(b"\n>")
    while pos >= 0:
        starts.append(pos + 1)
        pos = find(b"\n>", pos + 1)
    spans = []
    ends = starts[1:] + [len(data)]
    for start, stop in zip(starts, ends):
        nl = find(b"\n", start, stop)
        spans.append((start, stop if nl < 0 else nl, stop))
    return spans


def _record_spans_uniform(data: bytes):
    """Same as :func:`_record_spans_scan`, assuming every body has one size.

    Only the header lines are searched; each body is skipped by its size and
    the guess is checked (a ``>`` must follow, and :func:`_uniform_bodies`
    rejects a body holding a ``\\n>``). Returns ``None`` when the guess fails.
    """
    find = data.find
    size = len(data)
    head_end = find(b"\n")
    if head_end < 0:
        return None
    nxt = find(b"\n>", head_end)
    width = (size if nxt < 0 else nxt + 1) - (head_end + 1)
    spans = []
    start = 0
    while True:
        if head_end < 0:
            return None
        stop = head_end + 1 + width
        if stop > size:
            return None
        spans.append((start, head_end, stop))
        if stop == size:
            return spans
        if data[stop] != 62 or data[stop - 1] != 10:  # b">" after b"\n"
            return None
        start = stop
        head_end = find(b"\n", start)


def _generic_bodies(data: bytes, body_spans) -> np.ndarray | None:
    """Sequence rows with whitespace removed exactly like Biopython."""
    delete = b" \t\r\n"
    seqs = [data[a:b].translate(None, delete) for a, b in body_spans]
    n_cols = len(seqs[0])
    for s in seqs:
        if len(s) != n_cols:
            return None
    matrix = np.frombuffer(b"".join(seqs), dtype=np.uint8)
    return matrix.reshape(len(seqs), n_cols)


def _uniform_bodies(data: bytes, body_spans) -> np.ndarray | None:
    """Fast path when every record has the same line layout (the usual case).

    Bodies are copied a chunk of rows at a time; if every byte <= 32 is a
    newline at the same position in every row, dropping those columns gives
    exactly what Biopython's whitespace removal gives. Otherwise ``None``
    (use :func:`_generic_bodies`).
    """
    width = body_spans[0][1] - body_spans[0][0]
    for a, b in body_spans:
        if b - a != width:
            return None
    raw = np.frombuffer(data, dtype=np.uint8)
    n_rows = len(body_spans)
    a0 = body_spans[0][0]
    newline_cols = np.flatnonzero(raw[a0:a0 + width] == 10)
    keep_cols = None
    line = int(newline_cols[0]) if newline_cols.size else 0
    n_full = width // (line + 1) if line > 0 else 0
    regular = (
        line > 0
        and newline_cols.size in (n_full, n_full + 1)
        and np.array_equal(newline_cols[:n_full], np.arange(1, n_full + 1) * (line + 1) - 1)
        and int(newline_cols[-1]) == width - 1
    )
    if regular:
        rem = width - n_full * (line + 1)  # last short line incl. its newline
        n_cols = n_full * line + max(0, rem - 1)
    else:
        keep_mask = np.ones(width, dtype=bool)
        keep_mask[newline_cols] = False
        keep_cols = np.flatnonzero(keep_mask)
        n_cols = keep_cols.size
    # A ">" at the start of a body line would be a record of its own.
    line_starts = np.concatenate(([0], newline_cols + 1))
    line_starts = line_starts[line_starts < width]
    out = np.empty((n_rows, n_cols), dtype=np.uint8)
    starts, step = _row_chunks(n_rows, width)

    def fill(r0: int) -> bool:
        r1 = min(r0 + step, n_rows)
        bodies = np.empty((r1 - r0, width), dtype=np.uint8)
        for i in range(r0, r1):
            a, b = body_spans[i]
            bodies[i - r0] = raw[a:b]
        if newline_cols.size and not (bodies[:, newline_cols] == 10).all():
            return False
        if int(np.count_nonzero(bodies <= 32)) != (r1 - r0) * newline_cols.size:
            return False
        if line_starts.size and (bodies[:, line_starts] == 62).any():
            return False
        dest = out[r0:r1]
        if not newline_cols.size:
            dest[...] = bodies
        elif regular:
            k = r1 - r0
            if n_full:
                dest[:, : n_full * line].reshape(k, n_full, line)[...] = bodies[
                    :, : n_full * (line + 1)
                ].reshape(k, n_full, line + 1)[:, :, :line]
            if rem > 1:
                dest[:, n_full * line:] = bodies[:, n_full * (line + 1): width - 1]
        else:
            np.take(bodies, keep_cols, axis=1, out=dest)
        return True

    # Serial on purpose: this copy is memory bound and threads did not help.
    ok = [fill(r0) for r0 in starts]
    return out if all(ok) else None


def fasta_title_lines(ids, descriptions) -> list[str]:
    """Header lines exactly as Biopython's FastaWriter writes them."""
    handle = io.StringIO()
    writer = FastaWriter(handle)
    out = []
    empty = Seq("")
    for rid, desc in zip(ids, descriptions):
        handle.seek(0)
        handle.truncate()
        writer.write_record(SeqRecord(empty, id=rid, description=desc))
        out.append(handle.getvalue())
    return out


def _wrapped_body(matrix: np.ndarray, out: np.ndarray | None = None) -> np.ndarray:
    """Rows of ``matrix`` with a newline after every 60 columns (and at the end)."""
    n_rows, n_cols = matrix.shape
    n_full, rem = divmod(n_cols, _WRAP)
    width = n_full * (_WRAP + 1) + (rem + 1 if rem else 0)
    body = np.empty((n_rows, width), dtype=np.uint8) if out is None else out[:n_rows, :width]
    if n_full:
        full = body[:, : n_full * (_WRAP + 1)].reshape(n_rows, n_full, _WRAP + 1)
        full[:, :, :_WRAP] = matrix[:, : n_full * _WRAP].reshape(n_rows, n_full, _WRAP)
        full[:, :, _WRAP] = 10
    if rem:
        tail = body[:, n_full * (_WRAP + 1):]
        tail[:, :rem] = matrix[:, n_full * _WRAP:]
        tail[:, rem] = 10
    return body


def write_fasta_alignment(
    path,
    title_lines,
    matrix: np.ndarray,
    columns: np.ndarray | None = None,
    crop: tuple[np.ndarray, np.ndarray] | None = None,
) -> None:
    """Write like ``AlignIO.write(alignment, open(path, "w"), "fasta")``.

    ``columns`` keeps only those columns; ``crop`` = (start, end) per row
    turns everything outside ``start:end`` into ``-``. Both are applied a
    chunk of rows at a time, so no full-size copy of the alignment is made.
    """
    n_rows = matrix.shape[0]
    n_cols = matrix.shape[1] if columns is None else len(columns)
    n_full, rem = divmod(n_cols, _WRAP)
    width = n_full * (_WRAP + 1) + (rem + 1 if rem else 0)
    starts, step = _row_chunks(n_rows, max(n_cols, width))

    def prepare(r0: int) -> np.ndarray:
        r1 = min(r0 + step, n_rows)
        blk = matrix[r0:r1]
        if columns is not None:
            blk = np.take(blk, columns, axis=1)
        if crop is not None:
            blk = blk.copy() if columns is None else blk
            start, end = crop
            for i in range(r1 - r0):
                s0 = int(start[r0 + i])
                e0 = int(end[r0 + i])
                if s0 > 0:
                    blk[i, :s0] = GAP
                if e0 < n_cols:
                    blk[i, e0:] = GAP
        return _wrapped_body(blk)

    # Text mode only changes the bytes when the platform newline is not "\n".
    binary = os.linesep == "\n"
    # Column selection (np.take) gains from threads; a plain crop does not.
    parallel = columns is not None and len(_row_groups(n_rows, max(n_cols, 1))) > 1
    starts = list(starts)
    batch = max(1, _n_threads() * 2) if parallel else 1
    with open(path, "wb" if binary else "w") as f:
        for b0 in range(0, len(starts), batch):
            group = starts[b0:b0 + batch]
            bodies = _parallel_map(prepare, group) if parallel else [prepare(group[0])]
            for r0, body in zip(group, bodies):
                for i in range(body.shape[0]):
                    if binary:
                        f.write(title_lines[r0 + i].encode())
                        f.write(body[i].data)
                    else:
                        f.write(title_lines[r0 + i])
                        f.write(body[i].tobytes().decode("ascii"))


# ----------------------------------------------------------------------------
# Shared helpers
# ----------------------------------------------------------------------------
_CACHE_BYTES = 1 << 21  # row chunk size so temporaries stay in CPU cache


def _row_chunks(n_rows: int, n_cols: int):
    # <= 32768 rows, so per-chunk column sums fit in uint16.
    step = min(32768, max(1, _CACHE_BYTES // max(1, n_cols)))
    return range(0, n_rows, step), step


def _gap_column_counts(matrix: np.ndarray) -> np.ndarray:
    """Per-column number of ``-`` -> (n_cols,) int64."""
    groups = _row_groups(*matrix.shape)
    if len(groups) > 1:
        return sum(_parallel_map(lambda g: _gap_column_counts_serial(matrix[g[0]:g[1]]), groups))
    return _gap_column_counts_serial(matrix)


def _gap_column_counts_serial(matrix: np.ndarray) -> np.ndarray:
    n_rows, n_cols = matrix.shape
    out = np.zeros(n_cols, dtype=np.int64)
    starts, step = _row_chunks(n_rows, n_cols)
    eq = np.empty((min(step, n_rows), n_cols), dtype=bool)
    for r0 in starts:
        blk = matrix[r0:r0 + step]
        e = np.equal(blk, GAP, out=eq[: blk.shape[0]])
        out += np.add.reduce(e.view(np.uint8), axis=0, dtype=np.uint16)
    return out


def _acgt_counts(matrix: np.ndarray) -> np.ndarray:
    """Per-column counts of a, c, g, t (any case) -> (4, n_cols) int64.

    ``byte | 0x20`` maps exactly A->a, C->c, G->g, T->t and leaves the
    lowercase letters alone; no other byte maps onto them, so this equals
    ``chr(byte).lower() in "acgt"`` in the original code. Rows are processed
    in cache-sized chunks.
    """
    groups = _row_groups(*matrix.shape)
    if len(groups) > 1:
        return sum(_parallel_map(lambda g: _acgt_counts_serial(matrix[g[0]:g[1]]), groups))
    return _acgt_counts_serial(matrix)


def _acgt_counts_serial(matrix: np.ndarray) -> np.ndarray:
    n_rows, n_cols = matrix.shape
    counts = np.zeros((4, n_cols), dtype=np.int64)
    starts, step = _row_chunks(n_rows, n_cols)
    k = min(step, n_rows)
    folded = np.empty((k, n_cols), dtype=np.uint8)
    eq = np.empty((k, n_cols), dtype=bool)
    for r0 in starts:
        blk = matrix[r0:r0 + step]
        rows = blk.shape[0]
        f = np.bitwise_or(blk, np.uint8(0x20), out=folded[:rows])
        for i, base in enumerate(b"acgt"):
            e = np.equal(f, base, out=eq[:rows])
            counts[i] += np.add.reduce(e.view(np.uint8), axis=0, dtype=np.uint16)
    return counts


def _max_count_passing(w: int, thr: float) -> int:
    """Largest c in 0..w with ``c / w <= thr`` (float division, as Python does)."""
    c = np.arange(w + 1, dtype=np.float64)
    ok = (c / w) <= thr  # identical IEEE division / comparison to Python floats
    if not ok.any():
        return -1
    # c / w is monotonic in c, so the passing set is a prefix.
    return int(np.nonzero(ok)[0][-1])


# ----------------------------------------------------------------------------
# remove_gaps_with_similarity_check
# ----------------------------------------------------------------------------
def gappy_keep_columns(
    matrix: np.ndarray,
    gap_threshold: float,
    simi_check_gap_thr: float,
    similarity_thr: float,
    min_nucleotide,
) -> np.ndarray:
    """Kept column indices, same rules (and same errors) as the original loop."""
    n_rows, n_cols = matrix.shape
    gap_count = _gap_column_counts(matrix)
    gap_fraction = gap_count / n_rows
    nt_count = n_rows - gap_count
    candidate = ~(nt_count < min_nucleotide) & (gap_fraction <= gap_threshold)
    direct = candidate & (simi_check_gap_thr > gap_fraction)
    check = candidate & ~direct & (simi_check_gap_thr <= gap_fraction)
    keep = direct
    check_idx = np.nonzero(check)[0]
    if check_idx.size:
        sub = np.take(matrix, check_idx, axis=1)
        counts = _acgt_counts(sub)
        total = counts.sum(axis=0)
        if (total == 0).any():
            raise ZeroDivisionError("division by zero")
        conservation = counts.max(axis=0) / total
        passed = ~(conservation < similarity_thr)
        keep = keep.copy()
        keep[check_idx[passed]] = True
    keep_idx = np.nonzero(keep)[0]
    if keep_idx.size == 0:
        # column_mapping[len(keep_list) - 1] on an empty dict in the original.
        raise KeyError(-1)
    return keep_idx


# ----------------------------------------------------------------------------
# Sliding-window search shared by the two row-end croppers
# ----------------------------------------------------------------------------
_BLOCK = 2048  # window starts examined per step (per row)


def _window_sums(cells: np.ndarray, w: int, max_cell: int) -> np.ndarray:
    """Sums of every length-``w`` window of each row of ``cells`` (exact ints).

    uint16 arithmetic wraps, but a window difference is still exact while the
    true window sum stays below 65536.
    """
    rows, n = cells.shape
    dtype = np.uint16 if max_cell * w < 65536 else np.int64
    cs = np.empty((rows, n + 1), dtype=dtype)
    cs[:, 0] = 0
    np.cumsum(cells, axis=1, dtype=dtype, out=cs[:, 1:])
    return cs[:, w:] - cs[:, : n - w + 1]


def _scan(rows, n_rows, n_cols, w, cell_fn, max_cell, decide, coarse, from_left):
    """First (``from_left``) or last passing window start for each of ``rows``.

    Returns an (n_rows,) array filled for ``rows`` only (``-1`` = none).
    ``cell_fn(rows, c0, c1)`` gives the per-cell integer values of those rows
    for columns ``c0:c1``; ``decide(rows, s0, sums, from_left)`` returns, for
    each row, the first (or last) passing index inside ``sums`` or ``-1``.

    Blocks of window starts are examined from one end and rows drop out as
    soon as their window is found, so typical rows touch only a small part of
    the alignment. ``coarse(rows, w)`` (optional) builds an exact per-block
    "may pass" filter from cheap bounds; it is built once, only for rows that
    missed in the first block (long end gaps, or no passing window at all),
    and lets them skip blocks that cannot pass.
    """
    out = np.full(n_rows, -1, dtype=np.int64)
    n_win = n_cols - w + 1
    if n_win <= 0:
        return out
    active = rows
    flt = None
    n_blocks = 0
    s0 = 0
    s1 = n_win
    while active.size:
        if from_left:
            if s0 >= n_win:
                break
            s1 = min(s0 + _BLOCK, n_win)
        else:
            if s1 <= 0:
                break
            s0 = max(0, s1 - _BLOCK)
        if n_blocks == 1 and coarse is not None:
            flt = coarse(active, w)
        todo = active if flt is None else active[flt(active, s0, s1)]
        if todo.size:
            sums = _window_sums(cell_fn(todo, s0, s1 + w - 1), w, max_cell)
            hit = decide(todo, s0, sums, from_left, w)
            found = hit >= 0
            if found.any():
                out[todo[found]] = s0 + hit[found]
                active = active[out[active] < 0]
        n_blocks += 1
        if from_left:
            s0 = s1
        else:
            s1 = s0
    return out


def _scan_both(n_rows, n_cols, w, cell_fn, max_cell, decide, coarse=None):
    """First and last passing window start per row for one window width.

    The right-hand search only runs for rows that have a passing window from
    the left: the window set is the same, so the others have none.
    """
    first = _scan(np.arange(n_rows), n_rows, n_cols, w, cell_fn, max_cell, decide, coarse, True)
    last = _scan(
        np.flatnonzero(first >= 0), n_rows, n_cols, w, cell_fn, max_cell, decide, coarse, False
    )
    return first, last


_COARSE = 32  # columns per block for the coarse filters


_BYTE_SUM = np.uint64(0x0101010101010101)


def _block_sums(matrix: np.ndarray, rows: np.ndarray, byte: int, equal: bool) -> np.ndarray:
    """Per-row counts of cells ``== byte`` (or ``!=``) in column blocks of
    ``_COARSE`` -> (len(rows), n_blocks) int64; the last block may be short.

    Full blocks are counted 8 cells at a time: the 0/1 bytes are viewed as
    uint64 words, the words of a block are added (each byte stays <= 32, so
    bytes never carry), and one multiply sums the 8 bytes of the result.
    """
    b = _COARSE
    n_cols = matrix.shape[1]
    n_full = n_cols // b if b % 8 == 0 and b <= 248 else 0
    nb = -(-n_cols // b)
    out = np.zeros((rows.size, nb), dtype=np.int64)
    op = np.equal if equal else np.not_equal
    starts, step = _row_chunks(rows.size, n_cols)
    buf = np.empty((min(step, rows.size), n_full * b), dtype=np.uint8)
    words_per_block = b // 8
    for r0 in starts:
        src = matrix[rows[r0:r0 + step]]
        k = src.shape[0]
        if n_full:
            hit = op(src[:, : n_full * b], byte, out=buf[:k].view(bool))
            words = hit.view(np.uint8).view(np.uint64).reshape(k, n_full, words_per_block)
            acc = words[:, :, 0].copy()
            for i in range(1, words_per_block):
                acc += words[:, :, i]
            acc *= _BYTE_SUM
            acc >>= np.uint64(56)
            out[r0:r0 + k, :n_full] = acc
        for j in range(n_full, nb):
            out[r0:r0 + k, j] = np.count_nonzero(op(src[:, j * b:(j + 1) * b], byte), axis=1)
    return out


class _BlockSumCache:
    """Per-row block counts, computed on demand and reused by both scans."""

    def __init__(self, matrix: np.ndarray, byte: int, equal: bool):
        self.matrix = matrix
        self.byte = byte
        self.equal = equal
        n_rows, n_cols = matrix.shape
        self.values = np.zeros((n_rows, -(-n_cols // _COARSE)), dtype=np.int64)
        self.done = np.zeros(n_rows, dtype=bool)

    def get(self, rows: np.ndarray) -> np.ndarray:
        todo = rows[~self.done[rows]]
        if todo.size:
            self.values[todo] = _block_sums(self.matrix, todo, self.byte, self.equal)
            self.done[todo] = True
        return self.values[rows]


def _window_block_sums(block_vals: np.ndarray, first: int, count: int) -> np.ndarray:
    """Sum of blocks ``j+first .. j+first+count-1`` for every block j (clipped)."""
    rows, nb = block_vals.shape
    prefix = np.zeros((rows, nb + first + count + 1), dtype=np.int64)
    np.cumsum(block_vals, axis=1, out=prefix[:, 1:nb + 1])
    prefix[:, nb + 1:] = prefix[:, nb:nb + 1]
    return prefix[:, first + count: first + count + nb] - prefix[:, first: first + nb]


def _block_filter(subset: np.ndarray, n_rows: int, may_pass: np.ndarray):
    """Filter callback from a (len(subset), blocks) map of "a window starting
    in this block may pass"."""
    b = _COARSE
    nb = may_pass.shape[1]
    prefix = np.zeros((may_pass.shape[0], nb + 1), dtype=np.int32)
    np.cumsum(may_pass, axis=1, out=prefix[:, 1:])
    where = np.full(n_rows, -1, dtype=np.int64)
    where[subset] = np.arange(subset.size)

    def keep(rows, s0, s1):
        j0 = s0 // b
        j1 = min(nb, (s1 - 1) // b + 1)
        idx = where[rows]
        return (idx < 0) | (prefix[idx, j1] > prefix[idx, j0])

    return keep


def _first_or_last(ok: np.ndarray, from_left: bool) -> np.ndarray:
    """Index of the first (or last) True per row, ``-1`` when the row has none."""
    has = ok.any(axis=1)
    if from_left:
        idx = ok.argmax(axis=1)
    else:
        idx = ok.shape[1] - 1 - ok[:, ::-1].argmax(axis=1)
    return np.where(has, idx, -1)


# ----------------------------------------------------------------------------
# crop_end_gap (CropEndByGap)
# ----------------------------------------------------------------------------
def crop_gap_positions(matrix: np.ndarray, gap_threshold: float, window_size: int):
    """Start / end (exclusive) per row, as ``CropEndByGap.find_positions``."""
    groups = _row_groups(*matrix.shape, per_thread=1)
    if len(groups) > 1:
        parts = _parallel_map(
            lambda g: _crop_gap_positions(matrix[g[0]:g[1]], gap_threshold, window_size), groups
        )
        return np.concatenate([p[0] for p in parts]), np.concatenate([p[1] for p in parts])
    return _crop_gap_positions(matrix, gap_threshold, window_size)


def _crop_gap_positions(matrix: np.ndarray, gap_threshold: float, window_size: int):
    n_rows, n_cols = matrix.shape
    w = int(window_size)
    start = np.zeros(n_rows, dtype=np.int64)
    end = np.zeros(n_rows, dtype=np.int64)
    k_max = _max_count_passing(w, gap_threshold)
    if k_max < 0:
        return start, end

    def cells(rows, c0, c1):
        block = matrix[rows, c0:c1]
        return (block == GAP).view(np.uint8)

    def decide(rows, s0, sums, from_left, width):
        return _first_or_last(sums <= k_max, from_left)

    coarse = None
    m = w // _COARSE - 1  # blocks fully inside every window starting in a block
    if m >= 1:

        gap_blocks = _BlockSumCache(matrix, GAP, True)

        def coarse(rows, width):
            # Gaps in the m blocks every window starting in block j covers
            # (blocks j+1 .. j+m): a lower bound of the window's gap count.
            gaps = gap_blocks.get(rows)
            lower = _window_block_sums(gaps, 1, m)
            return _block_filter(rows, n_rows, lower <= k_max)

    first, last = _scan_both(n_rows, n_cols, w, cells, 1, decide, coarse)
    has = first >= 0
    start[has] = first[has]
    e = last + w
    end[has] = np.maximum(e[has], start[has])  # end <= start -> start
    return start, end


# ----------------------------------------------------------------------------
# crop_end_div (CropEnd)
# ----------------------------------------------------------------------------
def _div_value_tables(matrix: np.ndarray):
    """Per-column rounded proportion of each base, as the pandas table holds it.

    Returns ``values`` (5, n_cols) float64 – index 4 is 0.0 for gaps and any
    other character (NaN in the original, skipped by ``Series.sum``) – and the
    same numbers as exact integer hundredths ``hundredths`` (4, n_cols) uint8.
    """
    counts = _acgt_counts(matrix)
    total = counts.sum(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        props = np.where(total >= 5, counts / np.maximum(total, 1), 0.0)
    values = np.zeros((5, matrix.shape[1]), dtype=np.float64)
    values[:4] = np.round(props, 2)  # DataFrame.round(2)
    hundredths = np.rint(values[:4] * 100).astype(np.uint8)
    return values, hundredths


_ACGT_LOWER = np.full(256, 4, dtype=np.intp)
for _k, _c in enumerate(b"acgt"):
    _ACGT_LOWER[_c] = _k


def crop_div_positions(matrix: np.ndarray, threshold: float, window_size: int):
    """Start / end (exclusive) per row, as ``CropEnd.find_positions``."""
    return _divergence_positions(matrix, threshold, int(window_size), int(window_size), True, True)


def crop_end_positions(
    matrix: np.ndarray, threshold: float, window_size: int, crop_l: bool = True, crop_r: bool = True
):
    """Start / end per row, as ``boundary_predict.crop_end`` (TEtrimmer's
    ``CropEnd``): its right-hand windows are one column wider (``w + 1``)."""
    w = int(window_size)
    return _divergence_positions(matrix, threshold, w, w + 1, crop_l, crop_r)


def _divergence_positions(matrix, threshold, w_left, w_right, crop_l, crop_r):
    """Rows' first window (width ``w_left``) and last window (``w_right``)
    whose summed rounded base proportions exceed ``threshold``.

    Window sums are done in exact integer hundredths. Only a window whose sum
    is within rounding error of the threshold is re-summed in float64 exactly
    as the original does (same values, same NumPy pairwise summation), so
    every decision matches the original.
    """
    n_rows, n_cols = matrix.shape
    start = np.zeros(n_rows, dtype=np.int64)
    end = np.zeros(n_rows, dtype=np.int64) if crop_r else np.full(n_rows, n_cols, dtype=np.int64)
    if n_rows == 0:
        return start, end
    threshold = float(threshold)
    if math.isnan(threshold) or n_cols == 0:
        return start, end
    # Column proportions use every row; the window search is per row.
    tables = _div_value_tables(matrix)
    groups = _row_groups(n_rows, n_cols, per_thread=1)
    if len(groups) > 1:
        parts = _parallel_map(
            lambda g: _divergence_rows(
                matrix[g[0]:g[1]], tables, threshold, w_left, w_right, crop_l, crop_r
            ),
            groups,
        )
        return np.concatenate([p[0] for p in parts]), np.concatenate([p[1] for p in parts])
    return _divergence_rows(matrix, tables, threshold, w_left, w_right, crop_l, crop_r)


def _divergence_rows(matrix, tables, threshold, w_left, w_right, crop_l, crop_r):
    n_rows, n_cols = matrix.shape
    start = np.zeros(n_rows, dtype=np.int64)
    end = np.zeros(n_rows, dtype=np.int64) if crop_r else np.full(n_rows, n_cols, dtype=np.int64)
    values, hundredths = tables
    thr100 = threshold * 100.0
    tol = 1e-6 * max(1.0, abs(thr100))
    hi = thr100 + tol  # sum > hi: surely above threshold
    lo = thr100 - tol  # sum < lo: surely not above threshold
    bases = b"acgt"

    def cells(rows, c0, c1):
        block = matrix[rows, c0:c1]
        out = (block == bases[0]) * hundredths[0, c0:c1]
        for k in range(1, 4):
            out += (block == bases[k]) * hundredths[k, c0:c1]
        return out

    def exact_pass(r: int, s: int, width: int) -> bool:
        codes = _ACGT_LOWER[matrix[r, s:s + width]]
        window = values[codes, np.arange(s, s + width)]
        return bool(window.sum() > threshold)

    def decide(rows, s0, sums, from_left, width):
        cand = sums >= lo
        hit = _first_or_last(cand, from_left)
        has = hit >= 0
        if not has.any():
            return hit
        sure_hit = np.zeros(len(rows), dtype=bool)
        sure_hit[has] = sums[has, hit[has]] > hi
        for i in np.nonzero(has & ~sure_hit)[0]:
            # Borderline candidates come first: check them in scan order.
            idx = np.nonzero(cand[i])[0]
            if not from_left:
                idx = idx[::-1]
            hit[i] = -1
            r = int(rows[i])
            for j in idx:
                j = int(j)
                if sums[i, j] > hi or exact_pass(r, s0 + j, width):
                    hit[i] = j
                    break
        return hit

    non_gap_blocks = _BlockSumCache(matrix, GAP, False)
    col_max_blocks = np.add.reduceat(
        hundredths.max(axis=0).astype(np.int64), np.arange(0, n_cols, _COARSE)
    )

    def coarse(rows, width):
        # A block's cell sum is <= 100 per non-gap cell and <= the sum of its
        # column maxima; windows starting in block j lie in blocks j .. j+span.
        b = _COARSE
        non_gap = non_gap_blocks.get(rows)
        upper_block = np.minimum(non_gap * 100, col_max_blocks[None, :])
        span = (b + width - 2) // b
        upper = _window_block_sums(upper_block, 0, span + 1)
        return _block_filter(rows, n_rows, upper >= lo)

    all_rows = np.arange(n_rows)
    first = None
    if crop_l:
        first = _scan(all_rows, n_rows, n_cols, w_left, cells, 100, decide, coarse, True)
        has = first >= 0
        start[has] = first[has]
    if crop_r:
        if first is not None and w_right == w_left:
            right_rows = np.flatnonzero(first >= 0)  # same windows: none elsewhere
        else:
            right_rows = all_rows
        last = _scan(right_rows, n_rows, n_cols, w_right, cells, 100, decide, coarse, False)
        has = last >= 0
        end[has] = last[has] + w_right
    return start, end


# ----------------------------------------------------------------------------
# boundary_predict (TEtrimmer port) helpers on uint8 matrices
# ----------------------------------------------------------------------------
def ascii_lower(matrix: np.ndarray) -> np.ndarray:
    """``np.char.lower`` for ASCII bytes: A-Z -> a-z, everything else kept."""
    upper = (matrix >= 65) & (matrix <= 90)
    return matrix + (upper.view(np.uint8) << 5)


def rare_bases_to_gap(matrix: np.ndarray, threshold: float) -> np.ndarray:
    """``CleanAndSelectColumn.clean_column``: a lowercase base whose share of
    the column's a/c/g/t (any case) is below ``threshold`` becomes ``-``."""
    out = matrix.copy()
    if out.size == 0:
        return out
    counts = _acgt_counts(matrix)
    total = counts.sum(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        props = np.where(total > 0, counts / np.maximum(total, 1), 0.0)
    rare = props < threshold  # (4, n_cols)
    cols = np.flatnonzero(rare.any(axis=0))
    if cols.size == 0:
        return out
    sub = np.take(matrix, cols, axis=1)
    hit = np.zeros(sub.shape, dtype=bool)
    for k, base in enumerate(b"acgt"):
        hit |= (sub == base) & rare[k, cols][None, :]
    sub_out = sub.copy()
    sub_out[hit] = GAP
    out[:, cols] = sub_out
    return out


def similarity_keep_columns(
    matrix: np.ndarray,
    gap_threshold: float,
    simi_check_gap_thre: float,
    similarity_threshold: float,
    min_nucleotide,
) -> np.ndarray:
    """Kept columns of ``boundary_predict.remove_gaps_with_similarity_check``
    (conservation 0 for a column without a/c/g/t, as there)."""
    n_rows, n_cols = matrix.shape
    gap_count = _gap_column_counts(matrix)
    gap_fraction = gap_count / n_rows
    nt_count = n_rows - gap_count
    candidate = ~(nt_count < min_nucleotide) & (gap_fraction <= gap_threshold)
    direct = candidate & (simi_check_gap_thre > gap_fraction)
    check = candidate & ~direct & (simi_check_gap_thre <= gap_fraction)
    keep = direct.copy()
    check_idx = np.flatnonzero(check)
    if check_idx.size:
        counts = _acgt_counts(np.take(matrix, check_idx, axis=1))
        total = counts.sum(axis=0)
        with np.errstate(divide="ignore", invalid="ignore"):
            conservation = np.where(total > 0, counts.max(axis=0) / np.maximum(total, 1), 0.0)
        keep[check_idx[~(conservation < similarity_threshold)]] = True
    return np.flatnonzero(keep)


def consensus_string(matrix: np.ndarray, threshold: float, ambiguous: str = "N") -> str:
    """``boundary_predict.consensus``: majority of A/C/G/T (any case; ties go
    to the first of A, C, G, T) when its share >= threshold, else ``ambiguous``."""
    n_cols = matrix.shape[1]
    counts = _acgt_counts(matrix)
    total = counts.sum(axis=0)
    winner = counts.argmax(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        freq = counts[winner, np.arange(n_cols)] / np.maximum(total, 1)
    call = (total > 0) & (freq >= threshold)
    if len(ambiguous) == 1 and ambiguous.isascii():
        letters = np.frombuffer(b"ACGT", dtype=np.uint8)[winner]
        out = np.where(call, letters, np.uint8(ord(ambiguous)))
        return out.astype(np.uint8).tobytes().decode("ascii")
    order = "ACGT"
    return "".join(order[w] if c else ambiguous for w, c in zip(winner.tolist(), call.tolist()))


def gap_rows_outside(matrix: np.ndarray, start: np.ndarray, end: np.ndarray) -> np.ndarray:
    """Copy with ``out[r, :start[r]] = '-'`` then ``out[r, end[r]:] = '-'``."""
    out = matrix.copy()
    for r in range(matrix.shape[0]):
        s = int(start[r])
        e = int(end[r])
        if s > 0:
            out[r, :s] = GAP
        out[r, max(e, 0):] = GAP
    return out


# ----------------------------------------------------------------------------
# Several cleaning steps in memory ("MSA Clean" with more than one method)
# ----------------------------------------------------------------------------
def clean_pipeline(input_file, output_file, stages) -> bool:
    """Run cleaning stages back to back without intermediate FASTA files.

    ``stages`` is a list of ``("gappy", (gap_threshold, simi_check_gap_thr,
    similarity_thr, min_nucleotide))``, ``("div", (threshold, window_size))``
    and ``("gap", (gap_threshold, window_size))``. The result is byte for byte
    what chaining :func:`remove_gaps_with_similarity_check`, :func:`crop_end_div`
    and :func:`crop_end_gap` through files gives, including the errors they
    raise. Returns ``False`` (nothing done) when the input needs the original
    code path; the caller then chains the file-based functions.
    """
    if not stages or not os.path.isfile(input_file):
        return False
    aln = read_fasta_alignment(input_file)
    if aln is None or aln.has_duplicate_ids:
        return False
    matrix = aln.matrix
    # Writing and re-reading a stage's FASTA would split a row at a ">" that
    # lands at the start of a wrapped line; leave such files to the original.
    if matrix.size and bool((matrix == 62).any()):
        return False
    for kind, params in stages:
        if kind in ("div", "gap"):
            w = params[1]
            if not isinstance(w, int) or isinstance(w, bool) or w <= 0:
                return False
        elif kind != "gappy":
            return False
    if any(kind == "div" for kind, _ in stages) and matrix.shape[1] == 0:
        return False
    ids = aln.ids
    descriptions = aln.descriptions
    columns = None  # kept columns of ``matrix`` (applied lazily)
    crop = None
    for kind, params in stages:
        if crop is not None or columns is not None:
            matrix = _materialize(matrix, columns, crop)
            columns = crop = None
        if kind == "gappy":
            if matrix.shape[0] < 5:
                raise ValueError('Number of sequences is less than 5. Cannot remove gaps.')
            columns = gappy_keep_columns(matrix, *params)
        else:
            threshold, w = params
            if kind == "div":
                crop = crop_div_positions(matrix, threshold * w, w)
            else:
                crop = crop_gap_positions(matrix, threshold, w)
            # The cropped file holds ">id" only; read back, the title is the id.
            descriptions = list(ids)
    last_kind = stages[-1][0]
    titles = fasta_title_lines(ids, descriptions if last_kind == "gappy" else [""] * len(ids))
    write_fasta_alignment(output_file, titles, matrix, columns=columns, crop=crop)
    return True


def _take_columns(matrix: np.ndarray, columns: np.ndarray) -> np.ndarray:
    out = np.empty((matrix.shape[0], len(columns)), dtype=matrix.dtype)
    groups = _row_groups(*matrix.shape)
    _parallel_map(
        lambda g: np.take(matrix[g[0]:g[1]], columns, axis=1, out=out[g[0]:g[1]]), groups
    )
    return out


def _materialize(matrix, columns, crop):
    if columns is not None:
        matrix = _take_columns(matrix, columns)
    if crop is not None:
        start, end = crop
        # The stage's input is not needed afterwards: crop in place if we may.
        out = matrix if (columns is not None or matrix.flags.writeable) else matrix.copy()
        n_cols = out.shape[1]
        for r in range(out.shape[0]):
            s = int(start[r])
            e = int(end[r])
            if s > 0:
                out[r, :s] = GAP
            if e < n_cols:
                out[r, e:] = GAP
        matrix = out
    return matrix
