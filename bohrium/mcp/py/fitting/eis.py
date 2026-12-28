"""Equivalent-circuit impedance model and bounded least-squares fitting.

Circuit strings follow the impedance.py (ECSHackWeek, MIT) syntax:
series elements are joined by ``-`` and parallel groups are written
``p(a,b,...)``; groups may nest.  Element names carry an optional index
(``R0``, ``CPE1``, ``Wo2``).

Elements (omega = 2*pi*f, j = sqrt(-1)); formulas match impedance.py:

====== ============ =====================================================
name   parameters   impedance
====== ============ =====================================================
R      R            R
C      C            1 / (j omega C)
L      L            j omega L
CPE    Q, n         1 / (Q (j omega)^n)
W      sigma        sigma (1 - j) / sqrt(omega)  (semi-infinite Warburg)
Wo     R, tau       R coth(sqrt(j omega tau)) / sqrt(j omega tau)
                    (finite-space / open / reflective boundary)
Ws     R, tau       R tanh(sqrt(j omega tau)) / sqrt(j omega tau)
                    (finite-length / short / transmissive boundary)
====== ============ =====================================================

Parameter order is the order of appearance in the circuit string (the same
order impedance.py uses); names are ``R0`` for one-parameter elements and
``CPE1_Q``, ``CPE1_n``, ``Wo1_R``, ``Wo1_tau`` otherwise.

All results are plain Python types (JSON-serialisable) and deterministic.
"""

import math
import re

import numpy as np
from scipy.optimize import least_squares


ENGINE_VERSION = "1.0.0"

_ELEMENTS = {
    "R": ("R",),
    "C": ("C",),
    "L": ("L",),
    "CPE": ("Q", "n"),
    "W": ("sigma",),
    "Wo": ("R", "tau"),
    "Ws": ("R", "tau"),
}
_TOKEN = re.compile(r"\s*(?:(p\()|([(),\-])|(CPE|Wo|Ws|W|R|C|L)(\d*))")


def _tokenize(text):
    pos, tokens = 0, []
    text = str(text).strip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise ValueError("无法解析电路字符串，位置 %d: %r" % (pos, text[pos:pos + 10]))
        if m.group(1):
            tokens.append(("P", "p("))
        elif m.group(2):
            tokens.append((m.group(2), m.group(2)))
        else:
            # Reject e.g. 'Rx' or 'CPE1a' by requiring a delimiter next.
            nxt = text[m.end():m.end() + 1]
            if nxt and nxt not in "-,) ":
                raise ValueError("非法元件名: %r" % text[m.start():m.end() + 1].strip())
            tokens.append(("E", (m.group(3), m.group(4))))
        pos = m.end()
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return tokens


def parse_circuit(circuit):
    """Parse a circuit string.

    Returns ``{"tree": nested, "elements": [...], "param_names": [...]}``;
    ``tree`` is ``("series"|"parallel", [children])`` or ``("element", name)``.
    """
    tokens = _tokenize(circuit)
    if not tokens:
        raise ValueError("电路字符串为空")
    pos = [0]
    elements = []

    def peek():
        return tokens[pos[0]][0] if pos[0] < len(tokens) else None

    def term():
        kind = peek()
        if kind == "P":
            pos[0] += 1
            branches = [series()]
            while peek() == ",":
                pos[0] += 1
                branches.append(series())
            if peek() != ")":
                raise ValueError("p( ... ) 缺少右括号")
            pos[0] += 1
            if len(branches) < 2:
                raise ValueError("并联 p() 至少需要两个支路")
            return ("parallel", branches)
        if kind == "E":
            etype, index = tokens[pos[0]][1]
            pos[0] += 1
            name = etype + index
            if any(e["name"] == name for e in elements):
                raise ValueError("元件名重复: %s" % name)
            elements.append({"name": name, "type": etype})
            return ("element", name)
        raise ValueError("电路字符串语法错误（位置 %d）" % pos[0])

    def series():
        parts = [term()]
        while peek() == "-":
            pos[0] += 1
            parts.append(term())
        return parts[0] if len(parts) == 1 else ("series", parts)

    tree = series()
    if pos[0] != len(tokens):
        raise ValueError("电路字符串末尾有多余内容")
    names = []
    for e in elements:
        pn = _ELEMENTS[e["type"]]
        e["params"] = [e["name"]] if len(pn) == 1 else ["%s_%s" % (e["name"], p) for p in pn]
        names.extend(e["params"])
    return {"tree": tree, "elements": elements, "param_names": names}


