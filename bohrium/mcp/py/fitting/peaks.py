"""Bounded deterministic peak fitting for XPS and Raman spectra."""

import math
import copy
import time

import numpy as np
from scipy.integrate import trapezoid
from scipy.fft import rfft, irfft, next_fast_len
from scipy.optimize import least_squares
from scipy.signal import fftconvolve


ENGINE_VERSION = "1.0.0"
MC_MAX_NFEV = 200  # Minimum work limit per resample; solver tolerances stay unchanged.
SERIES_BIC_DELTA = 10  # 经验默认值：每轮释放峰位需使联合 BIC 下降超过此值。
RELATION_CONFLICT_EV_ATOL = 1e-3
RELATION_CONFLICT_RTOL = 1e-6
_ENERGY_PARAMS = {"center", "fwhm", "gauss_fwhm", "fwhm_low", "fwhm_high"}
_PARAMS = ("center", "fwhm", "height", "eta", "alpha", "beta", "gauss_fwhm", "fwhm_low", "fwhm_high")
_LA_DEFAULTS = {"alpha": (1.0, (0.5, 3.0)), "beta": (1.0, (0.3, 3.0)),
                "gauss_fwhm": (0.5, (0.05, 3.0))}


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
    if key in _LA_DEFAULTS:
        limits = _LA_DEFAULTS[key][1]
        if lo < limits[0] or hi > limits[1]:
            raise ValueError("%s bounds 必须位于 %s" % (key, limits))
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


def _area_factor(component, values, x=None):
    shape = component["shape"]
    if shape == "la":
        grid = np.asarray(x if x is not None else component["_window_x"])
        unit = dict(values, height=1.0)
        return float(trapezoid(_curve(component, unit, grid), grid))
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


def _curve(component, values, x, *, kernel_fft_cache=None):
    if component["shape"] == "la":
        # Fixed uniform grid keeps finite differences smooth as widths change.
        step = min(0.01, (float(x[-1]) - float(x[0])) / 2048)
        grid_key = (float(x[0]), float(x[-1]), step)
        cache = component.get("_la_cache")
        if cache is None or cache["grid_key"] != grid_key:
            cache = component["_la_cache"] = {"grid_key": grid_key,
                "grid": np.arange(float(x[0]) - 15, float(x[-1]) + 15 + step, step),
                "kernel_x": np.arange(-int(15 / step), int(15 / step) + 1) * step}
        grid = cache["grid"]
        shape_key = tuple(values[k] for k in ("center", "fwhm", "alpha", "beta", "gauss_fwhm"))
        if cache.get("shape_key") != shape_key:
            profile_key = shape_key[:-1]
            if kernel_fft_cache is None or kernel_fft_cache.get("profile_key") != profile_key:
                dx = grid - values["center"]
                lorentz = 1 / (1 + 4 * (dx / values["fwhm"]) ** 2)
                profile = lorentz ** np.where(dx <= 0, values["alpha"], values["beta"])
                if kernel_fft_cache is not None:
                    size = next_fast_len(len(grid) + len(cache["kernel_x"]) - 1, real=True)
                    kernel_fft_cache["profile_fft"] = rfft(profile, size)
                    kernel_fft_cache["profile_key"] = profile_key
            if cache.get("kernel_width") != values["gauss_fwhm"]:
                kernel = np.exp(-4 * math.log(2) * (cache["kernel_x"] / values["gauss_fwhm"]) ** 2)
                cache["kernel"] = kernel / kernel.sum()
                cache["kernel_width"] = values["gauss_fwhm"]
            if kernel_fft_cache is None:
                broadened = fftconvolve(profile, cache["kernel"], mode="same")
            else:
                # MC perturbations of center/width/tails share the Gaussian kernel transform.
                size = next_fast_len(len(grid) + len(cache["kernel"]) - 1, real=True)
                width = values["gauss_fwhm"]
                if width not in kernel_fft_cache:
                    kernel_fft_cache[width] = rfft(cache["kernel"], size)
                # Adjacent Gaussian-width perturbations have the same unbroadened LA profile.
                full = irfft(kernel_fft_cache["profile_fft"] * kernel_fft_cache[width], size)
                start = (len(cache["kernel"]) - 1) // 2
                broadened = full[start:start + len(grid)]
            cache["profile"] = broadened / broadened.max()
            cache["shape_key"] = shape_key
        return values["height"] * np.interp(x, grid, cache["profile"])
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
        if shape not in ("gaussian", "lorentzian", "pseudo_voigt", "split_pseudo_voigt", "la"):
            raise ValueError("不支持的峰形: %s" % shape)
        center = _param(item, "center", sum(window) / 2, window)
        fwhm = _param(item, "fwhm", max((window[1] - window[0]) / 20, 0.1),
                      (max((window[1] - window[0]) / 100, 0.01), window[1] - window[0]))
        height = _param(item, "height", max(height_limit / len(raw), 1e-9),
                        (0.0, max(height_limit * 2.0, 1e-6)))
        eta = _param(item, "eta", 0.5, (0.0, 1.0))
        params = {"center": center, "fwhm": fwhm, "height": height, "eta": eta}
        if shape == "la":
            eta["fixed"] = True
            for name, (default, bounds) in _LA_DEFAULTS.items():
                params[name] = _param(item, name, default, bounds)
        if shape == "split_pseudo_voigt":
            for side in ("low", "high"):
                params["fwhm_" + side] = _param(
                    item, "fwhm_" + side, fwhm["value"], fwhm["bounds"])
        components.append({"id": key, "label": str(item.get("label") or key),
                           "shape": shape, "params": params})
        keys[key] = index
    return components, keys


