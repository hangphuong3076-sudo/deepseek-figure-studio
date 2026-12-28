"""Contract 4: deterministic per-run category composition, with cheap preflight."""
from . import route, composition


@route("gcms/composition")
def composition_route(body, ctx):
    p = composition.parameters(body.get("parameters"))
    runs = body.get("runs")
    if body.get("validate") is True:
        result = composition.validate(runs, p)
        result["summary"] = {"template": "gcms-class-composition", "parameters": p,
                             "warnings": [composition.AREA_NOTE] + result["warnings"], "operation": "validate"}
        return result
    return composition.compose(runs, p)
