"""Bounded deterministic peak fitting for XPS and Raman spectra."""

import math
import copy

import numpy as np
from scipy.integrate import trapezoid
from scipy.optimize import least_squares


ENGINE_VERSION = "1.0.0"
_PARAMS = ("center", "fwhm", "height", "eta")


def _param(component, key, default, bounds):
    value = component.get(key, default)
    if not isinstance(value, dict):
        value = {"value": value}
    number = float(value.get("value", default))
    limits = value.get("bounds", bounds)
    if (not isinstance(limits, (list, tuple)) or len(limits) != 2 or
            not all(math.isfinite(float(v)) for v in limits)):
        raise ValueError("%s bounds 必须是有限的 [lo, hi]" % key)
    lo, hi = map(float, limits)
    if lo > hi or number < lo or number > hi:
        raise ValueError("%s 初值必须在有效 bounds 内" % key)
    if key == "fwhm" and lo <= 0:
        raise ValueError("fwhm 下界必须大于 0")
    if key == "height" and lo < 0:
        raise ValueError("height 下界不能小于 0")
    if key == "eta" and (lo < 0 or hi > 1):
        raise ValueError("eta bounds 必须位于 [0, 1]")
    return {"value": number, "bounds": (lo, hi), "fixed": value.get("fixed") is True}


def _profile(shape, dx, fwhm, eta=0.5):
    g = np.exp(-4.0 * math.log(2.0) * (dx / fwhm) ** 2)
    l = 1.0 / (1.0 + 4.0 * (dx / fwhm) ** 2)
    if shape == "gaussian":
        return g
    if shape == "lorentzian":
        return l
    if shape in ("pseudo_voigt", "split_pseudo_voigt"):
        return (1.0 - eta) * g + eta * l
    raise ValueError("不支持的峰形: %s" % shape)


def _area_factor(component, values):
    shape = component["shape"]
    width = values["fwhm"]
    eta = values["eta"]
    if shape == "gaussian":
        return width * math.sqrt(math.pi) / (2.0 * math.sqrt(math.log(2.0)))
    if shape == "lorentzian":
        return math.pi * width / 2.0
    if shape == "pseudo_voigt":
        return ((1.0 - eta) * width * math.sqrt(math.pi) /
                (2.0 * math.sqrt(math.log(2.0))) + eta * math.pi * width / 2.0)
    grid = np.linspace(-max(width * 40, 200), max(width * 40, 200), 20001)
    low = values.get("fwhm_low", width)
    high = values.get("fwhm_high", width)
    widths = np.where(grid < 0, low, high)
    g = np.exp(-4 * math.log(2) * (grid / widths) ** 2)
    l = 1 / (1 + 4 * (grid / widths) ** 2)
    return float(trapezoid((1 - eta) * g + eta * l, grid))


def _curve(component, values, x):
    if component["shape"] != "split_pseudo_voigt":
        return values["height"] * _profile(
            component["shape"], x - values["center"], values["fwhm"], values["eta"])
    dx = x - values["center"]
    widths = np.where(dx < 0, values.get("fwhm_low", values["fwhm"]),
                      values.get("fwhm_high", values["fwhm"]))
    g = np.exp(-4 * math.log(2) * (dx / widths) ** 2)
    l = 1 / (1 + 4 * (dx / widths) ** 2)
    return values["height"] * ((1 - values["eta"]) * g + values["eta"] * l)