def _fit_problem(x, y, spec, *, joint=False):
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
    for component in components:
        component["_window_x"] = xs
    component_by_id = {component["id"]: component for component in components}
    constraints = spec.get("constraints") or []
    if not isinstance(constraints, list):
        raise ValueError("constraints 必须是数组")

    deps, delta_rules, area_rules = {}, [], []
    ratio_rules, relation_edges, relation_keys = [], [], set()
    relations_by_component = {}
    for rule in constraints:
        if not isinstance(rule, dict):
            raise ValueError("constraint 必须是对象")
        kind = rule.get("type")
        if kind == "tie":
            dep = (rule.get("component"), rule.get("parameter"))
            ref = (rule.get("reference"), rule.get("parameter"))
            if (dep[0] not in by_id or ref[0] not in by_id or dep[1] not in _PARAMS or
                    dep[1] not in component_by_id[dep[0]]["params"] or
                    ref[1] not in component_by_id[ref[0]]["params"]):
                raise ValueError("tie 指向无效的 component/parameter")
            if dep in relation_keys or dep in deps:
                raise ValueError("同一组件参数不能重复约束")
            deps[dep] = (ref, float(rule.get("ratio", 1.0)), None)
        elif kind in ("doublet", "center_offset"):
            first = rule.get("reference") or (rule.get("components") or [None])[0]
            second = rule.get("component") or ((rule.get("components") or [None, None])[1])
            if first not in by_id or second not in by_id:
                raise ValueError("中心约束指向无效 component")
            if ((second, "center") in relation_keys or
                    (kind == "doublet" and any((second, name) in relation_keys
                                               for name in ("area", "fwhm", "eta")))):
                raise ValueError("同一组件参数不能重复约束")
            if any(rule_second == second for _, rule_second, *_ in delta_rules):
                raise ValueError("同一组件参数不能重复约束")
            if kind == "doublet":
                if any(rule_second == second for _, rule_second, *_ in area_rules):
                    raise ValueError("同一组件参数不能重复约束")
                delta = float(rule.get("splitting_eV"))
                tol = float(rule.get("tolerance_eV", 0))
                if tol < 0:
                    raise ValueError("doublet tolerance_eV 不能小于 0")
                delta_rules.append((first, second, delta, tol))
                ratio = float(rule.get("area_ratio", 1.0))
                if ratio <= 0:
                    raise ValueError("doublet area_ratio 必须大于 0")
                area_rules.append((first, second, ratio, None))
                if rule.get("shared_fwhm", True):
                    if (second, "fwhm") in deps or (second, "eta") in deps:
                        raise ValueError("同一组件参数不能重复约束")
                    deps[(second, "fwhm")] = ((first, "fwhm"), 1.0, None)
                    deps[(second, "eta")] = ((first, "eta"), 1.0, None)
            else:
                delta_rules.append((first, second, float(rule.get("offset_eV")), 0.0))
        elif kind == "relation":
            component, reference = rule.get("component"), rule.get("reference")
            parameter, op = rule.get("parameter"), rule.get("op")
            key, ref_key = (component, parameter), (reference, parameter)
            try:
                value = float(rule.get("value"))
                tolerance = float(rule.get("tolerance", 0))
            except (TypeError, ValueError):
                raise ValueError("relation 的 value/tolerance 必须是有限数值")
            if (component not in by_id or reference not in by_id or
                    parameter not in _PARAMS + ("area",) or
                    (parameter != "area" and (parameter not in component_by_id[component]["params"] or
                                               parameter not in component_by_id[reference]["params"]))):
                raise ValueError("relation 指向无效的 component/parameter")
            if component == reference:
                raise ValueError("relation 不允许自引用")
            if not math.isfinite(value) or not math.isfinite(tolerance) or tolerance < 0:
                raise ValueError("relation 的 value 必须有限，tolerance 不能小于 0")
            if (parameter == "center" and op != "+") or (
                    parameter != "center" and op != "*"):
                raise ValueError("relation 的 center 仅支持 +，fwhm/eta/area 仅支持 *")
            if parameter != "center" and value - tolerance <= 0:
                raise ValueError("relation 的比例范围必须大于 0")
            if (key in relation_keys or key in deps or
                    (parameter == "center" and
                     any(second == component for _, second, *_ in delta_rules))):
                raise ValueError("同一组件参数不能重复约束")
            if parameter == "area" and any(second == component for _, second, *_ in area_rules):
                raise ValueError("同一组件参数不能重复约束")
            relation_keys.add(key)
            relation_edges.append((key, ref_key))
            if parameter == "center":
                delta_rules.append((reference, component, value, tolerance))
            elif parameter == "area":
                area_rules.append((reference, component, value, None))
                if tolerance:
                    ratio_rules.append(("area", reference, component, value, tolerance,
                                        len(area_rules) - 1))
            else:
                deps[key] = (ref_key, value, None)
                if tolerance:
                    ratio_rules.append(("dependency", ref_key, key, value, tolerance, None))
            relations_by_component.setdefault(component, []).append({
                "component": component, "reference": reference, "parameter": parameter,
                "op": op, "value": value, "tolerance": tolerance
            })
        else:
            raise ValueError("不支持的 constraint type: %s" % kind)

    graph = dict(relation_edges)
    visiting, visited = set(), set()
    def visit_relation(key):
        if key in visiting:
            raise ValueError("relation 约束存在循环依赖")
        if key in visited or key not in graph:
            return
        visiting.add(key)
        visit_relation(graph[key])
        visiting.remove(key)
        visited.add(key)
    for relation_key in graph:
        visit_relation(relation_key)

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
            if param == "center" and any(second == key for _, second, *_ in delta_rules):
                continue
            if param == "height" and any(second == key for _, second, *_ in area_rules):
                continue
            if param == "eta" and component["shape"] in ("gaussian", "lorentzian"):
                continue
            if cfg["fixed"]:
                continue
            add_free(key, param, cfg["value"], cfg["bounds"])
    for index, ratio_rule in enumerate(ratio_rules):
        kind, reference, component, value, tolerance, area_index = ratio_rule
        ratio_index = len(free)
        free.append(("__relation_ratio_%d" % index, "ratio", value,
                     (value - tolerance, value + tolerance)))
        if kind == "dependency":
            deps[component] = (reference, value, ratio_index)
        else:
            first, second, _, _ = area_rules[area_index]
            area_rules[area_index] = (first, second, value, ratio_index)
    delta_indices = []
    offset_components = {}
    for first, second, delta, tol in delta_rules:
        if tol:
            delta_indices.append(len(free))
            initial_delta = (component_by_id[second]["params"]["center"]["value"] -
                             component_by_id[first]["params"]["center"]["value"])
            initial_delta = min(delta + tol, max(delta - tol, initial_delta))
            free.append(("__delta_%d" % len(delta_indices), "center", initial_delta,
                         (delta - tol, delta + tol)))
            offset_components[free[-1][0]] = second
        else:
            delta_indices.append(None)
    initial = np.array([item[2] for item in free], dtype=float)
    lower = np.array([item[3][0] for item in free], dtype=float)
    upper = np.array([item[3][1] for item in free], dtype=float)
    if np.any(lower >= upper):
        raise ValueError("自由参数 bounds 必须有正宽度")

    derived_references = {dep: ref[0] for dep, (ref, _, _) in deps.items()}
    derived_references.update({(second, "center"): first for first, second, *_ in delta_rules})
    derived_references.update({(second, "height"): first for first, second, *_ in area_rules})

    def expand(q, conflicts=None, clipped=None):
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
            for dep, (ref, ratio, ratio_index) in deps.items():
                value = values[ref[0]][ref[1]] * (
                    q[ratio_index] if ratio_index is not None else ratio)
                if values[dep[0]][dep[1]] != value:
                    values[dep[0]][dep[1]] = value
                    changed = True
            if not changed:
                break
        for _ in range(len(delta_rules) + 1):
            for rule_index, (first, second, delta, _) in enumerate(delta_rules):
                idx = delta_indices[rule_index]
                values[second]["center"] = values[first]["center"] + (
                    q[idx] if idx is not None else delta)
        for _ in range(len(area_rules) + 1):
            for first, second, ratio, ratio_index in area_rules:
                if ratio_index is not None:
                    ratio = q[ratio_index]
                factor_a = _area_factor(component_by_id[first], values[first])
                factor_b = _area_factor(component_by_id[second], values[second])
                values[second]["height"] = values[first]["height"] * ratio * factor_a / factor_b
        # Absolute component bounds take priority over derived relations and joint mappings.
        for component in components:
            key = component["id"]
            params = values[key]
            for name, cfg in component["params"].items():
                lo, hi = cfg["bounds"]
                expected = params[name]
                params[name] = min(hi, max(lo, expected))
                if (conflicts is not None and params[name] != expected and
                        (key, name) in derived_references):
                    if clipped is not None:
                        clipped.add((key, name))
                    tolerance = (RELATION_CONFLICT_EV_ATOL if name in _ENERGY_PARAMS else
                                 RELATION_CONFLICT_RTOL * max(abs(expected), abs(params[name])))
                    if abs(params[name] - expected) >= tolerance:
                        conflicts.append({"component": key, "reference": derived_references[(key, name)],
                                          "parameter": name, "expected": float(expected),
                                          "actual": float(params[name]), "bounds": [lo, hi]})
        return values

    def curves(q):
        params = expand(q)
        return [ _curve(c, params[c["id"]], xs) for c in components ]

    vectorizable = not any(c["shape"] == "la" for c in components) and not any(
        component_by_id[key]["shape"] == "split_pseudo_voigt"
        for first, second, _, _ in area_rules for key in (first, second)
    )
    mc_vectorizable = not any(component_by_id[key]["shape"] in ("la", "split_pseudo_voigt")
                             for first, second, _, _ in area_rules for key in (first, second))
    last_eval_x, last_eval_residual = None, None

    def residual(q, *, reuse=False):
        nonlocal last_eval_x, last_eval_residual
        if reuse and last_eval_x is not None and np.array_equal(q, last_eval_x):
            return last_eval_residual
        result = background + np.sum(curves(q), axis=0) - ys
        last_eval_x, last_eval_residual = np.array(q, copy=True), result
        return result

    def residual_batch(q_batch):
        count = len(q_batch)
        values = {}
        for component in components:
            key = component["id"]
            values[key] = {}
            for param, cfg in component["params"].items():
                index = indices.get((key, param))
                values[key][param] = (
                    q_batch[:, index] if index is not None else
                    np.full(count, cfg["value"], dtype=float))
            if component["shape"] == "split_pseudo_voigt":
                values[key]["fwhm"] = (
                    values[key]["fwhm_low"] + values[key]["fwhm_high"]) / 2
        for _ in range(len(deps) + 1):
            changed = False
            for dep, (ref, ratio, ratio_index) in deps.items():
                value = values[ref[0]][ref[1]] * (
                    q_batch[:, ratio_index] if ratio_index is not None else ratio)
                if not np.array_equal(values[dep[0]][dep[1]], value):
                    values[dep[0]][dep[1]] = value
                    changed = True
            if not changed:
                break
        for _ in range(len(delta_rules) + 1):
            for rule_index, (first, second, delta, _) in enumerate(delta_rules):
                index = delta_indices[rule_index]
                values[second]["center"] = values[first]["center"] + (
                    q_batch[:, index] if index is not None else delta)
        for _ in range(len(area_rules) + 1):
            for first, second, ratio, ratio_index in area_rules:
                if ratio_index is not None:
                    ratio = q_batch[:, ratio_index]
                factor_a = area_factor_batch(component_by_id[first], values[first])
                factor_b = area_factor_batch(component_by_id[second], values[second])
                values[second]["height"] = values[first]["height"] * ratio * factor_a / factor_b
        for component in components:
            for name, cfg in component["params"].items():
                values[component["id"]][name] = np.clip(
                    values[component["id"]][name], *cfg["bounds"])
        return background + np.sum(
            [curve_batch(component, values[component["id"]], xs)
             for component in components], axis=0) - ys

    def area_factor_batch(component, values):
        width, eta = values["fwhm"], values["eta"]
        shape = component["shape"]
        if shape == "gaussian":
            return width * math.sqrt(math.pi) / (2.0 * math.sqrt(math.log(2.0)))
        if shape == "lorentzian":
            return width * math.pi / 2.0
        return width * (
            (1.0 - eta) * math.sqrt(math.pi) / (2.0 * math.sqrt(math.log(2.0)) )
            + eta * math.pi / 2.0)

    def curve_batch(component, values, x):
        shape = component["shape"]
        if shape == "la":
            # Height-only perturbations and shared mappings reuse each distinct LA profile.
            names = ("center", "fwhm", "alpha", "beta", "gauss_fwhm")
            shapes, inverse = np.unique(np.column_stack([values[k] for k in names]),
                                        axis=0, return_inverse=True)
            kernel_fft_cache = {}
            profiles = np.asarray([_curve(component, dict(zip(names, row), height=1.0), x,
                                          kernel_fft_cache=kernel_fft_cache)
                                   for row in shapes])
            return values["height"][:, None] * profiles[inverse]
        center = values["center"][:, None]
        height = values["height"][:, None]
        dx = x[None, :] - center
        if shape == "split_pseudo_voigt":
            width = np.where(dx < 0, values["fwhm_low"][:, None],
                             values["fwhm_high"][:, None])
        else:
            width = values["fwhm"][:, None]
        g = np.exp(-4.0 * math.log(2.0) * (dx / width) ** 2)
        if shape == "gaussian":
            return height * g
        l = 1.0 / (1.0 + 4.0 * (dx / width) ** 2)
        if shape == "lorentzian":
            return height * l
        eta = values["eta"][:, None]
        return height * ((1.0 - eta) * g + eta * l)

    def vectorized_jacobian(q):
        nonlocal last_eval_x, last_eval_residual
        q = np.asarray(q, dtype=float)
        base = (last_eval_residual if last_eval_x is not None and
                np.array_equal(q, last_eval_x) else residual(q))
        steps = np.sqrt(np.finfo(float).eps) * np.maximum(1.0, np.abs(q))
        lower_room, upper_room = q - lower, upper - q
        direction = np.where(upper_room >= steps, 1.0, -1.0)
        room = np.where(direction > 0, upper_room, lower_room)
        steps = np.minimum(steps, room)
        perturbed = np.broadcast_to(q, (len(q), len(q))).copy()
        diagonal = np.arange(len(q))
        perturbed[diagonal, diagonal] += direction * steps
        return ((residual_batch(perturbed) - base) /
                (direction * steps)[:, None]).T

    def finish(q, jac, nfev, success, message, covariance=None):
        iterations = nfev
        relation_conflicts = []
        clipped_parameters = set()
        params, component_curves = expand(q, relation_conflicts, clipped_parameters), curves(q)
        envelope = background + np.sum(component_curves, axis=0)
        residuals = ys - envelope
        ss_res = float(np.sum(residuals ** 2))
        ss_tot = float(np.sum((ys - np.mean(ys)) ** 2))
        r_squared = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
        dof = max(1, len(ys) - len(q))
        reduced_chi2 = ss_res / dof
        if covariance is None and len(q) and jac.size:
            try:
                covariance = np.linalg.pinv(jac.T @ jac) * reduced_chi2
            except np.linalg.LinAlgError:
                covariance = None

        def errors_for(key):
            output = {}
            if covariance is None:
                return output
            base = params[key]
            for param in base:
                gradient = np.zeros(len(q))
                for i in range(len(q)):
                    step = math.sqrt(np.finfo(float).eps) * max(1.0, abs(q[i]))
                    q2 = q.copy()
                    q2[i] += step
                    gradient[i] = (expand(q2)[key][param] - base[param]) / step
                output[param] = float(math.sqrt(max(0.0, gradient @ covariance @ gradient)))
            return output

        def effective_relation_value(relation, target_component, target_params):
            reference = relation["reference"]
            parameter = relation["parameter"]
            reference_params = params[reference]
            if parameter == "center":
                return target_params["center"] - reference_params["center"]
            if parameter == "area":
                target_value = target_params["height"] * _area_factor(target_component, target_params)
                ref_component = components[by_id[reference]]
                reference_value = reference_params["height"] * _area_factor(ref_component, reference_params)
            else:
                target_value = target_params[parameter]
                reference_value = reference_params[parameter]
            return target_value / reference_value if abs(reference_value) > 1e-15 else None

        results = []
        for index, component in enumerate(components):
            key = component["id"]
            p = params[key]
            area = p["height"] * _area_factor(component, p)
            cfgs = component["params"]
            bounds_hit = [name for name in cfgs
                          if (joint or name in ("center", "fwhm", "fwhm_low", "fwhm_high", "height")
                              or (key, name) in clipped_parameters) and (
                              abs(p[name] - cfgs[name]["bounds"][0]) <= 1e-7 or
                              abs(p[name] - cfgs[name]["bounds"][1]) <= 1e-7)]
            results.append({
                "id": key, "label": component["label"], "shape": component["shape"],
                "center": p["center"], "fwhm": p["fwhm"], "height": p["height"],
                "area": area, "area_percent": 0.0,
                "eta": p["eta"], "standard_errors": errors_for(key),
                "standard_error_note": "近似标准误", "bounds_hit": bounds_hit,
                "effective_relations": [{
                    "reference": relation["reference"],
                    "parameter": relation["parameter"], "op": relation["op"],
                    "value": relation["value"], "tolerance": relation["tolerance"],
                    "effective_value": effective_relation_value(relation, component, p)
                } for relation in relations_by_component.get(key, [])],
                "fwhm_low": p.get("fwhm_low"), "fwhm_high": p.get("fwhm_high"),
                **{name: p[name] for name in _LA_DEFAULTS if name in p},
                "curve": component_curves[index].tolist()
            })
        total_area = sum(item["area"] for item in results)
        for item in results:
            item["area_percent"] = item["area"] / total_area * 100 if total_area else 0.0
        return {
            "relation_conflicts": relation_conflicts,
            "correlations": _correlations(components, expand, q, covariance),
            "uncertainty": None,
            "schema": "peak-fit-result/1", "engine_version": ENGINE_VERSION,
            "x": xs.tolist(), "data": ys.tolist(), "background": background.tolist(),
            "components": results, "envelope": envelope.tolist(),
            "residual": residuals.tolist(), "r_squared": r_squared,
            **_information_criteria(ss_res, len(ys), len(q)),
            "reduced_chi2": reduced_chi2, "iterations": iterations, "nfev": nfev,
            "converged": success, "message": message, "background_info": bg_info,
            "charge_correction": {"shift": shift, "target_eV": charge.get("target_eV")}
            if charge else None
        }

    return {"initial": initial, "lower": lower, "upper": upper,
            "residual": residual, "jacobian": vectorized_jacobian if vectorizable else "2-point",
            "mc_jacobian": vectorized_jacobian if mc_vectorizable else "2-point",
            "residual_batch": residual_batch if mc_vectorizable else None,
            "finish": finish, "expand": expand, "components": components,
            "offset_components": offset_components, "center_rules": delta_rules,
            "free": free, "xs": xs, "ys": ys}


