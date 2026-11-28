"""White-light pre-compensation of a 3D model's views: choose what is written by what the eye sees.

Under a white lamp an eye does not see one view: every view's grating sends it some colour (lambda = P u), so it sees
a band of neighbouring views mixed (about 3 views either side at 50 cm with a white LED). Without compensation each
point (or cell) gives view v the power "brightness of v x white gain". Here instead, per point, the line powers are
those that make 97 eye positions along the eye line see what they should (the nearest view's brightness) as closely as
possible through that mixing: a non-negative least squares problem (FISTA on the graphics card), the mixing matrix from
an eye model (LED x ybar, pupil FWHM 0.011 per um, lamp +-0.007 in u). A white point keeps the same total power (sum
of the gains), so "fully lit" means the same as without compensation.

Opt-in per model object ("white_comp": true); without it nothing changes."""
import math

import numpy as np

from ..viewing import cmf_xyz, lamp_spectrum, tangential_u
from .cprime import LAMBDA0_MM

N_EYES = 97
PUPIL_FWHM_PER_UM = 0.011
LAMP_HALF_U = 0.007
ITERS = 600
CHUNK = 400_000


def mixing(eyes_x, eye_z, lamp, centre, lamp_kind="led", eyes3=None):
    """(K (97, nv) what each eye position sees from unit power on each view's line, nearest view of each position).
    eyes_x sorted (as PointsField takes them), the eyes at (x, 0, eye_z); or eyes3 (nv, 3), the views' eye points in
    order along a straight line of any direction (a picture looked at by tilting has them one above the other).
    lamp and centre in the same frame as the eyes, hub at the origin."""
    cx, cy = float(centre[0]), float(centre[1])
    lamp = np.asarray(lamp, dtype=np.float64)
    if eyes3 is None:                                     # eyes along x at height 0
        xs = np.asarray(eyes_x, dtype=np.float64)

        def u(x):
            return abs(float(tangential_u(cx, cy, np.array([x, 0.0, eye_z]), lamp)))
    else:
        E = np.asarray(eyes3, dtype=np.float64).reshape(-1, 3)
        a, b = E[0], E[-1]
        direction = (b - a) / max(float(np.linalg.norm(b - a)), 1e-12)
        xs = (E - a) @ direction                          # each view's place along the eye line

        def u(x):
            return abs(float(tangential_u(cx, cy, a + x * direction, lamp)))
    d = (xs[-1] - xs[0]) / (len(xs) - 1)
    xk = np.linspace(xs[0] - 0.5 * d, xs[-1] + 0.5 * d, N_EYES)

    uk = np.array([u(x) for x in xk])
    fv = np.array([u(x) for x in xs]) / (LAMBDA0_MM * 1e3)              # 1/um: the line each view is written on
    lam = np.arange(380.0, 781.0, 4.0)
    wy = lamp_spectrum(lamp_kind, lam) * cmf_xyz(lam)[:, 1] * 4.0 / (lam * 1e-3)
    lam_um = lam * 1e-3
    sig = PUPIL_FWHM_PER_UM / 2.3548
    K = np.zeros((N_EYES, len(xs)))
    for o in np.linspace(-LAMP_HALF_U, LAMP_HALF_U, 5):
        f = (uk[:, None] + o) / lam_um[None, :]                           # (97, n_lambda)
        g = np.exp(-0.5 * ((f[:, :, None] - fv[None, None, :]) / sig) ** 2)
        K += (wy[None, :, None] * g).sum(axis=1) / 5.0
    K /= K.max()
    near = np.argmin(np.abs(xk[:, None] - xs[None, :]), axis=1)
    return K, near


