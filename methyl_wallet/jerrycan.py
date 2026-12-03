"""3D jerrycan for the gas-tank screen, drawn like the capsule: a shaded point cloud rotated,
projected onto the character grid and lit (ASCII ramp + colour).

Shape (after a classic steel jerrycan): flat rounded body, the embossed X on both big faces,
a three-post handle on top and a spout on one corner. The fuel level is shown on the can
itself: everything below the level glows in the coin's colour, the rest stays dark metal.
"""
import math

import numpy as np

RAMP = ".,-~:;=!*#$@"
LIGHT = np.array([-0.78, 0.52, -0.34]) / np.linalg.norm([-0.78, 0.52, -0.34])   # from the side: the X shows
A, B, C = 0.62, 0.84, 0.27          # body half extents: width (x), height (y), thickness (z)
N_EXP = 7.0                         # superellipsoid exponent: flat faces, rounded edges
METAL = np.array([92, 88, 98])


def _unit(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def _fib(n):
    i = np.arange(n) + 0.5
    phi = np.arccos(1 - 2 * i / n)
    th = math.pi * (1 + 5 ** 0.5) * i
    return np.stack([np.cos(th) * np.sin(phi), np.cos(phi), np.sin(th) * np.sin(phi)], axis=1)


def _cylinder(p0, p1, r, n_around=14, n_along=10):
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    w = _unit(p1 - p0)
    u = _unit(np.cross(w, [0.31, 0.71, 0.63]))
    v = np.cross(w, u)
    th = np.linspace(0, 2 * math.pi, n_around, endpoint=False)
    t = np.linspace(0, 1, n_along)
    T, TH = np.meshgrid(t, th)
    nn = np.cos(TH)[..., None] * u + np.sin(TH)[..., None] * v
    P = p0 + T[..., None] * (p1 - p0) + nn * r
    return P.reshape(-1, 3), nn.reshape(-1, 3)


def build(n=9000):
    """-> (points, normals, kind) where kind 0 = body, 1 = metal fittings."""
    d = _fib(n)
    s = (np.abs(d[:, 0] / A) ** N_EXP + np.abs(d[:, 1] / B) ** N_EXP + np.abs(d[:, 2] / C) ** N_EXP) ** (-1 / N_EXP)
    P = d * s[:, None]
    Nm = np.sign(P) * np.abs(P / np.array([A, B, C])) ** (N_EXP - 1) / np.array([A, B, C])
    Nm = _unit(Nm)
    # embossed X on both big faces: tilt the normal across each diagonal ridge
    face = np.abs(Nm[:, 2]) > 0.92
    fx, fy = P[:, 0] / A, P[:, 1] / B
    inside = face & (np.abs(fx) < 0.78) & (np.abs(fy) < 0.78)
    for sgn in (1, -1):
        dist = (fy - sgn * fx) / math.sqrt(2)                  # signed distance to the diagonal
        ridge = inside & (np.abs(dist) < 0.11)
        perp = _unit(np.array([-sgn, 1.0, 0.0]))
        tilt = (dist[ridge] / 0.11)[:, None] * 1.3
        Nm[ridge] = _unit(Nm[ridge] + tilt * perp)
    parts_p, parts_n, kinds = [P], [Nm], [np.zeros(len(P), int)]
    top = B * 0.98
    for x in (-0.34, 0.0, 0.34):                               # handle posts
        p, nn = _cylinder((x, top - 0.02, 0), (x, top + 0.17, 0), 0.045, 10, 6)
        parts_p.append(p); parts_n.append(nn); kinds.append(np.ones(len(p), int))
    p, nn = _cylinder((-0.40, top + 0.17, 0), (0.40, top + 0.17, 0), 0.055, 14, 26)   # handle bar
    parts_p.append(p); parts_n.append(nn); kinds.append(np.ones(len(p), int))
    base = np.array([0.50, top - 0.06, 0.0])                   # spout on the corner, tilted outwards
    tip = base + np.array([0.20, 0.30, 0.0])
    p, nn = _cylinder(base, tip, 0.085, 16, 10)
    parts_p.append(p); parts_n.append(nn); kinds.append(np.ones(len(p), int))
    p, nn = _cylinder(tip, tip + np.array([0.05, 0.075, 0.0]), 0.105, 16, 4)   # cap
    parts_p.append(p); parts_n.append(nn); kinds.append(np.ones(len(p), int))
    return np.vstack(parts_p), np.vstack(parts_n), np.concatenate(kinds)


def _ry(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def _rx(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


class JerryCan:
    def __init__(self):
        self.P, self.N, self.kind = build()
        self.radius_xz = float(np.max(np.linalg.norm(self.P[:, [0, 2]], axis=1)))
        self.ymin, self.ymax = float(self.P[:, 1].min()), float(self.P[:, 1].max())

    def render(self, w, h, angle, fill, color, aspect=2.0, tilt=0.32):
        """Rows of (char, rgb) or None. fill 0..1 = fuel level, color = the coin's colour."""
        R = _rx(tilt) @ _ry(angle)
        P = self.P @ R.T
        Nn = self.N @ R.T
        cy = (self.ymin + self.ymax) / 2
        span_y = (self.ymax - self.ymin) / 2 + 0.05
        s = min(h * 0.94 / (2 * span_y), w * 0.94 / (2 * self.radius_xz * aspect))
        col = np.rint(w / 2 + P[:, 0] * s * aspect).astype(int)
        row = np.rint(h / 2 - (P[:, 1] - cy) * s).astype(int)
        ok = (col >= 0) & (col < w) & (row >= 0) & (row < h) & (Nn[:, 2] < 0.08)
        diff = np.clip(Nn @ LIGHT, 0, 1)
        spec = np.clip(Nn @ _unit(LIGHT + np.array([0, 0, -1.0])), 0, 1) ** 24
        lum = np.clip(0.16 + 0.70 * diff + 0.45 * spec, 0, 1)
        cell = (row * w + col)[ok]
        order = np.lexsort((P[ok, 2], cell))
        cs = cell[order]
        first = np.ones(len(cs), bool)
        first[1:] = cs[1:] != cs[:-1]
        sel = np.nonzero(ok)[0][order[first]]
        level = -B + 2 * B * max(0.0, min(1.0, fill))           # fuel level in body coordinates
        fuel = np.array(color, float)
        empty = fuel * 0.18 + METAL * 0.95               # empty part: plain metal, clearly visible
        grid = [[None] * w for _ in range(h)]
        for k in sel:
            lv = lum[k]
            if self.kind[k] == 1:
                base = METAL * 1.25
            elif self.P[k, 1] <= level:
                base = fuel
            else:
                base = empty
            c = base * (0.30 + 0.85 * lv) + 255 * max(0.0, lv - 0.86) * 1.6
            grid[row[k]][col[k]] = (RAMP[min(len(RAMP) - 1, int(lv * len(RAMP)))],
                                    tuple(int(min(255, x)) for x in c))
        return grid
