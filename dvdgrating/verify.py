"""Check a block of a multi-view layout against the pits it turns into.

chain_check() takes the codes of one ECC block (what the layout wants where), writes the carrier strings
out, pushes the bytes through the whole recording chain (sector headers, EDC, scrambler, PI/PO parity, SYNC,
EFMPlus with DSV control) and compares the pits with the design:
  * every lit stretch of a string carrier must show exactly the waveform of that many bytes of its string
    (or its complement: which of pit and land comes first is the recorder's business);
  * it must begin where the modulator state is known (start of a sync frame, or behind settled filler) and,
    where our own byte follows it, that byte must be a filler without alternatives;
  * every other payload code word must have the transition count of its byte;
  * run lengths must stay within 3T..11T.
"""
import numpy as np

from . import carriers
from . import dvd_chain as dc
from .efmplus import check_run_lengths, encode_recording_frames
from .multiview import STRING_CODE, _FRAME_START
from .strings import FILLER, VARIANTS
from .tables import default_tables

_CENTRES = None
_EXPECTED = None


def expected_transitions():
    """Transitions inside the code word of each byte value, -1 where it depends on the state."""
    global _EXPECTED
    if _EXPECTED is None:
        T = default_tables()
        _EXPECTED = np.full(256, -1)
        for v in range(256):
            counts = {int(T.popcount[T.main_word[v, s]]) for s in range(4)}
            if len(counts) == 1:
                _EXPECTED[v] = counts.pop()
    return _EXPECTED


def new_tally():
    return {"blocks": 0, "wanted": 0, "lit": 0, "runs": 0, "mismatched": 0, "ambiguous": 0, "unknown_start": 0,
            "shortened": 0, "rll_violations": 0, "single_words": 0, "single_mismatch": 0, "longest": 0,
            "variants": set()}


def chain_check(layout, codes, psn, tally=None, q=None, skip=None):
    """Check one ECC block. codes: (16, 2048) from the layout; psn: of its first sector.
    q: the bytes actually written (default: what the layout makes of the codes). skip: (16, 2048) bool, bytes that are
    not the layout's (dvdgrating.holo wrote them; checked there): left out of the code-word tally.
    Returns (tally, levels, q, lit)."""
    global _CENTRES
    if _CENTRES is None:
        _CENTRES = dc.payload_channel_center(np.arange(16)[:, None], np.arange(dc.PAYLOAD_BYTES)[None, :])
    tally = new_tally() if tally is None else tally
    codes = np.asarray(codes)
    if layout.groups and (codes >= STRING_CODE).any():
        q_design, lit = layout.resolve_strings(codes)
    else:
        q_design, lit = codes.astype(np.uint8), np.zeros(codes.shape, dtype=bool)
    q = q_design if q is None else q
    levels, _ = encode_recording_frames(dc.build_recording_frames(q ^ dc.scrambler_mask(psn)[None, :], psn))
    x = levels.astype(np.int8) * 2 - 1
    tally["blocks"] += 1
    tally["wanted"] += int(np.count_nonzero(codes >= STRING_CODE))
    tally["lit"] += int(lit.sum())
    tally["rll_violations"] += len(check_run_lengths(levels))
    # code words that are not part of a string: transition count of the byte
    marks = np.zeros(levels.size + 1, dtype=np.int64)
    marks[np.flatnonzero(np.diff(levels.astype(np.int8)) != 0) + 1] = 1
    csum = np.concatenate([[0], np.cumsum(marks)])
    n_tr = csum[_CENTRES + 8] - csum[_CENTRES - 8]
    want_tr = expected_transitions()[q]
    single = ~lit & (want_tr >= 0)
    if skip is not None:
        single &= ~np.asarray(skip).reshape(single.shape)
    tally["single_words"] += int(single.sum())
    tally["single_mismatch"] += int(np.count_nonzero(n_tr[single] != want_tr[single]))
    # the stretches checked: the layout's own, not those dvdgrating.holo searched again (a picture written the C' way
    # shares ECC blocks with the pictures around it, and its searched bytes are not stretches of theirs)
    runs = lit if skip is None else lit & ~np.asarray(skip).reshape(lit.shape)
    if not runs.any():
        return tally, levels, q, lit
    tally["variants"] |= {int(c) - STRING_CODE for c in np.unique(codes[runs])}
    for s in np.flatnonzero(runs.any(axis=1)):
        p = 0
        while p < dc.PAYLOAD_BYTES:
            if not runs[s, p]:
                p += 1
                continue
            a = p
            g = (int(codes[s, a]) - STRING_CODE) // VARIANTS
            p += 1
            while (p < dc.PAYLOAD_BYTES and runs[s, p] and not _FRAME_START[p]
                   and (int(codes[s, p]) - STRING_CODE) // VARIANTS == g):
                p += 1
            data = layout._tab[int(codes[s, a]) - STRING_CODE][:p - a]
            tally["runs"] += 1
            tally["longest"] = max(tally["longest"], p - a)
            if not np.array_equal(q[s, a:p], data):
                tally["mismatched"] += 1
                continue
            want, amb, _ = carriers.waveform(data)                              # from state 1, land first
            got = x[_CENTRES[s, a] - 8:_CENTRES[s, p - 1] + 8]
            tally["mismatched"] += not (np.array_equal(got, want) or np.array_equal(got, -want))
            if p < dc.PAYLOAD_BYTES and not _FRAME_START[p]:                    # our own byte follows
                _, amb_after, _ = carriers.waveform(list(data) + [int(q[s, p])])
                tally["ambiguous"] += bool(amb or amb_after) or q[s, p] != FILLER or lit[s, p]
                tally["shortened"] += codes[s, p] >= STRING_CODE and (int(codes[s, p]) - STRING_CODE) // VARIANTS == g
            if not _FRAME_START[a]:                                             # what is in front of the stretch
                back = 0
                while a - back - 1 >= 0 and q[s, a - back - 1] == FILLER and not lit[s, a - back - 1]:
                    back += 1
                    if _FRAME_START[a - back]:
                        back = 99
                        break
                tally["unknown_start"] += back < 2
    return tally, levels, q, lit
