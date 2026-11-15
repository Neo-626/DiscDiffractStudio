"""DVD data path before modulation: data frame (ID/IED/EDC), sector scrambler, ECC block
(RS-PC, PO/PI), row interleaving, and the position of every payload byte in the channel stream.

References: ECMA-267 (DVD-ROM) sections on data frames, scrambling, ECC blocks and recording
frames; implementation cross-checked against DiscImageStudio's DvdDataFrameBuilder /
DvdEccBlockEncoder and their published test vectors.
"""
import numpy as np

from . import BITS_PER_SYNC_FRAME, BITS_PER_SECTOR

PAYLOAD_BYTES = 2048
FRAME_BYTES = 2064
DATA_COLUMNS = 172
ECC_COLUMNS = 182
DATA_ROWS = 192
ECC_ROWS = 208
SECTORS_PER_BLOCK = 16
DEFAULT_PSN_OFFSET = 0x30000     # DVD-R/-RW data zone: PSN = LBA + 0x30000

# ---------------------------------------------------------------- GF(256)
_EXP = np.zeros(512, dtype=np.int32)
_LOG = np.zeros(256, dtype=np.int32)
_v = 1
for _e in range(255):
    _EXP[_e] = _v
    _LOG[_v] = _e
    _v <<= 1
    if _v & 0x100:
        _v ^= 0x11D
for _e in range(255, 512):
    _EXP[_e] = _EXP[_e - 255]


def gf_mul_scalar(a, b):
    """Elementwise GF(256) product of array `a` with scalar `b`."""
    a = np.asarray(a, dtype=np.int32)
    if b == 0:
        return np.zeros_like(a)
    out = _EXP[_LOG[a] + _LOG[b]]
    return np.where(a == 0, 0, out)


def build_generator(parity):
    poly = [1]
    for root in range(parity):
        alpha = int(_EXP[root])
        nxt = [0] * (len(poly) + 1)
        for i, c in enumerate(poly):
            nxt[i] ^= c
            nxt[i + 1] ^= int(gf_mul_scalar(np.array([c]), alpha)[0])
        poly = nxt
    return poly


_GEN = {2: build_generator(2), 10: build_generator(10), 16: build_generator(16)}


def rs_parity(data, parity):
    """Systematic RS parity (`parity` bytes) for data arranged as (n_bytes, n_codewords)."""
    data = np.asarray(data, dtype=np.int32)
    if data.ndim == 1:
        data = data[:, None]
    gen = _GEN[parity]
    p = np.zeros((parity, data.shape[1]), dtype=np.int32)
    for row in data:
        fb = row ^ p[0]
        for i in range(parity - 1):
            p[i] = p[i + 1] ^ gf_mul_scalar(fb, gen[i + 1])
        p[parity - 1] = gf_mul_scalar(fb, gen[parity])
    return p.astype(np.uint8)


# ---------------------------------------------------------------- EDC
def _edc_table():
    poly = 0x80000011
    tbl = np.zeros(256, dtype=np.uint64)
    for b in range(256):
        r = b << 24
        for _ in range(8):
            r = ((r << 1) ^ poly) & 0xFFFFFFFF if r & 0x80000000 else (r << 1) & 0xFFFFFFFF
        tbl[b] = r
    return tbl


_EDC_TABLE = _edc_table()


def compute_edc(data):
    r = 0
    tbl = _EDC_TABLE
    for b in bytes(data):
        r = (int(tbl[((r >> 24) ^ b) & 0xFF]) ^ ((r << 8) & 0xFFFFFFFF)) & 0xFFFFFFFF
    return r


# ---------------------------------------------------------------- scrambler
SCRAMBLER_PRESETS = [0x0001, 0x5500, 0x0002, 0x2A00, 0x0004, 0x5400, 0x0008, 0x2800,
                     0x0010, 0x5000, 0x0020, 0x2001, 0x0040, 0x4002, 0x0080, 0x0005]


def _build_masks():
    masks = np.zeros((16, PAYLOAD_BYTES), dtype=np.uint8)
    for k, preset in enumerate(SCRAMBLER_PRESETS):
        r = preset
        for i in range(PAYLOAD_BYTES):
            masks[k, i] = r & 0xFF
            for _ in range(8):
                fb = ((r >> 14) ^ (r >> 10)) & 1
                r = ((r << 1) | fb) & 0x7FFF
        masks[k] = masks[k]
    return masks


SCRAMBLER_MASKS = _build_masks()


def scrambler_mask(psn):
    return SCRAMBLER_MASKS[(psn >> 4) & 0xF]


