"""Carriers of any period: a fixed string of bytes, written from its first byte.

A single repeated byte gives only a handful of periods (16T, 10.67T, 8T, 6.4T). For any other period
the synthesiser picks a string of 91 bytes (one sync frame's worth) whose pit pattern follows a cosine
of that period, starting from EFMPlus state 1 with no trailing zeros. That is the modulator's state
  * right after a SYNC code, and
  * after the filler byte 0xA5 once it has settled (two 0xA5 from any state are enough).
So a lit stretch of n bytes is simply the first n bytes of the string, provided it starts at the
beginning of a sync frame or behind enough filler. Every sync frame starts the string again.

What follows a lit stretch inside a sync frame is always the filler byte. For a few prefix lengths
the filler's first code word would leave the recorder a choice (state 1/4 alternative); those lengths
are listed in `bad_lengths` and the writer shortens such a stretch by a byte or two.

Strings are cached in data/string_carriers.json; synthesis is deterministic, the cache only saves time.
"""
import json
import os
from dataclasses import dataclass

import numpy as np

from . import CHANNEL_BIT_NM
from .carriers import IDEAL_SQUARE, step, waveform

RUN_BYTES = 91            # payload bytes of the longest sync frame: no lit stretch is longer
FILLER = 0xA5
VARIANTS = 256            # code space per carrier group (see multiview): room for period variants (the codes are
                          # worked out afresh for every layout and are not kept in any file)
_NFFT = 1 << 15
_CACHE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "string_carriers.json")
_cache = None
_dirty = False            # strings were synthesised since the cache file was read or written
_synth = None


def spectrum_lines(levels, min_amp=0.02, sep=2.5, keep=10):
    """Peaks of the Hann-windowed spectrum of a +-1 waveform: [(period_bits, amplitude), ...], strongest first.
    A +-1 square wave has amplitude 0.637."""
    levels = np.asarray(levels, dtype=np.float64)
    freq = np.fft.rfftfreq(_NFFT)
    w = np.hanning(levels.size)
    X = np.abs(np.fft.rfft(levels * w, n=_NFFT)) / w.sum()
    X[freq < 1 / 40] = 0
    idx = np.flatnonzero((X[1:-1] > X[:-2]) & (X[1:-1] >= X[2:]) & (X[1:-1] >= min_amp)) + 1
    idx = idx[np.argsort(-X[idx])]
    kept = []
    for i in idx:
        if all(abs(freq[i] - freq[j]) > sep / levels.size for j in kept):
            kept.append(i)
    return [(float(1 / freq[i]), float(X[i])) for i in kept[:keep]]


def bad_prefix_lengths(data):
    """Prefix lengths n (1..len-1) after which the filler byte would be illegal or leave the recorder a choice."""
    bad = []
    s, tz = 0, 0
    for n, v in enumerate(data[:-1], start=1):
        _, _, _, s, tz = step(int(v), s, tz)
        ok, amb, _, _, _ = step(FILLER, s, tz)
        if amb or not ok:
            bad.append(n)
    return tuple(bad)


@dataclass
class StringCarrier:
    period_bits: float            # the period asked for
    data: np.ndarray              # (91,) uint8, scrambled-domain bytes
    lines: list                   # [(period_bits, amplitude), ...] of the whole string, strongest first
    bad_lengths: tuple            # see bad_prefix_lengths

    @property
    def amplitude(self):
        """Amplitude of the strongest line relative to an ideal square wave."""
        return self.lines[0][1] / IDEAL_SQUARE

    @property
    def period_um(self):
        return self.lines[0][0] * CHANNEL_BIT_NM * 1e-3

    def trim_table(self):
        """trim[L]: bytes to drop from the end of a lit stretch of L bytes that is followed by filler."""
        bad = set(self.bad_lengths)
        out = np.zeros(RUN_BYTES + 1, dtype=np.int16)
        for L in range(RUN_BYTES + 1):
            t = 0
            while L - t in bad:
                t += 1
            out[L] = t
        return out

    def to_json(self):
        return {"period_bits": float(self.period_bits), "bytes_hex": self.data.tobytes().hex(),
                "lines": [[float(p), float(a)] for p, a in self.lines], "bad_lengths": list(self.bad_lengths)}

    @staticmethod
    def from_json(d):
        data = np.frombuffer(bytes.fromhex(d["bytes_hex"]), dtype=np.uint8).copy()
        return StringCarrier(float(d["period_bits"]), data, [tuple(x) for x in d["lines"]], tuple(d["bad_lengths"]))