def _solve(problem, initial=None, deadline=None, residual=None, max_nfev=None):
    base_residual = residual or problem["residual"]
    def objective(q):
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Monte Carlo 时间上限")
        return base_residual(q)
    q0 = problem["initial"] if initial is None else initial
    if not len(q0):
        return q0, np.empty((len(objective(q0)), 0)), 0, True, "所有参数固定"
    fit = least_squares(objective, q0, bounds=(problem["lower"], problem["upper"]),
                        jac=problem.get("mc_jacobian", problem["jacobian"]) if max_nfev is not None else problem["jacobian"],
                        x_scale="jac",
                        max_nfev=max_nfev if max_nfev is not None else max(20000, 200 * len(q0)))
    return fit.x, fit.jac, int(fit.nfev), bool(fit.success), str(fit.message)


def _covariance(jac, residual):
    if not jac.size:
        return None
    return np.linalg.pinv(jac.T @ jac) * float(residual @ residual) / max(1, len(residual) - jac.shape[1])


def _correlations(components, expand, q, covariance):
    if covariance is None or not len(q):
        return []
    def metrics(vector):
        values = expand(vector)
        numbers, names = [], []
        for c in components:
            p = values[c["id"]]
            for key, value in {**p, "area": p["height"] * _area_factor(c, p)}.items():
                names.append(c["id"] + "." + key)
                numbers.append(value)
        return names, np.asarray(numbers)
    names, base = metrics(q)
    gradients = np.zeros((len(base), len(q)))
    for i in range(len(q)):
        step = np.sqrt(np.finfo(float).eps) * max(1, abs(q[i]))
        q2 = q.copy(); q2[i] += step
        gradients[:, i] = (metrics(q2)[1] - base) / step
    cov = gradients @ covariance @ gradients.T
    sd = np.sqrt(np.maximum(0, np.diag(cov)))
    output = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            if sd[i] > 1e-10 and sd[j] > 1e-10:
                r = float(np.clip(cov[i,j] / (sd[i] * sd[j]), -1, 1))
                if abs(r) >= 0.9:
                    output.append({"a": names[i], "b": names[j], "r": r})
    return output