def scramble_payload(payload, psn):
    """P <-> Q is its own inverse: returns payload XOR mask(psn)."""
    return np.bitwise_xor(np.asarray(payload, dtype=np.uint8), scrambler_mask(psn))


# ---------------------------------------------------------------- frames
def build_data_frame(payload, psn):
    """2064-byte data frame: ID(4) IED(2) RSV(6) payload(2048) EDC(4); payload unscrambled."""
    payload = np.asarray(payload, dtype=np.uint8)
    if payload.size != PAYLOAD_BYTES:
        raise ValueError("payload must be 2048 bytes")
    frame = np.zeros(FRAME_BYTES, dtype=np.uint8)
    frame[0] = 0x00
    frame[1] = (psn >> 16) & 0xFF
    frame[2] = (psn >> 8) & 0xFF
    frame[3] = psn & 0xFF
    frame[4:6] = rs_parity(frame[0:4], 2)[:, 0]
    frame[12:12 + PAYLOAD_BYTES] = payload
    edc = compute_edc(frame[:2060].tobytes())
    frame[2060:2064] = [(edc >> 24) & 0xFF, (edc >> 16) & 0xFF, (edc >> 8) & 0xFF, edc & 0xFF]
    return frame


def build_scrambled_frame(payload, psn):
    frame = build_data_frame(payload, psn)
    frame[12:12 + PAYLOAD_BYTES] ^= scrambler_mask(psn)
    return frame


def build_ecc_block(payloads, first_psn):
    """payloads: 16 x 2048 bytes -> ECC block (208 x 182) before interleaving."""
    payloads = np.asarray(payloads, dtype=np.uint8).reshape(SECTORS_PER_BLOCK, PAYLOAD_BYTES)
    if first_psn & 0xF:
        raise ValueError("ECC block must start on a 16-sector boundary")
    ecc = np.zeros((ECC_ROWS, ECC_COLUMNS), dtype=np.uint8)
    for s in range(SECTORS_PER_BLOCK):
        frame = build_scrambled_frame(payloads[s], first_psn + s).reshape(12, DATA_COLUMNS)
        ecc[s * 12:(s + 1) * 12, :DATA_COLUMNS] = frame
    ecc[DATA_ROWS:, :DATA_COLUMNS] = rs_parity(ecc[:DATA_ROWS, :DATA_COLUMNS], 16)          # PO, per column
    ecc[:, DATA_COLUMNS:] = rs_parity(ecc[:, :DATA_COLUMNS].T, 10).T                          # PI, per row
    return ecc


def interleave_recording_frames(ecc):
    """Insert one PO row after every 12 data rows -> 16 sectors x 13 rows."""
    frames = np.zeros_like(ecc)
    for src in range(DATA_ROWS):
        frames[src + src // 12] = ecc[src]
    for k in range(16):
        frames[13 * k + 12] = ecc[DATA_ROWS + k]
    return frames


def build_recording_frames(payloads, first_psn):
    return interleave_recording_frames(build_ecc_block(payloads, first_psn))


# ---------------------------------------------------------------- positions
def payload_run_layout():
    """For payload index p (0..2047): (row, half, index_in_run, run_length).

    Rows 0..11 of a sector each hold 172 data-frame bytes split into two sync frames of
    91 + 81 bytes; the 12 header bytes sit at the start of row 0 and the 4 EDC bytes at the
    end of row 11, so the controllable runs are 79/81 (row 0), 91/81 (rows 1..10), 91/77 (row 11).
    """
    p = np.arange(PAYLOAD_BYTES)
    fb = 12 + p
    row = fb // DATA_COLUMNS
    col = fb % DATA_COLUMNS
    half = (col >= 91).astype(int)
    idx = np.where(half == 0, col, col - 91)
    run_len = np.where(half == 0, 91, 81)
    run_len = np.where((row == 0) & (half == 0), 79, run_len)
    run_len = np.where((row == 11) & (half == 1), 77, run_len)
    idx = np.where((row == 0) & (half == 0), col - 12, idx)
    return row, half, idx, run_len


def payload_channel_center(lba, payload_index):
    """Absolute channel-bit index of the centre of a payload byte's code word."""
    p = np.asarray(payload_index)
    fb = 12 + p
    row = fb // DATA_COLUMNS
    col = fb % DATA_COLUMNS
    return (np.asarray(lba, dtype=np.int64) * BITS_PER_SECTOR
            + (row * 2 + col // 91) * BITS_PER_SYNC_FRAME + 32 + (col % 91) * 16 + 8)