def from_bytes(period_bits, data):
    """A carrier from a byte string made elsewhere; checks that it is deterministic from state 1."""
    data = np.asarray(data, dtype=np.uint8)
    if data.size != RUN_BYTES:
        raise ValueError(f"a carrier string has {RUN_BYTES} bytes")
    lv, amb, _ = waveform(data)
    if amb:
        raise ValueError(f"byte(s) {amb} of the string leave the recorder a choice")
    return StringCarrier(float(period_bits), data.copy(), spectrum_lines(lv), bad_prefix_lengths(data))


def synthesize(period_bits, phases=16, beam=64):
    """Best of `phases` start phases, each a beam search over the deterministic bytes."""
    global _synth
    if _synth is None:
        from .synth import GratingSynthesizer
        _synth = GratingSynthesizer()
    best = None
    for k in range(phases):
        r = _synth.synthesize(RUN_BYTES, period_bits, phase=2 * np.pi * k / phases, init_state=1, init_tz=0,
                              init_is_land=True, beam=beam)
        if best is None or r.score > best.score:
            best = r
    return from_bytes(period_bits, best.bytes)


def _key(period_bits):
    return repr(float(period_bits))          # the exact number: the string depends on every digit of it


def get(period_bits, use_cache=True, save=True):
    """The carrier for a period (in channel bits), from the cache when it is there.
    save=False keeps a new string in memory only; call save_cache() after a batch."""
    global _cache, _dirty
    if not use_cache:
        return synthesize(period_bits)
    if _cache is None:
        _cache = {}
        if os.path.exists(_CACHE_PATH):
            with open(_CACHE_PATH, encoding="utf-8") as f:
                _cache = {k: StringCarrier.from_json(v) for k, v in json.load(f).items()}
    k = _key(period_bits)
    if k not in _cache:
        _cache[k] = synthesize(period_bits)
        _dirty = True
        if save:
            save_cache()
    return _cache[k]


def save_cache():
    """Write the cache file if strings were synthesised since it was read; otherwise it is left alone."""
    global _dirty
    if _cache and _dirty:
        tmp = _CACHE_PATH + ".tmp"
        try:
            if os.path.exists(_CACHE_PATH):                # another program may have added strings since it was read
                with open(_CACHE_PATH, encoding="utf-8") as f:
                    for k, v in json.load(f).items():
                        if k not in _cache:
                            _cache[k] = StringCarrier.from_json(v)
        except (OSError, ValueError):
            pass
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({k: v.to_json() for k, v in sorted(_cache.items(), key=lambda kv: float(kv[0]))}, f, indent=0)
            os.replace(tmp, _CACHE_PATH)
        except OSError:                    # a folder that cannot be written to: the strings stay in memory, and
            return                         # are synthesised again next time (the result is the same)
        _dirty = False


@dataclass
class CarrierGroup:
    """One view's carrier: a string carrier, or several of slightly different period ("variants") with a
    map saying which one each cell uses. The variant is taken where a lit stretch begins and kept to its end.

    variant: None, or (ny, nx) integer array of indices into `strings` (row 0 = top, like the picture)."""
    strings: list
    variant: np.ndarray = None
    nominal: int = 0                       # index of the variant with the nominal period

    @property
    def period_bits(self):
        return self.strings[self.nominal].period_bits

    @property
    def lines(self):
        return self.strings[self.nominal].lines

    def stretch(self):
        """(ny, nx) period of the variant used in each cell relative to the nominal one, or None."""
        if self.variant is None:
            return None
        p = np.array([s.period_bits for s in self.strings])
        return (p / p[self.nominal])[self.variant]

    def to_json(self):
        return {"strings": [s.to_json() for s in self.strings], "nominal": int(self.nominal),
                "has_variant_map": self.variant is not None}

    @staticmethod
    def from_json(d, variant=None):
        return CarrierGroup([StringCarrier.from_json(s) for s in d["strings"]], variant, int(d.get("nominal", 0)))


def group(period_bits):
    """A carrier group with a single string."""
    return CarrierGroup([get(period_bits)])