def _mc_settings(spec):
    if not isinstance(spec, dict):
        raise ValueError("spec 必须是对象")
    cfg = spec.get("uncertainty") or {}
    if not isinstance(cfg, dict):
        raise ValueError("uncertainty 必须是对象")
    count = cfg.get("monte_carlo", 0)
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError("monte_carlo 必须是非负整数")
    seconds = cfg.get("time_limit_seconds", 30)
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Monte Carlo time_limit_seconds 必须是正有限秒数")
    return count, cfg.get("seed"), float(seconds)


def _mc_budget(solved):
    return min(max(20000, 200 * len(solved[0])), max(MC_MAX_NFEV, 3 * solved[2]))


def _add_mc(results, samples, requested, seed, elapsed, time_limit=30, max_nfev=MC_MAX_NFEV):
    converged_samples = [sample for sample in samples if all(r["converged"] for r in sample.values())]
    for id_, result in results.items():
        result["uncertainty"] = {"method": "monte_carlo", "requested": requested,
            "completed": len(samples), "seed": seed, "elapsed_seconds": elapsed,
            "converged": len(converged_samples), "unconverged": len(samples) - len(converged_samples),
            "max_nfev": max_nfev,
            "time_limit_seconds": time_limit,
            "timed_out": len(samples) < requested}
        for index, component in enumerate(result["components"]):
            values = [sample[id_]["components"][index] for sample in converged_samples]
            for key, target in (("center", "center_sd"), ("fwhm", "fwhm_sd"), ("area_percent", "area_pct_sd")):
                component[target] = float(np.std([v[key] for v in values], ddof=1)) if len(values) > 1 else None


