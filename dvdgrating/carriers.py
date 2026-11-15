"""Single-byte carriers: one user byte repeated along the track is an exactly periodic pit pattern.

A picture built from such bytes can change carrier from one byte to the next, provided that
  * each byte falls into its steady EFMPlus state loop within a code word or two from wherever
    the previous byte left the modulator, and
  * the switch never offers the recorder a choice (state 1/4 alternatives, substitution table).
The helpers here establish both from the code tables, and give the exact line spectrum of the
steady pattern, which is what the viewing model needs.

States are 0..3 in this module (ECMA-267 states 1..4).
"""
import itertools
from math import gcd

import numpy as np

from . import CHANNEL_BIT_NM
from .tables import default_tables

IDEAL_SQUARE = 2 / np.pi

# bytes used for pictures: period in channel bits of the strongest line
PERIOD_BITS = {0x92: 16.0, 0xB9: 32.0 / 3, 0x66: 8.0, 0xA5: 6.4}


def step(value, state, tz, tables=None):
    """One main-table code word. Returns (legal, ambiguous, word, next_state, next_tz).

    ambiguous: a real recorder may write something else here (substitution table for bytes 0..87,
    or the state-1/state-4 alternative when both keep the run-length limit)."""
    T = tables or default_tables()
    w = int(T.main_word[value, state])
    legal = 2 <= tz + int(T.leading_zeros[w]) <= 10
    ambiguous = value <= 87
    if state in (0, 3):
        other = int(T.main_word[value, 3 if state == 0 else 0])
        ambiguous = ambiguous or 2 <= tz + int(T.leading_zeros[other]) <= 10
    return legal, ambiguous, w, int(T.main_next[value, state]) - 1, int(T.trailing_zeros[w])


def waveform(byte_seq, state=0, tz=0, land=True, tables=None):
    """+-1 levels (land = +1) of a byte sequence on the deterministic main-table path.

    Returns (levels, ambiguous_positions, (state, tz, land)). Raises ValueError on a run-length violation.
    The default start (state 1, no trailing zeros) is the situation right after a SYNC code."""
    T = tables or default_tables()
    out, amb = [], []
    for i, v in enumerate(byte_seq):
        legal, ambiguous, w, nxt, ntz = step(int(v), state, tz, T)
        if not legal:
            raise ValueError(f"run-length violation at byte {i} (0x{int(v):02X})")
        if ambiguous:
            amb.append(i)
        out.append(T.levels(w, land).astype(np.int8) * 2 - 1)
        land = T.final_is_land(w, land)
        state, tz = nxt, ntz
    return np.concatenate(out).astype(np.float64), amb, (state, tz, land)


def legal_entries(value, tables=None):
    """Every (state, tz) from which `value` can be written."""
    return [(s, tz) for s in range(4) for tz in range(0, 11) if step(value, s, tz, tables)[0]]


def steady_states(value, tables=None, settle=12):
    """The (state, tz) pairs the modulator cycles through once `value` has been repeated for a while,
    collected over every legal starting point. More than one loop can exist (0x92 has two)."""
    out = set()
    for s, tz in legal_entries(value, tables):
        for k in range(settle + 8):
            legal, _, _, s, tz = step(value, s, tz, tables)
            if not legal:
                raise ValueError(f"0x{value:02X} cannot be repeated")
            if k >= settle:
                out.add((s, tz))
    return sorted(out)


def switch_report(values, tables=None):
    """How every ordered pair of carrier bytes behaves at a switch.

    Returns {(a, b): {"legal": bool, "ambiguous": bool, "settle": code words of b written before the
    modulator is inside one of b's steady loops}}, worst case over all steady states of a."""
    rep = {}
    steady = {v: set(steady_states(v, tables)) for v in values}
    for a, b in itertools.permutations(values, 2):
        legal, ambiguous, settle = True, False, 0
        for s, tz in steady[a]:
            k = 0
            while legal and (s, tz) not in steady[b] and k < 8:
                ok, amb, _, s, tz = step(b, s, tz, tables)
                legal &= ok
                ambiguous |= amb
                k += 1
            settle = max(settle, k)
            for _ in range(4):                                   # the steady words themselves
                if not legal:
                    break
                ok, amb, _, s, tz = step(b, s, tz, tables)
                legal &= ok
                ambiguous |= amb
        rep[(a, b)] = {"legal": legal, "ambiguous": ambiguous, "settle": settle}
    return rep


def find_bridges(values, candidates=(0xA5, 0xB9, 0x92, 0x66), tables=None):
    """For every ordered pair of `values` whose switch is illegal or leaves the recorder a choice, a byte
    to write in place of the first byte of the new run so that both half-steps are clean.

    Returns [(a, b, bridge or None), ...]. Example: 0x66 -> 0x92 is ambiguous (after 0x66 the recorder may
    start 0x92 with either code word and land in its 10T/6T loop); 0x66 -> 0xA5 -> 0x92 is not."""
    values = sorted(set(int(v) for v in values))
    rep = switch_report(sorted(set(values) | set(candidates)), tables)

    def clean(pair):
        return rep[pair]["legal"] and not rep[pair]["ambiguous"]

    out = []
    for a, b in itertools.permutations(values, 2):
        if clean((a, b)):
            continue
        bridge = next((c for c in candidates if c not in (a, b) and clean((a, c)) and clean((c, b))), None)
        out.append((a, b, bridge))
    return out


def line_spectrum(cycle, state=0, tz=0, tables=None, min_amp=2e-3):
    """Exact lines of the steady pattern of a repeated byte cycle, entered from (state, tz).

    Returns [(period_bits, amplitude), ...] sorted by amplitude; a +-1 square wave has 0.637."""
    cycle = [int(v) for v in cycle]
    n_words = 32 * len(cycle) // gcd(32, len(cycle)) * 2      # whole number of loops for any state/polarity cycle
    lv, _, _ = waveform(cycle * (16 + n_words // len(cycle)), state, tz, True, tables)
    lv = lv[-16 * n_words:]
    X = np.abs(np.fft.rfft(lv)) / lv.size
    f = np.fft.rfftfreq(lv.size)
    keep = np.flatnonzero(X[1:] > min_amp) + 1
    return sorted(((float(1.0 / f[i]), float(X[i])) for i in keep), key=lambda x: -x[1])


def describe(value, tables=None):
    """One-line summary used in layout files."""
    lines = line_spectrum([value], tables=tables)
    period, amp = lines[0]
    others = ", ".join(f"{p * CHANNEL_BIT_NM / 1000:.3f} um:{a:.3f}" for p, a in lines[1:4])
    return (f"0x{value:02X}: {period:.2f}T = {period * CHANNEL_BIT_NM / 1000:.3f} um, amplitude {amp:.3f} "
            f"({amp / IDEAL_SQUARE:.2f} of an ideal square wave); weaker lines {others}")