def shirley_background(x, y, endpoint_points=5, tolerance=1e-6, max_iterations=50):
    """Iterate the Shirley integral on ascending x; endpoint means define the anchors."""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if x.ndim != 1 or y.ndim != 1 or len(x) != len(y) or len(x) < 2:
        raise ValueError("Shirley 背景需要等长的一维 x/y 数据")
    if not np.isfinite(x).all() or not np.isfinite(y).all() or np.any(np.diff(x) <= 0):
        raise ValueError("Shirley x 必须严格递增且数据有限")
    n = max(1, min(int(endpoint_points), len(y) // 2))
    y_lo, y_hi = float(np.mean(y[:n])), float(np.mean(y[-n:]))
    baseline = np.linspace(y_lo, y_hi, len(y))
    tol = float(tolerance) * max(float(np.max(np.abs(y))), 1.0)
    for iteration in range(1, int(max_iterations) + 1):
        residual = y - baseline
        cumulative = np.concatenate(([0.0], np.cumsum(
            (residual[:-1] + residual[1:]) * np.diff(x) * 0.5)))
        total = float(cumulative[-1])
        if abs(total) <= np.finfo(float).eps * max(1.0, float(np.sum(np.abs(residual)))):
            updated = np.linspace(y_lo, y_hi, len(y))
        else:
            updated = y_lo + (y_hi - y_lo) * cumulative / total
        change = float(np.max(np.abs(updated - baseline)))
        baseline = updated
        if change < tol:
            return baseline, iteration, True
    return baseline, int(max_iterations), False


def _background(x, y, spec):
    cfg = spec.get("background", "shirley")
    if isinstance(cfg, dict):
        kind = cfg.get("type", "shirley")
        endpoints = cfg.get("endpoint_points", 5)
    else:
        kind, endpoints = cfg, spec.get("endpoint_points", 5)
    if kind == "none":
        return np.zeros_like(y), {"type": kind, "iterations": 0, "converged": True}
    if kind == "linear":
        n = max(1, min(int(endpoints), len(y) // 2))
        return np.linspace(float(np.mean(y[:n])), float(np.mean(y[-n:])), len(y)), {
            "type": kind, "iterations": 0, "converged": True
        }
    if kind == "shirley":
        result, iterations, converged = shirley_background(x, y, endpoints)
        return result, {"type": kind, "iterations": iterations, "converged": converged}
    raise ValueError("background 必须是 shirley/linear/none")


def _prepare_components(spec, window, height_limit):
    raw = spec.get("components")
    if not isinstance(raw, list) or not raw or len(raw) > 12:
        raise ValueError("components 必须包含 1–12 个峰")
    components, keys = [], {}
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError("每个 component 必须是对象")
        key = str(item.get("id") or "peak-%d" % (index + 1))
        if key in keys:
            raise ValueError("component id 重复: %s" % key)
        shape = item.get("shape", "pseudo_voigt")
        if shape not in ("gaussian", "lorentzian", "pseudo_voigt", "split_pseudo_voigt"):
            raise ValueError("不支持的峰形: %s" % shape)
        center = _param(item, "center", sum(window) / 2, window)
        fwhm = _param(item, "fwhm", max((window[1] - window[0]) / 20, 0.1),
                      (max((window[1] - window[0]) / 100, 0.01), window[1] - window[0]))
        height = _param(item, "height", max(height_limit / len(raw), 1e-9),
                        (0.0, max(height_limit * 2.0, 1e-6)))
        eta = _param(item, "eta", 0.5, (0.0, 1.0))
        params = {"center": center, "fwhm": fwhm, "height": height, "eta": eta}
        if shape == "split_pseudo_voigt":
            for side in ("low", "high"):
                params["fwhm_" + side] = _param(
                    item, "fwhm_" + side, fwhm["value"], fwhm["bounds"])
        components.append({"id": key, "label": str(item.get("label") or key),
                           "shape": shape, "params": params})
        keys[key] = index
    return components, keys


def fit_peaks(x, y, spec):
    """Fit components by bounded least-squares and return curves/statistics."""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if x.ndim != 1 or y.ndim != 1 or len(x) != len(y) or len(x) < 5:
        raise ValueError("x/y 必须是至少 5 点的等长一维数组")
    if not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError("x/y 必须为有限数值")
    if not isinstance(spec, dict):
        raise ValueError("spec 必须是对象")
    window = spec.get("window", [float(np.min(x)), float(np.max(x))])
    if (not isinstance(window, (list, tuple)) or len(window) != 2 or
            not all(math.isfinite(float(v)) for v in window)):
        raise ValueError("window 必须是有限的 [x_min, x_max]")
    lo, hi = map(float, window)
    if lo >= hi:
        raise ValueError("window x_min 必须小于 x_max")
    shift = 0.0
    charge = spec.get("charge_correction")
    spec = copy.deepcopy(spec)
    if charge:
        if not isinstance(charge, dict) or not math.isfinite(float(charge.get("target_eV", float("nan")))):
            raise ValueError("charge_correction 需要 component_id 和有限 target_eV")
        ref = next((item for item in spec.get("components", [])
                    if item.get("id") == charge.get("component_id")), None)
        if ref is None:
            raise ValueError("charge_correction component_id 不存在")
        center = ref.get("center")
        if isinstance(center, dict):
            center = center.get("value")
        shift = float(charge["target_eV"]) - float(center)
        x = x + shift
        lo += shift
        hi += shift
        for component in spec.get("components", []):
            center = component.get("center")
            if isinstance(center, dict):
                center["value"] = float(center.get("value")) + shift
                if center.get("bounds"):
                    center["bounds"] = [float(v) + shift for v in center["bounds"]]
            elif center is not None:
                component["center"] = float(center) + shift
    mask = (x >= lo) & (x <= hi)
    order = np.argsort(x[mask], kind="mergesort")
    xs, ys = x[mask][order], y[mask][order]
    if len(xs) < 5 or np.any(np.diff(xs) <= 0):
        raise ValueError("window 内需至少 5 个不同的 x 点")
    background, bg_info = _background(xs, ys, spec)
    window = (lo, hi)
    height_limit = max(float(np.max(ys - background)), 1e-9)
    components, by_id = _prepare_components(spec, window, height_limit)
    constraints = spec.get("constraints") or []
    if not isinstance(constraints, list):
        raise ValueError("constraints 必须是数组")

    deps, delta_rules, area_rules = {}, [], []
    for rule in constraints:
        if not isinstance(rule, dict):
            raise ValueError("constraint 必须是对象")
        kind = rule.get("type")
        if kind == "tie":
            dep = (rule.get("component"), rule.get("parameter"))
            ref = (rule.get("reference"), rule.get("parameter"))
            if dep[0] not in by_id or ref[0] not in by_id or dep[1] not in _PARAMS:
                raise ValueError("tie 指向无效的 component/parameter")
            deps[dep] = (ref, float(rule.get("ratio", 1.0)))
        elif kind in ("doublet", "center_offset"):
            first = rule.get("reference") or (rule.get("components") or [None])[0]
            second = rule.get("component") or ((rule.get("components") or [None, None])[1])
            if first not in by_id or second not in by_id:
                raise ValueError("中心约束指向无效 component")
            if kind == "doublet":
                delta = float(rule.get("splitting_eV"))
                tol = float(rule.get("tolerance_eV", 0))
                if tol < 0:
                    raise ValueError("doublet tolerance_eV 不能小于 0")
                delta_rules.append((first, second, delta, tol))
                ratio = float(rule.get("area_ratio", 1.0))
                if ratio <= 0:
                    raise ValueError("doublet area_ratio 必须大于 0")
                area_rules.append((first, second, ratio))
                if rule.get("shared_fwhm", True):
                    deps[(second, "fwhm")] = ((first, "fwhm"), 1.0)
                    deps[(second, "eta")] = ((first, "eta"), 1.0)
            else:
                delta_rules.append((first, second, float(rule.get("offset_eV")), 0.0))
        else:
            raise ValueError("不支持的 constraint type: %s" % kind)

    free, indices = [], {}
    def add_free(key, param, value, bounds):
        indices[(key, param)] = len(free)
        free.append((key, param, value, bounds))
    for component in components:
        key = component["id"]
        for param, cfg in component["params"].items():
            if component["shape"] == "split_pseudo_voigt" and param == "fwhm":
                continue
            if (key, param) in deps:
                continue
            if cfg["fixed"]:
                continue
            add_free(key, param, cfg["value"], cfg["bounds"])
    delta_indices = []
    for first, second, delta, tol in delta_rules:
        if tol:
            delta_indices.append(len(free))
            free.append(("__delta_%d" % len(delta_indices), "center", delta,
                         (delta - tol, delta + tol)))
        else:
            delta_indices.append(None)
    initial = np.array([item[2] for item in free], dtype=float)
    lower = np.array([item[3][0] for item in free], dtype=float)
    upper = np.array([item[3][1] for item in free], dtype=float)
    if np.any(lower >= upper):
        raise ValueError("自由参数 bounds 必须有正宽度")

    def expand(q):
        values = {}
        for component in components:
            key = component["id"]
            values[key] = {}
            for param, cfg in component["params"].items():
                index = indices.get((key, param))
                values[key][param] = float(q[index]) if index is not None else cfg["value"]
            if component["shape"] == "split_pseudo_voigt":
                values[key]["fwhm"] = (
                    values[key]["fwhm_low"] + values[key]["fwhm_high"]) / 2
        for _ in range(len(deps) + 1):
            changed = False
            for dep, (ref, ratio) in deps.items():
                value = values[ref[0]][ref[1]] * ratio
                if values[dep[0]][dep[1]] != value:
                    values[dep[0]][dep[1]] = value
                    changed = True
            if not changed:
                break
        for rule_index, (first, second, delta, _) in enumerate(delta_rules):
            idx = delta_indices[rule_index]
            values[second]["center"] = values[first]["center"] + (q[idx] if idx is not None else delta)
        for first, second, ratio in area_rules:
            factor_a = _area_factor(next(c for c in components if c["id"] == first), values[first])
            factor_b = _area_factor(next(c for c in components if c["id"] == second), values[second])
            values[second]["height"] = values[first]["height"] * ratio * factor_a / factor_b
        return values

    def curves(q):
        params = expand(q)
        return [ _curve(c, params[c["id"]], xs) for c in components ]

    def residual(q):
        return background + np.sum(curves(q), axis=0) - ys

    if len(free):
        fit = least_squares(residual, initial, bounds=(lower, upper), method="trf")
        q = fit.x
        jac = fit.jac
        iterations = int(fit.nfev)
        success, message = bool(fit.success), str(fit.message)
    else:
        q = initial
        jac = np.empty((len(xs), 0))
        iterations, success, message = 0, True, "所有参数固定"
    params, component_curves = expand(q), curves(q)
    envelope = background + np.sum(component_curves, axis=0)
    residuals = ys - envelope
    ss_res = float(np.sum(residuals ** 2))
    ss_tot = float(np.sum((ys - np.mean(ys)) ** 2))
    r_squared = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    dof = max(1, len(ys) - len(q))
    reduced_chi2 = ss_res / dof
    covariance = None
    if len(q) and jac.size:
        try:
            covariance = np.linalg.pinv(jac.T @ jac) * reduced_chi2
        except np.linalg.LinAlgError:
            covariance = None

    def errors_for(key):
        output = {}
        if covariance is None:
            return output
        base = params[key]
        for param in ("center", "fwhm", "height", "eta"):
            gradient = np.zeros(len(q))
            for i in range(len(q)):
                step = math.sqrt(np.finfo(float).eps) * max(1.0, abs(q[i]))
                q2 = q.copy()
                q2[i] += step
                gradient[i] = (expand(q2)[key][param] - base[param]) / step
            output[param] = float(math.sqrt(max(0.0, gradient @ covariance @ gradient)))
        return output

    results = []
    for index, component in enumerate(components):
        key = component["id"]
        p = params[key]
        area = p["height"] * _area_factor(component, p)
        cfgs = component["params"]
        bounds_hit = [name for name in ("center", "fwhm", "fwhm_low", "fwhm_high",
                                        "height", "eta")
                      if name in cfgs and (
                          abs(p[name] - cfgs[name]["bounds"][0]) <= 1e-7 or
                          abs(p[name] - cfgs[name]["bounds"][1]) <= 1e-7)]
        results.append({
            "id": key, "label": component["label"], "shape": component["shape"],
            "center": p["center"], "fwhm": p["fwhm"], "height": p["height"],
            "area": area, "area_percent": 0.0,
            "eta": p["eta"], "standard_errors": errors_for(key),
            "standard_error_note": "近似标准误", "bounds_hit": bounds_hit,
            "fwhm_low": p.get("fwhm_low"), "fwhm_high": p.get("fwhm_high"),
            "curve": component_curves[index].tolist()
        })
    total_area = sum(item["area"] for item in results)
    for item in results:
        item["area_percent"] = item["area"] / total_area * 100 if total_area else 0.0
    return {
        "schema": "peak-fit-result/1", "engine_version": ENGINE_VERSION,
        "x": xs.tolist(), "data": ys.tolist(), "background": background.tolist(),
        "components": results, "envelope": envelope.tolist(),
        "residual": residuals.tolist(), "r_squared": r_squared,
        "reduced_chi2": reduced_chi2, "iterations": iterations,
        "converged": success, "message": message, "background_info": bg_info,
        "charge_correction": {"shift": shift, "target_eV": charge.get("target_eV")}
        if charge else None
    }
