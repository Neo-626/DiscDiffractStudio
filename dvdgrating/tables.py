"""EFMPlus code tables (ECMA-267 Annex G / Table 4) and per-word NRZI metrics."""
import json
import os

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
DATA_PATH = os.path.join(os.path.dirname(_HERE), "data", "efmplus_tables.json")


class EfmTables:
    """Loads the tables once and precomputes NRZI metrics for every 16-bit word.

    Conventions (same as ECMA-267 and DiscImageStudio):
      * a code word is written MSB first; a 1 bit is a transition (NRZI);
      * the physical level toggles *at* a 1 bit, so level[k] = initial ^ parity(bits[0..k]);
      * is_land=True means the current level is a land (reflective), False a pit/mark.
    """

    def __init__(self, path=DATA_PATH):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        main = np.array(d["main"], dtype=np.int64)          # (256, 4, 2)
        sub = np.array(d["substitution"], dtype=np.int64)   # (88, 4, 2)
        self.main_word = main[:, :, 0].astype(np.uint16)    # [byte, state-1]
        self.main_next = main[:, :, 1].astype(np.uint8)
        self.sub_word = sub[:, :, 0].astype(np.uint16)
        self.sub_next = sub[:, :, 1].astype(np.uint8)
        self.sync = np.array(d["sync"], dtype=np.uint32)    # [group, primary(0)/secondary(1), category]

        words = np.arange(65536, dtype=np.uint32)
        shifts = np.arange(15, -1, -1, dtype=np.uint32)
        bits = ((words[:, None] >> shifts[None, :]) & 1).astype(np.uint8)   # (65536, 16), MSB first
        toggles = (np.cumsum(bits, axis=1) & 1).astype(np.uint8)
        # levels[k] when the level before the word is land (1) / pit (0)
        self.levels_from_land = (1 ^ toggles).astype(np.uint8)
        self.levels_from_pit = toggles
        self.land_count_from_land = self.levels_from_land.sum(axis=1).astype(np.int16)
        self.land_count_from_pit = self.levels_from_pit.sum(axis=1).astype(np.int16)
        self.popcount = bits.sum(axis=1).astype(np.int16)
        any_one = self.popcount > 0
        first_one = np.argmax(bits, axis=1)
        last_one = 15 - np.argmax(bits[:, ::-1], axis=1)
        self.leading_zeros = np.where(any_one, first_one, 16).astype(np.int16)
        self.trailing_zeros = np.where(any_one, 15 - last_one, 16).astype(np.int16)

    # --- convenience -------------------------------------------------------
    def levels(self, word, is_land):
        """16 physical levels (1 = land, 0 = pit) produced by `word` entered at level `is_land`."""
        return (self.levels_from_land if is_land else self.levels_from_pit)[word]

    def land_count(self, word, is_land):
        return int((self.land_count_from_land if is_land else self.land_count_from_pit)[word])

    def final_is_land(self, word, is_land):
        return bool(is_land ^ (int(self.popcount[word]) & 1))

    def sync_word(self, state, category, primary=True):
        group = 0 if state <= 2 else 1
        return int(self.sync[group, 0 if primary else 1, category])


_DEFAULT = None


def default_tables():
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = EfmTables()
    return _DEFAULT
