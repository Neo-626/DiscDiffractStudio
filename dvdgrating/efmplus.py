"""EFMPlus modulator with DSV control, word-level port of the two-stream strategy used by
DiscImageStudio (which in turn follows ECMA-267 Annex G).

What a real recorder decides for us and we cannot control:
  * for bytes 0..87 it may use the main or the substitution code word (DSV control);
  * for bytes 88..255 in state 1 or 4 it may use either the state-1 or the state-4 word
    when both respect the run-length limit (also DSV control);
  * which of the two SYNC variants starts each sync frame.
Everything else is deterministic given the byte stream.
"""
from dataclasses import dataclass, field

import numpy as np

from . import BITS_PER_SYNC_FRAME
from .tables import default_tables

BYTES_PER_SYNC_FRAME = 91


class RllViolation(Exception):
    pass


@dataclass
class Boundary:
    state: int = 1
    dsv: int = 0
    is_land: bool = True


@dataclass
class _Stream:
    state: int
    dsv: int
    is_land: bool
    tz: int                      # trailing zeros of the last appended word
    sync_primary: bool
    words: list = field(default_factory=list)

    def copy(self):
        return _Stream(self.state, self.dsv, self.is_land, self.tz, self.sync_primary, list(self.words))


class EfmPlusEncoder:
    def __init__(self, tables=None):
        self.T = tables or default_tables()

    # --- low level ---------------------------------------------------------
    def _can_append(self, stream, word):
        combined = stream.tz + int(self.T.leading_zeros[word])
        return 2 <= combined <= 10

    def _append_raw(self, stream, word):
        T = self.T
        lc = T.land_count_from_land[word] if stream.is_land else T.land_count_from_pit[word]
        stream.dsv += int(lc) * 2 - 16
        stream.is_land = bool(stream.is_land ^ (int(T.popcount[word]) & 1))
        stream.tz = int(T.trailing_zeros[word])
        stream.words.append(int(word))

    def _append(self, stream, word, next_state):
        if not self._can_append(stream, word):
            raise RllViolation(f"word 0x{word:04X} after {stream.tz} trailing zeros")
        self._append_raw(stream, word)
        stream.state = int(next_state)

    def _init_stream(self, boundary, sync, primary):
        s = _Stream(boundary.state, boundary.dsv, boundary.is_land, 0, primary)
        self._append_raw(s, (sync >> 16) & 0xFFFF)
        self._append_raw(s, sync & 0xFFFF)
        s.state = 1          # every SYNC code ends in a ONE -> state 1
        return s

    @staticmethod
    def _select(s1, s2):
        return s1 if abs(s1.dsv) <= abs(s2.dsv) else s2

    def _can_branch(self, value, stream):
        if stream.state not in (1, 4):
            return False
        T = self.T
        return self._can_append(stream, T.main_word[value, 0]) and self._can_append(stream, T.main_word[value, 3])

    def _branch(self, value, s1, s2):
        T = self.T
        self._append(s1, T.main_word[value, 0], T.main_next[value, 0])
        self._append(s2, T.main_word[value, 3], T.main_next[value, 3])

    def _append_main(self, value, stream):
        T = self.T
        self._append(stream, T.main_word[value, stream.state - 1], T.main_next[value, stream.state - 1])

    # --- replay ------------------------------------------------------------
    def replay(self, words, boundary, want_levels=True):
        """Expand a word list to physical levels; returns (levels or None, dsv, is_land)."""
        T = self.T
        is_land = boundary.is_land
        dsv = boundary.dsv
        out = np.empty((len(words), 16), dtype=np.uint8) if want_levels else None
        for i, w in enumerate(words):
            if want_levels:
                out[i] = (T.levels_from_land if is_land else T.levels_from_pit)[w]
            lc = T.land_count_from_land[w] if is_land else T.land_count_from_pit[w]
            dsv += int(lc) * 2 - 16
            is_land = bool(is_land ^ (int(T.popcount[w]) & 1))
        return (out.reshape(-1) if want_levels else None), dsv, is_land

    # --- public ------------------------------------------------------------
    def encode_sync_frame(self, values, sync_category, boundary):
        """Encode 91 bytes preceded by a SYNC code. Returns (levels[1488], Boundary, words)."""
        if len(values) != BYTES_PER_SYNC_FRAME:
            raise ValueError("a sync frame holds 91 bytes")
        T = self.T
        s1 = self._init_stream(boundary, T.sync_word(boundary.state, sync_category, True), True)
        s2 = self._init_stream(boundary, T.sync_word(boundary.state, sync_category, False), False)
        for value in values:
            value = int(value)
            if value <= 87:
                sel = self._select(s1, s2)
                s1, s2 = sel.copy(), sel.copy()
                self._append(s1, T.main_word[value, s1.state - 1], T.main_next[value, s1.state - 1])
                self._append(s2, T.sub_word[value, s2.state - 1], T.sub_next[value, s2.state - 1])
                continue
            b1 = self._can_branch(value, s1)
            b2 = self._can_branch(value, s2)
            if b1 and b2:
                sel = self._select(s1, s2)
                s1, s2 = sel.copy(), sel.copy()
                self._branch(value, s1, s2)
            elif b1 or b2:
                eligible, other = (s1, s2) if b1 else (s2, s1)
                choose = abs(eligible.dsv) < abs(other.dsv) or (abs(eligible.dsv) == abs(other.dsv) and b1)
                if choose:
                    s1, s2 = eligible.copy(), eligible.copy()
                    self._branch(value, s1, s2)
                else:
                    self._append_main(value, s1)
                    self._append_main(value, s2)
            else:
                self._append_main(value, s1)
                self._append_main(value, s2)
        winner = self._select(s1, s2)
        words = winner.words
        if winner.dsv > 63 or winner.dsv < -64:
            alt = T.sync_word(boundary.state, sync_category, not winner.sync_primary)
            alt_words = [(alt >> 16) & 0xFFFF, alt & 0xFFFF] + words[2:]
            _, alt_dsv, _ = self.replay(alt_words, boundary, want_levels=False)
            if abs(alt_dsv) < abs(winner.dsv):
                words = alt_words
        levels, dsv, is_land = self.replay(words, boundary)
        assert levels.size == BITS_PER_SYNC_FRAME
        return levels, Boundary(winner.state, dsv, is_land), words


