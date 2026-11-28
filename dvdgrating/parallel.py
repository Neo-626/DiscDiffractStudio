"""A process pool for work on ECC blocks, which do not depend on each other.

The ISO writer and the read-back check both go through the disc block by block, and a block needs nothing
but the layout, the spiral and its own number. Here that work is handed to worker processes in batches of
consecutive blocks; the results come back in the order of the batches, so a file written from them is the
same file, and sums of counts are the same sums.

Windows starts worker processes afresh ("spawn"): each one imports the modules again and gets the layout
through the pool's initializer, pickled once per worker. Scripts that use a pool must therefore keep their
work under `if __name__ == "__main__":`.

jobs: 1 = no pool at all, the caller runs its plain loop; 0 or None = automatic (see default_jobs).
A program frozen into an executable must call multiprocessing.freeze_support() first thing in its main.
"""
import os
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager


def physical_cores():
    """Processor cores, not counting hyper-threads; None where the system does not tell (not Windows)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        need = wintypes.DWORD(0)
        kernel32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(need))      # 0 = RelationProcessorCore
        if not need.value:
            return None
        buf = (ctypes.c_ubyte * need.value)()
        if not kernel32.GetLogicalProcessorInformationEx(0, buf, ctypes.byref(need)):
            return None
        raw, cores, offset = bytes(buf), 0, 0
        while offset + 8 <= need.value:                    # records: Relationship (4 bytes), Size (4 bytes), ...
            size = int.from_bytes(raw[offset + 4:offset + 8], "little")
            if size <= 0:
                break
            cores += 1
            offset += size
        return cores or None
    except (OSError, AttributeError):
        return None


def default_jobs():
    """Worker processes when the caller does not say: one per processor core.

    On a CPU of 8 cores and 16 logical processors, 8 processes are the fastest, 6 and 10 are 8 to 15 %
    slower, and 16 are slower than 4. The work is numpy on arrays that
    do not fit the cores' own caches, so a second process on the same core only gets in the way."""
    logical = os.cpu_count() or 1
    return max(1, physical_cores() or logical)


def resolve_jobs(jobs):
    """--jobs as given on a command line -> number of processes (0 or None: automatic)."""
    jobs = default_jobs() if not jobs else int(jobs)
    if jobs < 1:
        raise ValueError("jobs: a positive number of processes, or 0 for automatic")
    return jobs


def available_memory():
    """Bytes of physical memory free now, or None where it cannot be told."""
    try:
        if os.name == "nt":
            import ctypes

            class _MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = _MS()
            ms.dwLength = ctypes.sizeof(ms)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                return int(ms.ullAvailPhys)
            return None
        return int(os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"))
    except (OSError, ValueError, AttributeError):
        return None


def jobs_for_memory(jobs, bytes_per_worker, share=0.6):
    """At most `jobs` worker processes, and no more than fit into `share` of the free memory when each of them
    holds `bytes_per_worker` (a layout's per-cell arrays: every worker gets its own copy). At least 1."""
    free = available_memory()
    if free is None or bytes_per_worker <= 0:
        return jobs
    return max(1, min(jobs, int(share * free // bytes_per_worker)))


def add_jobs_argument(parser):
    parser.add_argument("--jobs", type=int, default=0, metavar="N",
                        help="worker processes for the block-by-block work. 0 (default) = one per processor "
                             f"core (here {default_jobs()}); 1 = single process, no pool")


@contextmanager
def worker_pool(jobs, initializer=None, initargs=()):
    """A pool of `jobs` processes, or None when jobs is 1. Leaving the block cancels what has not started."""
    if jobs <= 1:
        yield None
        return
    pool = ProcessPoolExecutor(max_workers=jobs, initializer=initializer, initargs=initargs)
    try:
        yield pool
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def in_order(pool, fn, tasks, window=None):
    """Yield fn(task) for every task, in the order of the tasks.

    At most `window` tasks are handed out and not yet consumed, so results cannot pile up in memory when
    the consumer (a file writer) is slower than the workers."""
    window = window or 4 * pool._max_workers
    pending = deque()
    tasks = iter(tasks)

    def fill():
        while len(pending) < window:
            try:
                task = next(tasks)
            except StopIteration:
                return
            pending.append(pool.submit(fn, task))

    fill()
    while pending:
        result = pending.popleft().result()
        fill()
        yield result


def batches(n_blocks, size):
    """(first, stop) block numbers of consecutive batches covering 0..n_blocks-1."""
    return [(b, min(b + size, n_blocks)) for b in range(0, n_blocks, size)]
