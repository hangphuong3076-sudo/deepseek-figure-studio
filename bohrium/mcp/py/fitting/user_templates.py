"""User XPS models, stored alongside shape calibrations."""
import json
import math
import uuid
from datetime import datetime, timezone

from instruments.xps_drift import normalize_region


def user_templates(path, method="GET", body=None):
    records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    if method == "GET":
        return records
    if not isinstance(body, dict):
        raise ValueError("模板请求必须是对象")
    if method == "DELETE":
        if not body.get("id"):
            raise ValueError("删除模板需要 id")
        records = [item for item in records if item["id"] != body["id"]]
        result = {"id": body["id"]}
    else:
        region = normalize_region(body.get("region"))
        name = str(body.get("name") or "").strip()
        spec, model = body.get("spec"), body.get("model")
        if not name or not region or not isinstance(spec, dict) or not isinstance(model, dict):
            raise ValueError("模板需要名称、区域、spec 和 model")
        if any(not isinstance(value, list) or not value or
               any(not isinstance(component, dict) for component in value)
               for value in (spec.get("components"), model.get("components"))):
            raise ValueError("模板至少需要一个组分")
        def finite(value):
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("模板不能包含非有限数值")
            if isinstance(value, dict):
                for item in value.values():
                    finite(item)
            elif isinstance(value, list):
                for item in value:
                    finite(item)
        finite(body)
        for component in spec["components"]:
            if component.get("shape") not in ("la", "pseudo_voigt", "gaussian", "lorentzian", "split_pseudo_voigt"):
                raise ValueError("模板峰形无效")
        result = {"id": uuid.uuid4().hex, "name": name, "region": region,
                  "default": body.get("default") is True, "spec": spec, "model": model,
                  "source": body.get("source"), "created": datetime.now(timezone.utc).isoformat()}
        if result["default"]:
            for item in records:
                if item["region"] == region:
                    item["default"] = False
        records.append(result)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(records, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temp.replace(path)
    return result