# sync categories per recording-frame row (first half, second half)
FIRST_SYNC_CATEGORIES = [0, 1, 2, 3, 4, 1, 2, 3, 4, 1, 2, 3, 4]
SECOND_SYNC_CATEGORIES = [5, 5, 5, 5, 5, 6, 6, 6, 6, 7, 7, 7, 7]


def encode_recording_frames(frames, boundary=None, encoder=None):
    """frames: 16 sectors x 13 rows x 182 bytes (already interleaved). Returns (levels, Boundary)."""
    frames = np.asarray(frames, dtype=np.uint8).reshape(-1, 182)
    if frames.shape[0] % 13:
        raise ValueError("recording frames come in 13-row sectors")
    enc = encoder or EfmPlusEncoder()
    boundary = boundary or Boundary()
    out = np.empty(frames.shape[0] * 2 * BITS_PER_SYNC_FRAME, dtype=np.uint8)
    pos = 0
    for r in range(frames.shape[0]):
        row = r % 13
        lv, boundary, _ = enc.encode_sync_frame(frames[r, :91], FIRST_SYNC_CATEGORIES[row], boundary)
        out[pos:pos + BITS_PER_SYNC_FRAME] = lv
        pos += BITS_PER_SYNC_FRAME
        lv, boundary, _ = enc.encode_sync_frame(frames[r, 91:], SECOND_SYNC_CATEGORIES[row], boundary)
        out[pos:pos + BITS_PER_SYNC_FRAME] = lv
        pos += BITS_PER_SYNC_FRAME
    return out, boundary


def check_run_lengths(levels, frame_bits=BITS_PER_SYNC_FRAME, sync_bits=32):
    """Verify 3T..11T spacing inside the data part of every sync frame. Returns list of violations."""
    levels = np.asarray(levels)
    bad = []
    for start in range(0, levels.size, frame_bits):
        seg = levels[start + sync_bits:start + frame_bits]
        idx = np.flatnonzero(seg[1:] != seg[:-1]) + 1
        gaps = np.diff(idx)
        wrong = gaps[(gaps < 3) | (gaps > 11)]
        if wrong.size:
            bad.append((start, wrong.tolist()))
    return bad
