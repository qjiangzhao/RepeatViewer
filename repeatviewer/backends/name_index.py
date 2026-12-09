"""In-memory index of every file and folder name under the workspace folders.

Edit > Find Files and Folders… searches this index as the user types, so a
search never touches the disk. The index is built on a background thread with
``os.scandir`` (no ``stat`` calls: the directory entry type is enough) and kept
fresh by rescanning a folder tree when it is added, when the app sees a change
in it, or when Find opens and the last scan is getting old.

Storage per top-level folder is compact so that a million names stay cheap:

* ``dirs``      every folder path once (entries point at their parent by index)
* ``names``     the original names
* ``blob``      all lower-cased names joined by ``\\n``; a search is a run of
                C-level ``str.find`` calls over this one string, and the hit
                offset is mapped back to an entry with ``bisect``.

The same hidden rules as the Folders and Files panels apply: names starting
with "." and TE-Aid ``*_self_blast`` work folders are left out, and folder
symlinks are not followed.
"""

from __future__ import annotations

import os
import re
import threading
import time
from array import array
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

# A root with more entries than this stops scanning (the result is marked
# truncated) so a mistakenly added home folder cannot eat the machine.
MAX_ENTRIES_PER_ROOT = 3_000_000
# Most raw substring hits collected before ranking (only the best few hundred
# are shown). When a query matches more than this, a second pass adds the
# names that *start* with it, so the best matches are never cut off.
MAX_RAW_HITS = 1_500
# Fuzzy matching ("bvltr" → Beta_vulgaris_LTR) only runs when the plain
# match finds almost nothing, and gives up after this long so typing never
# stalls on a huge index.
FUZZY_TIME_BUDGET = 0.060
FUZZY_CHUNK = 1 << 20
# Characters looked at to guess which word of a multi-word query is rarest.
RARITY_SAMPLE = 1 << 20
# Characters that start a "word" inside a file name.
_WORD_BREAKS = frozenset("_-. ()[]+,")

KIND_FILE = 0
KIND_DIR = 1


def _skip_dir_name(name: str) -> bool:
    return name.startswith(".") or name.endswith("_self_blast")


@dataclass
class Hit:
    """One search result."""

    path: Path
    name: str
    is_dir: bool
    root: Path
    # (start, end) of the matched characters in ``name``, for bold display.
    spans: tuple[tuple[int, int], ...]
    score: tuple

    @property
    def parent(self) -> Path:
        return self.path.parent


@dataclass
class SearchResult:
    hits: list[Hit]
    # True when more matches exist than were returned.
    more: bool
    items_searched: int
    roots_searched: int
    seconds: float
    scanning: bool


class _RootIndex:
    """Names of everything under one top-level folder."""

    __slots__ = (
        "root",
        "dirs",
        "dirs_lower",
        "names",
        "parents",
        "dir_first",
        "dir_end",
        "kinds",
        "blob",
        "starts",
        "n_files",
        "n_dirs",
        "truncated",
        "scanned_at",
        "scan_seconds",
    )

    def __init__(self, root: Path) -> None:
        self.root = root
        self.dirs: list[str] = []
        self.dirs_lower: list[str] = []
        self.names: list[str] = []
        self.parents = array("i")
        # Children of dirs[d] are entries dir_first[d] .. dir_end[d]-1 (each
        # folder is listed in one go, so its children sit side by side).
        self.dir_first = array("i")
        self.dir_end = array("i")
        self.kinds = bytearray()
        self.blob = ""
        self.starts = array("q")
        self.n_files = 0
        self.n_dirs = 0
        self.truncated = False
        self.scanned_at = 0.0
        self.scan_seconds = 0.0

    def __len__(self) -> int:
        return len(self.names)

    def name_lower(self, i: int) -> str:
        start = self.starts[i]
        end = self.starts[i + 1] - 1 if i + 1 < len(self.starts) else len(self.blob)
        return self.blob[start:end]

    def path_of(self, i: int) -> str:
        return self.dirs[self.parents[i]] + os.sep + self.names[i]


