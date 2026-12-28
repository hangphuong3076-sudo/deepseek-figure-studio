import importlib
import pkgutil


class NotFound(LookupError):
    """Unknown MS route or missing scan cache (HTTP 404); KeyError/IndexError are not."""


ROUTES = {}
UNAVAILABLE_ROUTES = {}
_DISCOVERED = False


def route(name):
    if not isinstance(name, str) or not name:
        raise ValueError("质谱接口名称必须是非空字符串")

    def register(fn):
        if name in ROUTES:
            raise ValueError("质谱接口已注册：%s" % name)
        ROUTES[name] = fn
        return fn

    return register


def discover():
    global _DISCOVERED
    if _DISCOVERED:
        return
    _DISCOVERED = True
    for module_info in pkgutil.iter_modules(__path__):
        module_name = module_info.name
        if not module_name.startswith("routes_"):
            continue
        try:
            importlib.import_module("." + module_name, __name__)
        except Exception as exc:  # a broken route must not disable other routes
            UNAVAILABLE_ROUTES[module_name] = (
                "%s 质谱接口加载失败：%s" % (module_name, exc))


def dispatch(name, body, ctx):
    discover()
    fn = ROUTES.get(name)
    if fn is None:
        raise NotFound("未找到质谱接口：%s" % name)
    if not isinstance(body, dict):
        raise ValueError("质谱接口请求体必须是 JSON 对象")
    return fn(body, ctx)