def _information_criteria(rss, n, k):
    likelihood = n * math.log(max(float(rss) / n, np.finfo(float).tiny))
    return {"aic": likelihood + 2 * k, "bic": likelihood + k * math.log(n), "n_free": k}


def fit_peaks(x, y, spec):
    """Fit a spectrum; uncertainty accepts monte_carlo, seed, time_limit_seconds (default 30)."""
    count, seed, time_limit = _mc_settings(spec)
    problem = _fit_problem(x, y, spec)
    solved = _solve(problem)
    result = problem["finish"](*solved)
    if count:
        max_nfev = _mc_budget(solved)
        start = time.monotonic(); deadline = start + time_limit
        rng = np.random.default_rng(seed)
        samples = []
        base = np.asarray(result["residual"])
        sigma = float(np.std(base, ddof=1))
        for _ in range(count):
            perturbation = base + rng.normal(0, sigma, len(base))
            def residual(q):
                return problem["residual"](q) + perturbation
            try:
                sample = problem["finish"](*_solve(problem, solved[0], deadline, residual, max_nfev))
            except TimeoutError:
                break
            samples.append({"single": sample})
        _add_mc({"single": result}, samples, count, seed, time.monotonic() - start, time_limit, max_nfev)
    return result


def fit_peaks_series(datasets, spec, offset_exceptions=None):
    """Compare shared offsets by greedy forward selection; never run MC here.

    An explicit offset_exceptions list evaluates exactly that manual setting.
    Candidate BICs use the same pooled data and actual joint free-parameter count.
    """
    if not isinstance(datasets, list) or len(datasets) < 2:
        raise ValueError("系列比较至少需要两条谱")
    spec = copy.deepcopy(spec)
    spec.pop("uncertainty", None)
    datasets = copy.deepcopy(datasets)
    for data in datasets:
        if isinstance(data, dict) and isinstance(data.get("spec"), dict):
            data["spec"].pop("uncertainty", None)
    candidates = []

    def evaluate(exceptions):
        fitted = fit_peaks_global(datasets, spec, {"offset_exceptions": exceptions})
        candidates.append({"offset_exceptions": fitted["shared"]["offset_exceptions"],
                           **fitted["quality"]})
        return fitted

    current = evaluate([] if offset_exceptions is None else offset_exceptions)
    eligible = []
    if offset_exceptions is None:
        # Include free center groups present in multiple files, including a free
        # anchor; fixed centers and exact local relations cannot be released.
        groups = {}
        for data in datasets:
            problem = _fit_problem(data.get("x"), data.get("y"), data.get("spec", spec), joint=True)
            for key, parameter, *_ in problem["free"]:
                if parameter == "center":
                    component = problem["offset_components"].get(key, key)
                    groups.setdefault(component, set()).add(data["id"])
        eligible = [key for key, present in groups.items() if len(present) >= 2]
        while True:
            selected = current["shared"]["offset_exceptions"]
            best = current
            for component in eligible:
                if component in selected:
                    continue
                trial = evaluate(selected + [component])
                if trial["quality"]["converged"] and trial["quality"]["bic"] < best["quality"]["bic"]:
                    best = trial
            if current["quality"]["bic"] - best["quality"]["bic"] <= SERIES_BIC_DELTA:
                break
            current = best
    current["series_candidates"] = candidates
    current["series_selection"] = {
        "bic_delta": SERIES_BIC_DELTA, "eligible_components": eligible,
        "mode": "manual" if offset_exceptions is not None else "greedy_forward",
        "reason": ("手动指定峰位例外；保留样品内约束与绝对范围" if offset_exceptions is not None else
                   "从全部共享开始，每轮加入使联合 BIC 下降最多且超过 10 的峰位组分，直至无改善（经验默认值）")}
    return current


