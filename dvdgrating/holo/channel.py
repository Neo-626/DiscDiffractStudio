"""Bytes -> channel levels for many sync frames at once (numpy or cupy).

Follows the EFMPlus main table from state 1 after each SYNC code, which is exactly what the recorder writes for the
picture's bytes (the engine only uses bytes and strings that leave the recorder no choice there). Where the recorder
does choose (bytes 0..87 and some state-1/4 bytes of the uncontrolled header/parity bytes, and which SYNC variant),
this takes the main table and the primary SYNC: those bytes are random data either way. Each frame's starting level
(land or pit) is given by the caller: on a real disc it is the recorder's DSV decision, unknown, so the simulation
draws it at random.

Frame layout (dvd_chain): frame k of a sector (0..25) is row k // 2, half k % 2. Controlled (payload) bytes:
row 12 (PO parity): none; half 0: all 91 except the 12 header bytes of row 0; half 1: bytes 0..80 except bytes
77..80 of row 11 (EDC); bytes 81..90 of half 1 are PI parity.
"""
import numpy as np

from .. import CHANNEL_BIT_NM
from ..efmplus import FIRST_SYNC_CATEGORIES, SECOND_SYNC_CATEGORIES
from ..tables import default_tables

FRAMES_PER_SECTOR = 26
FRAME_BITS = 1488                       # channel bits of a sync frame (32 of SYNC, 91 bytes of 16)
T_MM = CHANNEL_BIT_NM * 1e-6           # a channel bit along the track


def frame_layout():
    """(26, 91) payload index of each byte of each frame of a sector, -1 where the byte is not ours; (26,) category."""
    pay = np.full((FRAMES_PER_SECTOR, 91), -1, dtype=np.int32)
    cat = np.zeros(FRAMES_PER_SECTOR, dtype=np.int32)
    for k in range(FRAMES_PER_SECTOR):
        row, half = divmod(k, 2)
        cat[k] = (FIRST_SYNC_CATEGORIES if half == 0 else SECOND_SYNC_CATEGORIES)[row]
        if row == 12:
            continue
        for i in range(91):
            col = half * 91 + i
            if col >= 172:                     # PI
                continue
            fb = row * 172 + col
            p = fb - 12
            if 0 <= p < 2048:
                pay[k, i] = p
    return pay, cat


PAYLOAD_OF, CATEGORY_OF = frame_layout()


class FastEfm:
    def __init__(self, xp=np):
        T = default_tables()
        self.xp = xp
        self.main_word = xp.asarray(T.main_word.astype(np.int32))
        self.main_next = xp.asarray(T.main_next.astype(np.int32) - 1)
        words = np.arange(65536, dtype=np.uint32)
        bits = ((words[:, None] >> np.arange(15, -1, -1, dtype=np.uint32)[None, :]) & 1).astype(np.uint8)
        self.bits = xp.asarray(bits)
        self.sync = T.sync                                  # [group, primary/secondary, category]

    def encode(self, data, category, start_land):
        """data (F, 91) uint8, category (F,) int, start_land (F,) bool -> (F, 1488) int8, +1 land, -1 pit."""
        xp = self.xp
        data = xp.asarray(data)
        F = data.shape[0]
        sw = xp.asarray(self.sync[0, 0, np.asarray(category if xp is np else xp.asnumpy(xp.asarray(category)))].astype(np.int64))
        words = xp.empty((F, 93), dtype=xp.int32)
        words[:, 0] = (sw >> 16) & 0xFFFF
        words[:, 1] = sw & 0xFFFF
        state = xp.zeros(F, dtype=xp.int32)
        d = data.astype(xp.int32)
        for i in range(91):
            b = d[:, i]
            words[:, 2 + i] = self.main_word[b, state]
            state = self.main_next[b, state]
        bits = self.bits[words].reshape(F, 1488)
        tog = (xp.cumsum(bits, axis=1, dtype=xp.int32) & 1).astype(xp.int8)
        land = xp.asarray(start_land).astype(xp.int8)[:, None]
        # level is land (+1) where start_land xor toggles is 1
        lv = (land ^ tog).astype(xp.int8)
        return lv * 2 - 1


def check_against_engine(n=200, seed=3):
    """Encode frames of real string carriers and filler both ways; returns the share of frames whose user part
    agrees bit for bit (up to the starting level)."""
    from .. import strings
    from ..efmplus import Boundary, EfmPlusEncoder
    rng = np.random.default_rng(seed)
    enc, fast = EfmPlusEncoder(), FastEfm(np)
    periods = [16.0, 14.2, 12.0, 11.09, 10.0, 9.0, 8.5]
    frames = []
    for k in range(n):
        s = strings.get(periods[k % len(periods)], save=False)
        cut = int(rng.integers(0, 92))
        frames.append(np.concatenate([np.asarray(s.data[:cut], dtype=np.uint8), np.full(91 - cut, 0xA5, np.uint8)]))
    frames = np.stack(frames)
    ours = fast.encode(frames, np.zeros(n, dtype=np.int32), np.ones(n, dtype=bool))
    same = 0
    for k in range(n):
        lv, _, _ = enc.encode_sync_frame(frames[k], 0, Boundary(1, 0, True))
        ref = lv[32:].astype(np.int8) * 2 - 1
        a = ours[k, 32:]
        same += int(np.array_equal(a, ref) or np.array_equal(a, -ref))
    return same / n