def _tanh_stable(z):
    # z has Re > 0 here; avoid cosh/sinh overflow for large arguments.
    e = np.exp(-2.0 * z)
    return (1.0 - e) / (1.0 + e)


def element_impedance(etype, params, f):
    """Impedance of a single element type at frequencies ``f`` (Hz)."""
    f = np.asarray(f, dtype=float)
    w = 2.0 * np.pi * f
    p = [float(v) for v in params]
    if etype == "R":
        return np.full(w.shape, p[0], dtype=complex)
    if etype == "C":
        return 1.0 / (1j * w * p[0])
    if etype == "L":
        return 1j * w * p[0]
    if etype == "CPE":
        return 1.0 / (p[0] * (1j * w) ** p[1])
    if etype == "W":
        return p[0] * (1.0 - 1j) / np.sqrt(w)
    if etype in ("Wo", "Ws"):
        s = np.sqrt(1j * w * p[1])
        th = _tanh_stable(s)
        return p[0] / (th * s) if etype == "Wo" else p[0] * th / s
    raise ValueError("未知元件: %s" % etype)


def _params_vector(parsed, params):
    names = parsed["param_names"]
    if isinstance(params, dict):
        missing = [n for n in names if n not in params]
        if missing:
            raise ValueError("缺少参数: %s" % ", ".join(missing))
        vec = [params[n] for n in names]
    else:
        vec = list(params)
        if len(vec) != len(names):
            raise ValueError("参数个数 %d 与电路需要的 %d 个不符 (%s)" % (len(vec), len(names), ", ".join(names)))
    return np.asarray(vec, dtype=float)


def _evaluate(parsed, vec, f):
    values, i = {}, 0
    for e in parsed["elements"]:
        k = len(e["params"])
        values[e["name"]] = element_impedance(e["type"], vec[i:i + k], f)
        i += k

    def walk(node):
        kind, body = node
        if kind == "element":
            return values[body]
        if kind == "series":
            return sum(walk(c) for c in body)
        return 1.0 / sum(1.0 / walk(c) for c in body)

    with np.errstate(divide="ignore", invalid="ignore"):
        return np.asarray(walk(parsed["tree"]), dtype=complex) * np.ones(np.shape(f))


def impedance(circuit, params, f):
    """Complex impedance (numpy array) of ``circuit`` with ``params`` at ``f`` Hz."""
    parsed = parse_circuit(circuit)
    return _evaluate(parsed, _params_vector(parsed, params), np.asarray(f, dtype=float))


def _default_bounds(parsed):
    lo, hi = [], []
    for e in parsed["elements"]:
        for p in e["params"]:
            lo.append(0.0)
            hi.append(1.0 if p.endswith("_n") and e["type"] == "CPE" else np.inf)
    return np.array(lo), np.array(hi)


def _weights(Z, weighting):
    mod = np.abs(Z)
    if weighting == "unit":
        return np.ones_like(mod), np.ones_like(mod)
    if weighting == "modulus":
        m = np.where(mod > 0, mod, 1.0)
        return m, m
    if weighting == "proportional":
        floor = max(1e-12, 1e-6 * float(np.max(mod)))
        return np.maximum(np.abs(Z.real), floor), np.maximum(np.abs(Z.imag), floor)
    raise ValueError("weighting 必须是 modulus / unit / proportional")