def fit_peaks_global(datasets, spec, shared=None):
    """Joint least squares; each dataset may override spec for optional components.

    shared.offset_exceptions accepts component ids or labels and only releases
    cross-dataset center sharing; local constraints and bounds remain in force.
    """
    if not isinstance(datasets, list) or not datasets:
        raise ValueError("datasets 必须是非空数组")
    settings = {"share_fwhm": True, "share_shape": True, "share_offsets": True,
                "offset_exceptions": []}
    if shared is not None:
        if (not isinstance(shared, dict) or set(shared) - set(settings) or
                any(not isinstance(v, bool) for k, v in shared.items() if k != "offset_exceptions")):
            raise ValueError("shared 仅支持 share_fwhm/share_shape/share_offsets 布尔值及 offset_exceptions 数组")
        settings.update(shared)
    if (not isinstance(settings["offset_exceptions"], list) or
            any(not isinstance(v, str) or not v for v in settings["offset_exceptions"])):
        raise ValueError("offset_exceptions 必须是组分 id 或标签的字符串数组")
    count, seed, time_limit = _mc_settings(spec)
    ids, problems = [], []
    for data in datasets:
        if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"]:
            raise ValueError("dataset 需要非空字符串 id、x、y")
        if data["id"] in ids:
            raise ValueError("dataset id 重复")
        ids.append(data["id"])
        local_spec = data.get("spec", spec)
        if not isinstance(local_spec, dict):
            raise ValueError("dataset spec 必须是对象")
        problems.append(_fit_problem(data.get("x"), data.get("y"), local_spec, joint=True))
    labels = {c["id"]: c["label"] for p in problems for c in p["components"]}
    exceptions = set()
    for name in settings["offset_exceptions"]:
        matches = [key for key, label in labels.items() if name in (key, label)]
        if not matches:
            raise ValueError("offset_exceptions 指向无效组分: " + name)
        exceptions.update(matches)
    settings["offset_exceptions"] = [key for key in labels if key in exceptions]
    initial, lower, upper, mappings, owners = [], [], [], [], {}
    common = set.intersection(*[{c["id"] for c in p["components"]} for p in problems])
    anchor = next((c["id"] for c in problems[0]["components"] if c["id"] in common),
                  problems[0]["components"][0]["id"])
    first_free = {(key, param): i for i, (key, param, *_rest) in enumerate(problems[0]["free"])}
    can_shift = anchor in common and (anchor, "center") in first_free
    offset_mappings, shape_mappings, center_mappings = {}, {}, {}
    center_counts = {}
    for problem in problems:
        for key, param, *_ in problem["free"]:
            if param == "center" and not key.startswith("__"):
                center_counts[key] = center_counts.get(key, 0) + 1
    for dataset_index, problem in enumerate(problems):
        mapping = []
        local_anchor = None
        if (dataset_index and can_shift and settings["share_offsets"] and any(
                param == "center" and key not in exceptions and center_counts.get(key, 0) > 1
                for key, param, *_ in problem["free"])):
            local_anchor = len(initial)
            initial.append(0.0)
            anchor_cfg = next(c for c in problem["components"] if c["id"] == anchor)["params"]["center"]
            lower.append(anchor_cfg["bounds"][0] - anchor_cfg["value"])
            upper.append(anchor_cfg["bounds"][1] - anchor_cfg["value"])
            owners[local_anchor] = ids[dataset_index] + ".shift"
        for key, param, value, bounds in problem["free"]:
            offset_key = problem["offset_components"].get(key, key)
            share_offset = settings["share_offsets"] and offset_key not in exceptions
            share = ((settings["share_fwhm"] and param in ("fwhm", "fwhm_low", "fwhm_high")) or
                     (settings["share_shape"] and param in ("eta", *_LA_DEFAULTS)))
            if share_offset and key.startswith("__delta_") and offset_key in offset_mappings:
                mapping.append(dict(offset_mappings[offset_key]))
            elif share and (key, param) in shape_mappings:
                mapping.append(dict(shape_mappings[(key, param)]))
            elif share_offset and param == "center" and key in center_mappings:
                coefficients = dict(center_mappings[key])
                if local_anchor is not None:
                    coefficients[local_anchor] = 1.0
                mapping.append(coefficients)
            else:
                index = len(initial)
                mapping.append({index: 1.0})
                initial.append(value); lower.append(bounds[0]); upper.append(bounds[1])
                owners[index] = ids[dataset_index] + "." + key + "." + param
            if share_offset and key.startswith("__delta_"):
                offset_mappings.setdefault(offset_key, mapping[-1])
            if share:
                shape_mappings.setdefault((key, param), mapping[-1])
            if share_offset and param == "center" and not key.startswith("__"):
                coefficients = dict(mapping[-1])
                if local_anchor is not None:
                    coefficients[local_anchor] = coefficients.get(local_anchor, 0) - 1
                center_mappings.setdefault(key, {i: v for i, v in coefficients.items() if v})
        mappings.append(mapping)
    matrices = []
    for mapping in mappings:
        matrix = np.zeros((len(mapping), len(initial)))
        for row, coefficients in enumerate(mapping):
            for col, value in coefficients.items():
                matrix[row, col] = value
        matrices.append(matrix)
    def residual(q):
        return np.concatenate([p["residual"](m @ q) for p, m in zip(problems, matrices)])
    active_columns = [np.flatnonzero(np.any(m != 0, axis=0)) for m in matrices]

    def mc_jacobian(q):
        steps = np.sqrt(np.finfo(float).eps) * np.maximum(1.0, np.abs(q))
        lower_room, upper_room = q - joint["lower"], joint["upper"] - q
        direction = np.where(upper_room >= steps, 1.0, -1.0)
        steps = direction * np.minimum(steps, np.where(direction > 0, upper_room, lower_room))
        perturbed = np.broadcast_to(q, (len(q), len(q))).copy()
        diagonal = np.arange(len(q))
        perturbed[diagonal, diagonal] += steps
        blocks = []
        for problem, matrix, columns in zip(problems, matrices, active_columns):
            block = np.zeros((len(problem["xs"]), len(q)))
            if len(columns):
                base = problem["residual"](matrix @ q, reuse=True)
                batch = problem["residual_batch"](perturbed[columns] @ matrix.T)
                block[:, columns] = ((batch - base) / steps[columns, None]).T
            blocks.append(block)
        return np.concatenate(blocks)

    joint = {"initial": np.asarray(initial), "lower": np.asarray(lower), "upper": np.asarray(upper),
             "jacobian": "2-point", "residual": residual,
             "mc_jacobian": mc_jacobian if all(p["residual_batch"] is not None for p in problems) else "2-point"}
    solved = _solve(joint)
    q, jac, nfev, converged, message = solved
    covariance = _covariance(jac, residual(q))
    def finish(vector, joint_covariance=covariance, status=None):
        results = {}
        for id_, problem, matrix in zip(ids, problems, matrices):
            local_q = matrix @ vector
            local_cov = matrix @ joint_covariance @ matrix.T if joint_covariance is not None else None
            results[id_] = problem["finish"](local_q, np.empty((len(problem["xs"]), 0)),
                                             *(status or (nfev, converged, message)), local_cov)
        return results
    results = finish(q)
    # Classify derived centers too: a fixed doublet splitting follows its reference.
    shared_offsets, independent_offsets = [], []
    for key in labels:
        if key == anchor:
            if key in exceptions:
                independent_offsets.append(key)
            continue
        present = [p for p in problems if key in {c["id"] for c in p["components"]}]
        def offset_is_shared(component, problem):
            if not settings["share_offsets"] or component in exceptions:
                return False
            if component == anchor:
                return True
            for first, second, delta, tolerance in problem["center_rules"]:
                if second == component:
                    return offset_is_shared(first, problem)
            return any(key == component and param == "center" for key, param, *_ in problem["free"]) or (
                not can_shift and next(c for c in problem["components"]
                                       if c["id"] == component)["params"]["center"]["fixed"])
        target = shared_offsets if len(present) > 1 and all(
            offset_is_shared(key, p) for p in present) else independent_offsets
        target.append(key)
    shared_values = {}
    for index, owner in owners.items():
        shared_values[owner] = {"value": float(q[index]), "error":
            float(np.sqrt(max(0, covariance[index,index]))) if covariance is not None else None}
    # Also expose the resolved shared parameters by component id, without dataset prefixes.
    parameter_sources = {}
    for index, problem in enumerate(problems):
        for component in problem["components"]:
            parameter_sources.setdefault(component["id"], index)
    values = [problem["expand"](matrix @ q) for problem, matrix in zip(problems, matrices)]
    parameters = {}
    for key, index in parameter_sources.items():
        params = values[index][key]
        parameters[key] = {name: value for name, value in params.items()
            if (settings["share_fwhm"] and name in ("fwhm", "fwhm_low", "fwhm_high")) or
               (settings["share_shape"] and name in ("eta", *_LA_DEFAULTS))}
        if (settings["share_offsets"] and key not in exceptions and anchor in values[index] and
                (key == anchor or key in shared_offsets)):
            parameters[key]["offset"] = params["center"] - values[index][anchor]["center"]
    parameter_errors = {}
    for key in parameters:
        index = parameter_sources[key]
        parameter_errors[key] = {}
        for name in parameters[key]:
            gradient = np.zeros(len(q))
            for i in range(len(q)):
                step = np.sqrt(np.finfo(float).eps) * max(1, abs(q[i]))
                perturbed = q.copy(); perturbed[i] += step
                p2 = problems[index]["expand"](matrices[index] @ perturbed)
                value = p2[key]["center"] - p2[anchor]["center"] if name == "offset" else p2[key][name]
                gradient[i] = (value - parameters[key][name]) / step
            parameter_errors[key][name] = (float(np.sqrt(max(0, gradient @ covariance @ gradient)))
                                            if covariance is not None else None)
    if count:
        max_nfev = _mc_budget(solved)
        start = time.monotonic(); deadline = start + time_limit
        rng = np.random.default_rng(seed)
        samples = []
        offsets = np.concatenate([np.asarray(r["residual"]) for r in results.values()])
        sigmas = np.concatenate([np.full(len(r["residual"]), np.std(r["residual"], ddof=1))
                                 for r in results.values()])
        for _ in range(count):
            perturbation = offsets + rng.normal(0, sigmas)
            try:
                sample_solved = _solve(joint, q, deadline, lambda v: residual(v) + perturbation, max_nfev)
            except TimeoutError:
                break
            samples.append(finish(sample_solved[0], None, sample_solved[2:]))
        _add_mc(results, samples, count, seed, time.monotonic() - start, time_limit, max_nfev)
    residuals = residual(q)
    all_y = np.concatenate([p["ys"] for p in problems])
    ss_total = float(np.sum((all_y - all_y.mean()) ** 2))
    return {"results": results,
            "correlations": [dict(pair, dataset=id_) for id_, result in results.items()
                             for pair in result["correlations"]],
            "shared": {"settings": settings, "parameters": parameters,
            "anchor": anchor, "component_labels": labels,
            "shared_offsets": shared_offsets, "independent_offsets": independent_offsets,
            "offset_exceptions": settings["offset_exceptions"],
            "errors": parameter_errors,
            "variables": shared_values}, "quality": {
        "r_squared": 1 - float(residuals @ residuals) / ss_total if ss_total else 1.0,
        "reduced_chi2": float(residuals @ residuals) / max(1, len(all_y) - len(q)),
        **_information_criteria(float(residuals @ residuals), len(all_y), len(q)),
        "converged": converged}}
