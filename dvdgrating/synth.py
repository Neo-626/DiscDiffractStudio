"""Grating synthesis: pick user bytes whose EFMPlus/NRZI waveform best matches a target
periodic waveform along the track.

Only *deterministic* choices are used by default:
  * bytes 88..255 (no substitution-table alternative), and
  * never a byte for which, in state 1 or 4, both the state-1 and the state-4 code words
    would be legal (the recorder could pick either for DSV control).
The recorder then reproduces the planned pit/land sequence exactly, except for the first
run of each sector (whose starting state follows the uncontrolled header bytes).
"""
from dataclasses import dataclass

import numpy as np

from .tables import default_tables


@dataclass
class SynthResult:
    bytes: np.ndarray       # chosen user bytes (scrambled-domain Q values)
    score: float            # correlation with the target
    ideal: float            # best possible correlation for any +-1 waveform
    phase: float
    period_bits: float
    levels: np.ndarray      # predicted +-1 waveform (land = +1)
    final_state: int

    @property
    def relative(self):
        return self.score / self.ideal if self.ideal else 0.0


class GratingSynthesizer:
    def __init__(self, tables=None, allowed_bytes=None, avoid_ambiguity=True):
        T = tables or default_tables()
        self.T = T
        cand = np.arange(88, 256) if allowed_bytes is None else np.array(sorted(set(int(b) for b in allowed_bytes)))
        self.cand = cand
        self.avoid_ambiguity = avoid_ambiguity
        words = T.main_word[cand]                                   # (C, 4)
        self.words = words
        self.next0 = T.main_next[cand].astype(np.int64) - 1         # next state as 0..3
        self.lz = T.leading_zeros[words].astype(np.int64)
        self.tz = T.trailing_zeros[words].astype(np.int64)
        self.pop1 = (T.popcount[words] & 1).astype(np.int64)
        lv_pit = T.levels_from_pit[words].astype(np.int8) * 2 - 1   # (C, 4, 16)
        lv_land = T.levels_from_land[words].astype(np.int8) * 2 - 1
        self.lv = np.stack([lv_pit, lv_land]).astype(np.float64)   # [is_land, C, state, 16]
        is_sub = cand <= 87
        V = np.zeros((4, 17, cand.size), dtype=bool)
        for s in range(4):
            for tzp in range(17):
                comb = tzp + self.lz[:, s]
                ok = (comb >= 2) & (comb <= 10)
                if avoid_ambiguity:
                    ok &= ~is_sub
                    if s == 0:
                        comb4 = tzp + self.lz[:, 3]
                        ok &= ~((comb4 >= 2) & (comb4 <= 10))
                    elif s == 3:
                        comb1 = tzp + self.lz[:, 0]
                        ok &= ~((comb1 >= 2) & (comb1 <= 10))
                V[s, tzp] = ok
        self.valid = V

    # ------------------------------------------------------------------
    def target_waveform(self, n_bytes, period_bits, phase=0.0, shape="cos"):
        n = np.arange(16 * n_bytes)
        arg = 2 * np.pi * n / period_bits + phase
        if shape == "cos":
            return np.cos(arg)
        return np.sign(np.cos(arg)) + 0.0

    def synthesize(self, n_bytes, period_bits, phase=0.0, init_state=1, init_tz=0, init_is_land=True,
                   beam=48, per_key=6, shape="cos"):
        t = self.target_waveform(n_bytes, period_bits, phase, shape)
        tseg = t.reshape(n_bytes, 16)
        C = self.cand.size
        ar = np.arange(C)
        score = np.zeros(1)
        state = np.array([init_state - 1])
        tz = np.array([init_tz])
        land = np.array([int(bool(init_is_land))])
        seq = np.zeros((1, 0), dtype=np.int64)
        for i in range(n_bytes):
            ok = self.valid[state, tz]                                           # (B, C)
            lv = self.lv[land[:, None], ar[None, :], state[:, None], :]          # (B, C, 16)
            delta = lv @ tseg[i]
            total = np.where(ok, score[:, None] + delta, -np.inf)
            flat = total.ravel()
            k = min(flat.size, beam * 4)
            top = np.argpartition(-flat, k - 1)[:k]
            top = top[np.argsort(-flat[top], kind="stable")]
            keep, counts = [], {}
            for f in top:
                if not np.isfinite(flat[f]):
                    break
                b, j = divmod(int(f), C)
                s = int(state[b])
                key = (int(self.next0[j, s]), int(self.tz[j, s]), int(land[b] ^ self.pop1[j, s]))
                c = counts.get(key, 0)
                if c >= per_key:
                    continue
                counts[key] = c + 1
                keep.append((b, j))
                if len(keep) >= beam:
                    break
            if not keep:
                raise RuntimeError(f"no legal continuation at byte {i}")
            bs = np.array([k[0] for k in keep])
            js = np.array([k[1] for k in keep])
            s_old = state[bs]
            score = flat[bs * C + js]
            land = land[bs] ^ self.pop1[js, s_old]
            tz = self.tz[js, s_old]
            state = self.next0[js, s_old]
            seq = np.concatenate([seq[bs], js[:, None]], axis=1)
        best = int(np.argmax(score))
        byte_seq = self.cand[seq[best]].astype(np.uint8)
        levels, _ = self.predict_levels(byte_seq, init_state, init_tz, init_is_land)
        return SynthResult(byte_seq, float(score[best]), float(np.abs(t).sum()), phase, period_bits,
                           levels, int(state[best]) + 1)

    def synthesize_best_phase(self, n_bytes, period_bits, n_phases=8, **kw):
        best = None
        for k in range(n_phases):
            r = self.synthesize(n_bytes, period_bits, phase=2 * np.pi * k / n_phases, **kw)
            if best is None or r.score > best.score:
                best = r
        return best

    # ------------------------------------------------------------------
    def predict_levels(self, byte_seq, init_state=1, init_tz=0, init_is_land=True):
        """Deterministic main-table path. Returns (+-1 levels, number of ambiguous positions)."""
        T = self.T
        s = init_state - 1
        tz = init_tz
        land = bool(init_is_land)
        out = []
        ambiguous = 0
        for v in byte_seq:
            v = int(v)
            w = int(T.main_word[v, s])
            if v <= 87:
                ambiguous += 1
            elif s in (0, 3):
                other = int(T.main_word[v, 3 if s == 0 else 0])
                if 2 <= tz + int(T.leading_zeros[other]) <= 10:
                    ambiguous += 1
            if not (2 <= tz + int(T.leading_zeros[w]) <= 10):
                raise ValueError("RLL violation in deterministic path")
            out.append(T.levels(w, land).astype(np.int8) * 2 - 1)
            land = T.final_is_land(w, land)
            tz = int(T.trailing_zeros[w])
            s = int(T.main_next[v, s]) - 1
        return np.concatenate(out).astype(np.float64), ambiguous
