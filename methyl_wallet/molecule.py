"""3D methylphenidate (C14H19NO2) for the dashboard side panel.

The geometry is relaxed at start-up from real bond lengths and angles
(position-based dynamics), so piperidine forms a chair and benzene is flat.
render() draws a shaded ball-and-stick model into a (chars, colours) panel.
"""
import itertools
import math

import numpy as np

ELEM_RGB = {"C": (150, 154, 168), "H": (236, 236, 244), "N": (60, 110, 255), "O": (245, 50, 50)}
RADIUS = {"C": 0.42, "N": 0.42, "O": 0.40, "H": 0.25}
RAMP = ".,-~:;=!*#$@"
LIGHT = np.array([-0.5, 0.6, -0.62]) / np.linalg.norm([-0.5, 0.6, -0.62])


def _unit(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def build_molecule(seed=11):
    elem = ["C"] * 6 + ["C", "C", "O", "O", "C", "N", "C", "C", "C", "C", "C"]
    bonds = [(0, 1, 2), (1, 2, 1), (2, 3, 2), (3, 4, 1), (4, 5, 2), (5, 0, 1),
             (0, 6, 1), (6, 12, 1), (6, 7, 1), (7, 8, 2), (7, 9, 1), (9, 10, 1),
             (11, 12, 1), (12, 13, 1), (13, 14, 1), (14, 15, 1), (15, 16, 1), (16, 11, 1)]
    for a, k in {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1, 10: 3, 11: 1, 12: 1,
                 13: 2, 14: 2, 15: 2, 16: 2}.items():
        for _ in range(k):
            elem.append("H")
            bonds.append((a, len(elem) - 1, 1))
    n = len(elem)
    nbr = [[] for _ in range(n)]
    for i, j, _ in bonds:
        nbr[i].append(j)
        nbr[j].append(i)
    ring = set(range(6))

    def blen(i, j, o):
        s = {elem[i], elem[j]}
        if "H" in s:
            return 1.01 if "N" in s else 1.09
        if i in ring and j in ring:
            return 1.39
        if o == 2:
            return 1.21
        if s == {"C", "O"}:
            return 1.34 if 7 in (i, j) else 1.44
        if s == {"C", "N"}:
            return 1.47
        return 1.52

    angle = {i: 120.0 for i in (0, 1, 2, 3, 4, 5, 7)}
    angle[9] = 117.0
    L, cons = {}, []
    for i, j, o in bonds:
        d = blen(i, j, o)
        L[(i, j)] = L[(j, i)] = d
        cons.append((i, j, d))
    for c in range(n):
        th = math.radians(angle.get(c, 109.5))
        for a, b in itertools.combinations(nbr[c], 2):
            la, lb = L[(c, a)], L[(c, b)]
            cons.append((a, b, math.sqrt(la * la + lb * lb - 2 * la * lb * math.cos(th))))
    for a in range(3):
        cons.append((a, a + 3, 2.78))
    near = {(min(i, j), max(i, j)) for i, j, _ in cons}
    rep = [(i, j, 2.25 if any(e == "H" for e in (elem[i], elem[j])) else 2.9)
           for i, j in itertools.combinations(range(n), 2) if (i, j) not in near]

    rng = np.random.default_rng(seed)
    X = np.zeros((n, 3))
    seen, queue = {0}, [0]
    while queue:
        a = queue.pop(0)
        for b in nbr[a]:
            if b not in seen:
                seen.add(b)
                X[b] = X[a] + _unit(rng.normal(size=3)) * L[(a, b)]
                queue.append(b)
    CI, CJ, CD = (np.array(v) for v in zip(*cons))
    RI, RJ, RD = (np.array(v) for v in zip(*rep))
    flat = list(range(6)) + [k for a in range(6) for k in nbr[a] if k >= 6]
    iters = 2000
    for it in range(iters):
        delta = np.zeros_like(X)
        v = X[CJ] - X[CI]
        dist = np.linalg.norm(v, axis=1) + 1e-9
        corr = ((dist - CD) / dist * 0.5)[:, None] * v
        np.add.at(delta, CI, corr)
        np.add.at(delta, CJ, -corr)
        v = X[RJ] - X[RI]
        dist = np.linalg.norm(v, axis=1) + 1e-9
        corr = ((dist - RD) / dist * 0.25 * (dist < RD))[:, None] * v
        np.add.at(delta, RI, corr)
        np.add.at(delta, RJ, -corr)
        X += delta * 0.3
        c = X[flat].mean(0)
        nrm = np.linalg.svd(X[flat] - c)[2][2]
        X[flat] -= np.outer((X[flat] - c) @ nrm, nrm) * 0.5
        if it < iters // 2:
            X += rng.normal(size=X.shape) * 0.03 * (1 - it / (iters / 2))
    return X - X.mean(0), elem, bonds


def _fib(n):
    i = np.arange(n) + 0.5
    phi = np.arccos(1 - 2 * i / n)
    th = np.pi * (1 + 5 ** 0.5) * i
    return np.stack([np.cos(th) * np.sin(phi), np.cos(phi), np.sin(th) * np.sin(phi)], -1)


class MoleculeModel:
    def __init__(self):
        self.X, self.elem, self.bonds = build_molecule()
        self.radius = float(np.linalg.norm(self.X, axis=1).max()) + 0.5
        sph = _fib(260)
        P, N, C = [], [], []
        for i, e in enumerate(self.elem):
            P.append(self.X[i] + sph * RADIUS[e]); N.append(sph)
            C.append(np.tile(ELEM_RGB[e], (len(sph), 1)))
        for i, j, o in self.bonds:
            a, b = self.X[i], self.X[j]
            w = _unit(b - a)
            u = _unit(np.cross(w, [0.3, 0.7, 0.2]))
            v = np.cross(w, u)
            th = np.linspace(0, 2 * np.pi, 10, endpoint=False)
            t = np.linspace(0, 1, 14)
            T, TH = np.meshgrid(t, th)
            nn = np.cos(TH)[..., None] * u + np.sin(TH)[..., None] * v
            r = 0.1 if o == 1 else 0.15
            P.append((a + T[..., None] * (b - a) + nn * r).reshape(-1, 3))
            N.append(nn.reshape(-1, 3))
            # half bond coloured like each atom
            col = np.where(T[..., None] < 0.5, ELEM_RGB[self.elem[i]], ELEM_RGB[self.elem[j]])
            C.append(col.reshape(-1, 3) * 0.85)
        self.P = np.vstack(P)
        self.N = np.vstack(N)
        self.C = np.vstack(C)

    def render(self, w, h, angle):
        """Return list of rows, each a list of (char, (r,g,b)) or None."""
        R = (_rx(0.35 * math.sin(angle * 0.37)) @ _ry(angle) @ _rz(0.25 * math.sin(angle * 0.23)))
        P = self.P @ R.T
        N = self.N @ R.T
        s = min(h * 0.95, w / 2 * 0.95) / (2 * self.radius)
        col = np.rint(w / 2 + P[:, 0] * s * 2).astype(int)
        row = np.rint(h / 2 - P[:, 1] * s).astype(int)
        face = N[:, 2] < 0.05
        ok = (col >= 0) & (col < w) & (row >= 0) & (row < h) & face
        diff = np.clip(N @ LIGHT, 0, 1)
        spec = np.clip(N @ _unit(LIGHT + np.array([0, 0, -1.0])), 0, 1) ** 30
        lum = np.clip(0.1 + 0.7 * diff + 0.5 * spec, 0, 1)
        cell = (row * w + col)[ok]
        order = np.lexsort((P[ok, 2], cell))
        cs = cell[order]
        first = np.ones(len(cs), bool)
        first[1:] = cs[1:] != cs[:-1]
        sel = np.nonzero(ok)[0][order[first]]
        grid = [[None] * w for _ in range(h)]
        for k in sel:
            lv = lum[k]
            c = self.C[k] * (0.25 + 0.75 * lv) + 255 * max(0, lv - 0.85) * 2
            grid[row[k]][col[k]] = (RAMP[min(len(RAMP) - 1, int(lv * len(RAMP)))],
                                    tuple(int(min(255, x)) for x in c))
        return grid


def _rx(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def _ry(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def _rz(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
