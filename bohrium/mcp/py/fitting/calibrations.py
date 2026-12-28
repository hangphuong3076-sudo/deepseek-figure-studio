"""Local, user supplied XPS line shape calibrations."""
import json
import math
import re
import uuid
from datetime import datetime, timezone

from .peaks import _LA_DEFAULTS


def shape_calibrations(path, method="GET", body=None):
    records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if method == "GET":
        return records
    if not isinstance(body, dict):
        raise ValueError("标定请求必须是对象")
    if method == "DELETE":
        if not body.get("id"):
            raise ValueError("删除标定需要 id")
        records = [item for item in records if item["id"] != body["id"]]
        result = {"id": body["id"]}
    else:
        region = re.sub(r"\s+", "", str(body.get("region", "")))
        if region.lower() == "c":
            region = "C1s"
        match = re.fullmatch(r"([A-Za-z]{1,2})(\d[spdf])(?:\d(?:/\d)?)?", region, re.I)
        if not match or not body.get("component"):
            raise ValueError("标定需要区域（如 Pt4f）和组分")
        region = match[1].capitalize() + match[2].lower()
        shape = body.get("shape")
        if shape not in ("la", "pseudo_voigt", "gaussian", "lorentzian", "split_pseudo_voigt"):
            raise ValueError("无效标定峰形")
        params = body.get("params")
        required = ["fwhm"] + (list(_LA_DEFAULTS) if shape == "la" else ["eta"])
        if not isinstance(params, dict) or any(key not in params for key in required):
            raise ValueError("标定缺少形状参数")
        params = {key: float(value) for key, value in params.items()
                  if key in ("fwhm", "eta", "fwhm_low", "fwhm_high", *_LA_DEFAULTS)}
        for key, value in params.items():
            lo, hi = _LA_DEFAULTS[key][1] if key in _LA_DEFAULTS else (
                (0, 1) if key == "eta" else (1e-12, float("inf")))
            if not math.isfinite(value) or not lo <= value <= hi:
                raise ValueError("标定参数无效: " + key)
        result = {"id": uuid.uuid4().hex, "region": region,
                  "component": str(body["component"]), "shape": shape, "params": params,
                  "pass_energy": body.get("pass_energy"), "instrument": body.get("instrument"),
                  "source": body.get("source"), "created": datetime.now(timezone.utc).isoformat()}
        records.append(result)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    return result