def scan_root(root: Path, cancel: threading.Event | None = None) -> _RootIndex | None:
    """Walk ``root`` and return its index (None when cancelled)."""
    t0 = time.perf_counter()
    index = _RootIndex(root)
    dirs = index.dirs
    names = index.names
    parents = index.parents
    kinds = index.kinds
    lowered: list[str] = []
    dir_first = index.dir_first
    dir_end = index.dir_end
    dirs.append(str(root))
    dir_first.append(0)
    dir_end.append(0)
    stack = [0]
    count = 0
    n_dirs = 0
    while stack:
        if cancel is not None and cancel.is_set():
            return None
        dir_id = stack.pop()
        try:
            it = os.scandir(dirs[dir_id])
        except OSError:
            continue
        dir_first[dir_id] = count
        with it:
            for entry in it:
                name = entry.name
                if name[0] == ".":
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if name.endswith("_self_blast"):
                        continue
                    dirs.append(entry.path)
                    dir_first.append(0)
                    dir_end.append(0)
                    stack.append(len(dirs) - 1)
                    kinds.append(KIND_DIR)
                    n_dirs += 1
                else:
                    kinds.append(KIND_FILE)
                names.append(name)
                lowered.append(name.lower())
                parents.append(dir_id)
                count += 1
        dir_end[dir_id] = count
        if count >= MAX_ENTRIES_PER_ROOT:
            index.truncated = True
            break
    # Names never hold "\n" on any sane disk; replace it just in case so the
    # separator stays unique.
    blob_parts = [n if "\n" not in n else n.replace("\n", " ") for n in lowered]
    starts = index.starts
    pos = 0
    for part in blob_parts:
        starts.append(pos)
        pos += len(part) + 1
    index.blob = "\n".join(blob_parts)
    index.dirs_lower = [d.lower() for d in dirs]
    index.n_dirs = n_dirs
    index.n_files = count - n_dirs
    index.scanned_at = time.monotonic()
    index.scan_seconds = time.perf_counter() - t0
    return index


def _query_parts(query: str) -> tuple[list[str], list[str]]:
    """Split a query into name tokens and folder tokens.

    ``"beta ltr"`` → name must contain both words. ``"trim/beta"`` → name
    contains "beta" and some folder above it contains "trim".
    """
    text = query.strip().lower().replace("\\", "/")
    if "/" in text:
        head, _, tail = text.rpartition("/")
        folder_tokens = [t for t in re.split(r"[/\s]+", head) if t]
        name_tokens = tail.split()
        if not name_tokens:
            # "beta/" → folders named like beta.
            name_tokens, folder_tokens = folder_tokens[-1:], folder_tokens[:-1]
        return name_tokens, folder_tokens
    return text.split(), []


def _word_start(name_lower: str, at: int) -> bool:
    if at == 0:
        return True
    prev = name_lower[at - 1]
    if prev in _WORD_BREAKS:
        return True
    # camelCase / digit boundaries count as word starts too.
    return prev.isdigit() != name_lower[at].isdigit()


def _rank(name_lower: str, first: str, at: int) -> int:
    if name_lower == first:
        return 0
    stem = name_lower.split(".", 1)[0]
    if stem == first:
        return 1
    if at == 0:
        return 2
    if _word_start(name_lower, at):
        return 3
    return 4


def _fuzzy_pattern(token: str) -> re.Pattern[str]:
    """Every character of ``token`` in order inside one name.

    ``a[^\nb]*b[^\nc]*c`` takes the earliest next letter each time, so the
    engine never backtracks (a lazy ``.*?`` can take seconds on a big index).
    """
    parts = [re.escape(token[0])]
    for ch in token[1:]:
        parts.append("[^\n" + re.escape(ch) + "]*" + re.escape(ch))
    return re.compile("".join(parts))