def compensate(amp, gains, eyes_x, eye_z, lamp, centre):
    """amp (n, nv) = sqrt(brightness x gain) per point and view -> the compensated amplitudes (same shape, float32)."""
    from .. import gpu
    cp = gpu.card()
    from scipy.optimize import nnls
    gains = np.asarray(gains, dtype=np.float64)
    K, near = mixing(eyes_x, eye_z, lamp, centre)
    p_white = nnls(K, np.ones(K.shape[0]), maxiter=10000)[0]
    kappa = float(gains.sum() / max(p_white.sum(), 1e-12))
    L = float(np.linalg.eigvalsh(K.T @ K).max())
    Kc = cp.asarray(K.astype(np.float32))
    G = Kc.T @ Kc
    g = cp.asarray(gains.astype(np.float32))
    nr = cp.asarray(near)
    out = np.empty(amp.shape, dtype=np.float32)
    for a in range(0, amp.shape[0], CHUNK):
        A = cp.asarray(amp[a:a + CHUNK], dtype=cp.float32)
        b = A * A / g[None, :]                                             # brightness of each view
        h = b[:, nr] @ Kc                                                  # (m, nv) = T K
        p = cp.zeros_like(h)
        y, t = p.copy(), 1.0
        for _ in range(ITERS):
            p_new = cp.maximum(y - (y @ G - h) / L, 0)
            t_new = 0.5 * (1 + math.sqrt(1 + 4 * t * t))
            y = p_new + ((t - 1) / t_new) * (p_new - p)
            p, t = p_new, t_new
        out[a:a + CHUNK] = cp.asnumpy(cp.sqrt(cp.maximum(p * kappa, 0)))
        del A, b, h, p, y, p_new
    cp.get_default_memory_pool().free_all_blocks()
    return out


SMOOTH = 0.03                     # default smoothness weight of compensate_views


def compensate_views(amp, gains, eyes_x, eye_z, lamp, centre, smooth=SMOOTH, eyes3=None):
    """The same compensation for whole pictures: amp (nv, H, W) = sqrt(brightness x gain) of each view's picture ->
    the compensated amplitudes (same shape, float32). `smooth` x |difference between neighbouring views' powers|^2
    (in units of the mixing's largest eigenvalue) keeps the light spread over the views instead of piled on a few.
    eyes3: the views' eye points along any line (mixing), instead of eyes_x / eye_z."""
    from .. import gpu
    cp = gpu.card()
    from scipy.optimize import nnls
    amp = np.asarray(amp, dtype=np.float32)
    nv = amp.shape[0]
    gains = np.asarray(gains, dtype=np.float64)
    K, near = mixing(eyes_x, eye_z, lamp, centre, eyes3=eyes3)
    L0 = float(np.linalg.eigvalsh(K.T @ K).max())
    D = np.diff(np.eye(nv), axis=0)
    Gn = K.T @ K + float(smooth) * L0 * (D.T @ D)
    L = float(np.linalg.eigvalsh(Gn).max())
    p_white = nnls(K, np.ones(K.shape[0]), maxiter=10000)[0]
    kappa = float(gains.sum() / max(p_white.sum(), 1e-12))
    G = cp.asarray(Gn.astype(np.float32))
    Kt = cp.asarray(np.ascontiguousarray(K.T).astype(np.float32))
    g = cp.asarray(gains.astype(np.float32))
    nr = cp.asarray(near)
    flat = amp.reshape(nv, -1)
    out = np.zeros_like(flat)
    lit = np.flatnonzero(flat.max(axis=0) > 0)             # a cell dark in every view stays dark
    for a in range(0, lit.size, CHUNK):
        sel = lit[a:a + CHUNK]
        A = cp.asarray(flat[:, sel])
        b = A * A / g[:, None]                             # brightness of each view
        h = Kt @ b[nr]
        p = cp.zeros_like(h)
        y, t = p.copy(), 1.0
        for _ in range(ITERS):
            p_new = cp.maximum(y - (G @ y - h) / L, 0)
            t_new = 0.5 * (1 + math.sqrt(1 + 4 * t * t))
            y = p_new + ((t - 1) / t_new) * (p_new - p)
            p, t = p_new, t_new
        out[:, sel] = cp.asnumpy(cp.sqrt(cp.maximum(p * kappa, 0)))
        del A, b, h, p, y, p_new
    cp.get_default_memory_pool().free_all_blocks()
    return out.reshape(amp.shape)