def fit_circuit(f, Z, circuit, initial, bounds=None, weighting="modulus", max_nfev=None):
    """Fit ``circuit`` to complex data ``Z`` measured at ``f`` (Hz).

    ``Z`` uses the physical convention Z = Z' + jZ'' (capacitive Z'' < 0).
    ``initial`` is a list in parameter order or a dict keyed by parameter
    name; ``bounds`` is ``(lower, upper)`` (lists or dicts).  Default bounds
    are [0, inf) for all parameters and [0, 1] for CPE exponents.

    Residuals are stacked real/imag differences divided by the weights:
    modulus -> |Z|, unit -> 1, proportional -> |Z'| and |Z''| respectively.
    """
    parsed = parse_circuit(circuit)
    names = parsed["param_names"]
    f = np.asarray(f, dtype=float).ravel()
    Z = np.asarray(Z, dtype=complex).ravel()
    if f.shape != Z.shape or f.size == 0:
        raise ValueError("f 与 Z 长度必须一致且非空")
    if not (np.all(np.isfinite(f)) and np.all(np.isfinite(Z))) or np.any(f <= 0):
        raise ValueError("f 必须为正的有限数，Z 必须为有限数")
    x0 = _params_vector(parsed, initial)
    lo, hi = _default_bounds(parsed)
    if bounds is not None:
        lo = _params_vector(parsed, bounds[0])
        hi = _params_vector(parsed, bounds[1])
    if np.any(lo > hi) or np.any(x0 < lo) or np.any(x0 > hi):
        raise ValueError("初值必须位于 bounds 内")
    n_data = 2 * f.size
    if n_data <= len(names):
        raise ValueError("数据点不足以拟合 %d 个参数" % len(names))
    wr, wi = _weights(Z, weighting)

    def resid(x):
        zf = _evaluate(parsed, x, f)
        r = np.concatenate([(zf.real - Z.real) / wr, (zf.imag - Z.imag) / wi])
        return np.where(np.isfinite(r), r, 1e10)

    scale = np.where(x0 != 0, np.abs(x0), 1.0)
    res = least_squares(resid, x0, bounds=(lo, hi), x_scale=scale, method="trf",
                        xtol=1e-12, ftol=1e-12, gtol=1e-12,
                        max_nfev=max_nfev or 2000 * len(names))
    x = res.x
    zf = _evaluate(parsed, x, f)
    chi2 = float(np.sum(res.fun ** 2))
    dof = n_data - len(names)
    J = res.jac
    std = [None] * len(names)
    cov_ok = False
    try:
        u, s, vt = np.linalg.svd(J, full_matrices=False)
        tol = np.finfo(float).eps * max(J.shape) * (s[0] if s.size else 0.0)
        keep = s > tol
        if np.all(keep):
            cov = (vt.T / s ** 2) @ vt * (chi2 / dof)
            std = [float(math.sqrt(max(c, 0.0))) for c in np.diag(cov)]
            cov_ok = True
    except np.linalg.LinAlgError:
        pass
    active = [names[i] for i in range(len(names)) if res.active_mask[i] != 0]
    mod = np.where(np.abs(Z) > 0, np.abs(Z), 1.0)
    warnings = []
    if not res.success:
        warnings.append("优化未收敛: %s" % res.message)
    if active:
        warnings.append("参数停在边界: %s" % ", ".join(active))
    if not cov_ok:
        warnings.append("雅可比秩亏，未给出标准误")
    return {
        "engine": "eis", "engine_version": ENGINE_VERSION,
        "circuit": str(circuit), "weighting": weighting,
        "param_names": names,
        "params": {n: float(v) for n, v in zip(names, x)},
        "std_errors": {n: s for n, s in zip(names, std)},
        "chi2": chi2, "reduced_chi2": chi2 / dof, "dof": int(dof),
        "residuals": {
            "real_rel": [float(v) for v in (zf.real - Z.real) / mod],
            "imag_rel": [float(v) for v in (zf.imag - Z.imag) / mod],
        },
        "Z_fit": {"real": [float(v) for v in zf.real], "imag": [float(v) for v in zf.imag]},
        "convergence": {
            "success": bool(res.success), "status": int(res.status),
            "message": str(res.message), "nfev": int(res.nfev),
            "cost": float(res.cost), "optimality": float(res.optimality),
            "active_bounds": active,
        },
        "warnings": warnings,
    }