class NameIndex:
    """Thread-safe name index over several top-level folders.

    ``on_changed`` is called (from the worker thread) after a folder tree has
    been (re)scanned or dropped; Qt users should forward it through a signal.
    """

    def __init__(self, on_changed: Callable[[], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._roots: dict[str, _RootIndex] = {}
        self._wanted: list[str] = []
        self._pending: list[str] = []
        self._scanning: str | None = None
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._on_changed = on_changed
        self._closed = False
        # Bumped whenever the indexed names change; invalidates ``_last``.
        self._generation = 0
        self._last: tuple | None = None

    # ------------------------------------------------------------------ roots
    def set_roots(self, roots: Iterable[Path]) -> None:
        """Index exactly these folders; new ones are scanned in the background."""
        wanted: list[str] = []
        for root in roots:
            key = str(Path(root))
            if key not in wanted:
                wanted.append(key)
        changed = False
        with self._lock:
            if wanted == self._wanted:
                return
            self._wanted = wanted
            for key in list(self._roots):
                if key not in wanted:
                    del self._roots[key]
                    changed = True
            self._pending = [k for k in self._pending if k in wanted]
            if self._scanning is not None and self._scanning not in wanted:
                self._cancel.set()
            for key in wanted:
                if key not in self._roots and key not in self._pending and key != self._scanning:
                    self._pending.append(key)
            self._start_worker_locked()
        if changed:
            self._notify()

    def roots(self) -> list[Path]:
        with self._lock:
            return [Path(k) for k in self._wanted]

    def refresh(self, *, older_than: float = 0.0) -> None:
        """Rescan every folder whose last scan is older than ``older_than`` seconds."""
        now = time.monotonic()
        with self._lock:
            for key in self._wanted:
                index = self._roots.get(key)
                if index is not None and now - index.scanned_at < older_than:
                    continue
                if key not in self._pending and key != self._scanning:
                    self._pending.append(key)
            self._start_worker_locked()

    def refresh_path(self, path: Path) -> None:
        """Something changed at ``path``: rescan the folder tree that holds it."""
        target = str(Path(path))
        with self._lock:
            for key in self._wanted:
                if target == key or target.startswith(key.rstrip(os.sep) + os.sep):
                    if key not in self._pending and key != self._scanning:
                        self._pending.append(key)
                    break
            self._start_worker_locked()

    def mark_stale(self, path: Path) -> None:
        """Something changed at ``path``: rescan its folder tree at the next
        :meth:`refresh` (cheaper than rescanning on every change while a job
        writes hundreds of files)."""
        target = str(Path(path))
        with self._lock:
            for key, index in self._roots.items():
                if target == key or target.startswith(key.rstrip(os.sep) + os.sep):
                    index.scanned_at = float("-inf")
                    break

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._pending.clear()
            self._cancel.set()

    # ----------------------------------------------------------------- status
    def is_scanning(self) -> bool:
        with self._lock:
            return self._scanning is not None or bool(self._pending)

    def counts(self) -> tuple[int, int, int]:
        """(top-level folders indexed, folders, files)."""
        with self._lock:
            indexes = list(self._roots.values())
        return (
            len(indexes),
            sum(i.n_dirs for i in indexes),
            sum(i.n_files for i in indexes),
        )

    def scan_report(self) -> list[tuple[Path, int, float, bool]]:
        """(root, entries, seconds, truncated) for each indexed folder."""
        with self._lock:
            indexes = [self._roots[k] for k in self._wanted if k in self._roots]
        return [(i.root, len(i), i.scan_seconds, i.truncated) for i in indexes]

    def wait_idle(self, timeout: float = 60.0) -> bool:
        """Block until no scan is pending (tests and timing only)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.is_scanning():
                return True
            time.sleep(0.005)
        return False

    # ----------------------------------------------------------------- worker
    def _start_worker_locked(self) -> None:
        if self._closed or not self._pending:
            return
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._run, name="RepeatViewerNameIndex", daemon=True
        )
        self._worker.start()

    def _run(self) -> None:
        while True:
            with self._lock:
                if self._closed or not self._pending:
                    self._scanning = None
                    return
                key = self._pending.pop(0)
                self._scanning = key
                self._cancel.clear()
                cancel = self._cancel
            index = scan_root(Path(key), cancel)
            with self._lock:
                self._scanning = None
                keep = index is not None and key in self._wanted and not self._closed
                if keep:
                    self._roots[key] = index
            if keep:
                self._notify()

    def _notify(self) -> None:
        self._generation += 1
        self._last = None
        callback = self._on_changed
        if callback is None:
            return
        try:
            callback()
        except Exception:  # noqa: BLE001 - a UI callback must not kill the worker
            pass

    # ----------------------------------------------------------------- search
    def search(
        self,
        query: str,
        *,
        limit: int = 200,
        kind: int | None = None,
        accept: Callable[[Path, bool], bool] | None = None,
    ) -> SearchResult:
        """Best ``limit`` matches for ``query`` (case-insensitive).

        Every whitespace-separated word must appear in the name; text before a
        "/" must appear in a folder above it. When the plain match finds little,
        a fuzzy match (letters in order, e.g. "bvltr" → Beta_vulgaris_LTR)
        fills up the list. ``kind`` limits to KIND_FILE or KIND_DIR. ``accept``
        can drop entries the panels hide; it is only asked about the best
        candidates, so it may be slowish.
        """
        t0 = time.perf_counter()
        with self._lock:
            indexes = [self._roots[k] for k in self._wanted if k in self._roots]
            scanning = self._scanning is not None or bool(self._pending)
        items = sum(len(i) for i in indexes)
        name_tokens, folder_tokens = _query_parts(query)
        if not name_tokens:
            return SearchResult([], False, items, len(indexes), 0.0, scanning)
        # Scan the blob for the rarest word (fewest names to check), test the
        # rest on each name it hits.
        first = self._rarest(indexes, name_tokens)
        others = list(name_tokens)
        others.remove(first)
        fuzzy_ok = len(name_tokens) == 1 and len(first) >= 3
        generation = self._generation

        candidates: list[tuple[tuple, _RootIndex, int, int]] = []
        seen: set[tuple[int, int]] = set()
        capped = False
        fuzzy_ran = False
        fuzzy_cut = False
        narrowed = self._narrow_from_last(
            generation, kind, folder_tokens, name_tokens, first, others, candidates
        )
        if narrowed:
            fuzzy_ran = bool(self._last and self._last[4])
        elif folder_tokens:
            # "folder/name": look only inside the folders that match.
            fuzzy_ran = fuzzy_ok
            for index in indexes:
                if self._collect_in_folders(
                    index, first, others, folder_tokens, kind, fuzzy_ok, candidates
                ):
                    capped = True
                    break
        else:
            for index in indexes:
                if self._collect_substring(
                    index, first, others, folder_tokens, kind, seen, candidates,
                    MAX_RAW_HITS, prefix_only=False,
                ):
                    capped = True
                    break
            if capped:
                # Too many matches to look at all of them: make sure the names
                # that start with the query (the best ones) are in.
                budget = len(candidates) + MAX_RAW_HITS
                for index in indexes:
                    if self._collect_substring(
                        index, first, others, folder_tokens, kind, seen,
                        candidates, budget, prefix_only=True,
                    ):
                        break
            if not capped and len(candidates) < 10 and fuzzy_ok:
                fuzzy_ran = True
                pattern = _fuzzy_pattern(first)
                deadline = time.perf_counter() + FUZZY_TIME_BUDGET
                for index in indexes:
                    finished = self._collect_fuzzy(
                        index, first, pattern, folder_tokens, kind, seen, candidates,
                        deadline,
                    )
                    if len(candidates) >= MAX_RAW_HITS:
                        capped = True
                        break
                    if not finished:
                        fuzzy_cut = True
                        break
        # A complete candidate list lets the next, longer query (the user
        # typing on) look only at these entries instead of every name.
        if capped or fuzzy_cut:
            self._last = None
        else:
            self._last = (
                generation,
                kind,
                tuple(folder_tokens),
                tuple(name_tokens),
                fuzzy_ran,
                [(index, i) for _s, index, i, _a in candidates],
            )

        candidates.sort(key=lambda c: c[0])
        hits: list[Hit] = []
        more = capped
        for score, index, i, at in candidates:
            if len(hits) >= limit:
                more = True
                break
            path = Path(index.path_of(i))
            is_dir = index.kinds[i] == KIND_DIR
            if accept is not None and not accept(path, is_dir):
                continue
            name = index.names[i]
            if at >= 0:
                spans = self._spans_substring(name.lower(), name_tokens)
            else:
                spans = self._spans_fuzzy(name.lower(), first)
            hits.append(Hit(path, name, is_dir, index.root, spans, score))
        return SearchResult(
            hits, more, items, len(indexes), time.perf_counter() - t0, scanning
        )

    def _narrow_from_last(
        self,
        generation: int,
        kind: int | None,
        folder_tokens: list[str],
        name_tokens: list[str],
        first: str,
        others: list[str],
        out: list,
    ) -> bool:
        """Answer from the previous complete result when this query only adds
        letters to it (every match now was a match then). True when used."""
        last = self._last
        if last is None:
            return False
        l_gen, l_kind, l_folders, l_names, l_fuzzy, entries = last
        if l_gen != generation or l_kind != kind or l_folders != tuple(folder_tokens):
            return False
        if len(l_names) != len(name_tokens) or not all(
            old in new for old, new in zip(l_names, name_tokens)
        ):
            return False
        fuzzy_ok = len(name_tokens) == 1 and len(first) >= 3
        maybe_fuzzy: list[tuple[_RootIndex, int, str]] = []
        for index, i in entries:
            name_lower = index.name_lower(i)
            at = name_lower.find(first)
            if at < 0:
                maybe_fuzzy.append((index, i, name_lower))
                continue
            if not all(t in name_lower for t in others):
                continue
            score = (
                _rank(name_lower, first, at),
                0 if index.kinds[i] == KIND_DIR else 1,
                len(name_lower),
                at,
                index.names[i].lower(),
            )
            out.append((score, index, i, at))
        if fuzzy_ok and len(out) < 10:
            if not l_fuzzy:
                # The last search never looked for fuzzy matches: do it fully.
                out.clear()
                return False
            pattern = _fuzzy_pattern(first)
            for index, i, name_lower in maybe_fuzzy:
                match = pattern.search(name_lower)
                if match is None:
                    continue
                score = (
                    5,
                    *_fuzzy_score(name_lower, first),
                    0 if index.kinds[i] == KIND_DIR else 1,
                    len(name_lower),
                    name_lower,
                )
                out.append((score, index, i, -1))
        return True

    @staticmethod
    def _rarest(indexes: list[_RootIndex], tokens: list[str]) -> str:
        if len(tokens) == 1:
            return tokens[0]
        # Count each word in a slice of the names: cheap and good enough.
        sample = "".join(ix.blob[:RARITY_SAMPLE] for ix in indexes[:4])
        return min(tokens, key=lambda t: (sample.count(t), -len(t)))

    @staticmethod
    def _collect_in_folders(
        index: _RootIndex,
        first: str,
        others: list[str],
        folder_tokens: list[str],
        kind: int | None,
        fuzzy_ok: bool,
        out: list,
    ) -> bool:
        base = len(str(index.root.parent))
        pattern = _fuzzy_pattern(first) if fuzzy_ok else None
        fuzzy: list = []
        kinds = index.kinds
        names = index.names
        for d, dir_lower in enumerate(index.dirs_lower):
            rel = dir_lower[base:]
            if not all(t in rel for t in folder_tokens):
                continue
            for i in range(index.dir_first[d], index.dir_end[d]):
                if kind is not None and kinds[i] != kind:
                    continue
                name_lower = index.name_lower(i)
                at = name_lower.find(first)
                if at >= 0:
                    if not all(t in name_lower for t in others):
                        continue
                    score = (
                        _rank(name_lower, first, at),
                        0 if kinds[i] == KIND_DIR else 1,
                        len(name_lower),
                        at,
                        names[i].lower(),
                    )
                    out.append((score, index, i, at))
                    if len(out) >= MAX_RAW_HITS:
                        return True
                elif pattern is not None and len(fuzzy) < MAX_RAW_HITS:
                    match = pattern.search(name_lower)
                    if match is not None:
                        fuzzy.append((
                            (5, *_fuzzy_score(name_lower, first),
                             0 if kinds[i] == KIND_DIR else 1,
                             len(name_lower), name_lower),
                            index, i, -1,
                        ))
        if len(out) < 10:
            out.extend(fuzzy)
        return False

    @staticmethod
    def _folder_ok(index: _RootIndex, i: int, folder_tokens: list[str]) -> bool:
        if not folder_tokens:
            return True
        dir_lower = index.dirs_lower[index.parents[i]]
        # Only the part below the workspace folder's parent counts, so the
        # user's own home path never matches by accident.
        base = len(str(index.root.parent))
        rel = dir_lower[base:]
        return all(t in rel for t in folder_tokens)

    @staticmethod
    def _collect_substring(
        index: _RootIndex,
        first: str,
        others: list[str],
        folder_tokens: list[str],
        kind: int | None,
        seen: set,
        out: list,
        cap: int,
        *,
        prefix_only: bool,
    ) -> bool:
        """Add matches of ``first`` in ``index`` to ``out``; True when ``cap`` is hit."""
        blob = index.blob
        starts = index.starts
        names = index.names
        kinds = index.kinds
        find = blob.find
        n = len(starts)
        index_id = id(index)
        if prefix_only:
            needle = "\n" + first
            pos = 0 if blob.startswith(first) else find(needle)
            if pos > 0:
                pos += 1
        else:
            needle = first
            pos = find(first)
        while pos >= 0:
            i = bisect_right(starts, pos) - 1
            start = starts[i]
            end = starts[i + 1] - 1 if i + 1 < n else len(blob)
            key = (index_id, i)
            if key not in seen:
                seen.add(key)
                name_lower = blob[start:end]
                if (
                    (kind is None or kinds[i] == kind)
                    and all(t in name_lower for t in others)
                    and NameIndex._folder_ok(index, i, folder_tokens)
                ):
                    at = pos - start
                    score = (
                        _rank(name_lower, first, at),
                        0 if kinds[i] == KIND_DIR else 1,
                        len(name_lower),
                        at,
                        names[i].lower(),
                    )
                    out.append((score, index, i, at))
                    if len(out) >= cap:
                        return True
            if i + 1 >= n:
                break
            if prefix_only:
                pos = find(needle, end)
                if pos >= 0:
                    pos += 1
            else:
                pos = find(needle, starts[i + 1])
        return False

    @staticmethod
    def _collect_fuzzy(
        index: _RootIndex,
        token: str,
        pattern: re.Pattern[str],
        folder_tokens: list[str],
        kind: int | None,
        seen: set,
        out: list,
        deadline: float,
    ) -> bool:
        """Fuzzy matches, a chunk at a time; False when time ran out."""
        blob = index.blob
        starts = index.starts
        kinds = index.kinds
        names = index.names
        index_id = id(index)
        size = len(blob)
        chunk_start = 0
        while chunk_start < size:
            chunk_end = blob.find("\n", min(size, chunk_start + FUZZY_CHUNK))
            if chunk_end < 0:
                chunk_end = size
            for match in pattern.finditer(blob, chunk_start, chunk_end):
                i = bisect_right(starts, match.start()) - 1
                key = (index_id, i)
                if key in seen:
                    continue
                seen.add(key)
                if kind is not None and kinds[i] != kind:
                    continue
                if not NameIndex._folder_ok(index, i, folder_tokens):
                    continue
                name_lower = index.name_lower(i)
                score = (
                    5,
                    *_fuzzy_score(name_lower, token),
                    0 if kinds[i] == KIND_DIR else 1,
                    len(name_lower),
                    name_lower,
                )
                out.append((score, index, i, -1))
                if len(out) >= MAX_RAW_HITS:
                    return True
            chunk_start = chunk_end + 1
            if time.perf_counter() > deadline:
                return False
        return True

    @staticmethod
    def _spans_substring(name_lower: str, tokens: list[str]) -> tuple[tuple[int, int], ...]:
        spans = []
        for token in tokens:
            at = name_lower.find(token)
            if at >= 0:
                spans.append((at, at + len(token)))
        return tuple(_merge(spans))

    @staticmethod
    def _spans_fuzzy(name_lower: str, token: str) -> tuple[tuple[int, int], ...]:
        return tuple(_merge([(at, at + 1) for at in _fuzzy_positions(name_lower, token)]))

def _is_subsequence(token: str, text: str, start: int) -> bool:
    pos = start
    for ch in token:
        pos = text.find(ch, pos)
        if pos < 0:
            return False
        pos += 1
    return True


def _fuzzy_positions(name_lower: str, token: str) -> list[int]:
    """Where each letter of ``token`` sits in the name, preferring word starts
    ("bvltr" → **B**eta_**v**ulgaris_**LTR**, not su**b**fam)."""
    positions: list[int] = []
    pos = 0
    for k, ch in enumerate(token):
        rest = token[k + 1:]
        chosen = -1
        at = name_lower.find(ch, pos)
        first_any = at
        while at >= 0:
            if (
                _word_start(name_lower, at)
                or (positions and at == positions[-1] + 1)
            ) and _is_subsequence(rest, name_lower, at + 1):
                chosen = at
                break
            at = name_lower.find(ch, at + 1)
        if chosen < 0:
            chosen = first_any
        if chosen < 0:
            return positions
        positions.append(chosen)
        pos = chosen + 1
    return positions


def _fuzzy_score(name_lower: str, token: str) -> tuple[int, int]:
    """(fewer letters off word starts, tighter) — lower is better."""
    positions = _fuzzy_positions(name_lower, token)
    if not positions:
        return (len(token), len(name_lower))
    scattered = sum(
        1
        for n, at in enumerate(positions)
        if not _word_start(name_lower, at) and not (n and at == positions[n - 1] + 1)
    )
    return (scattered, positions[-1] - positions[0])


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out

