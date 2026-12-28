# -*- coding: utf-8 -*-
"""mcp_server.py — v3-agent-plugin 的 MCP stdio 服务。

协议：stdio 逐行 JSON-RPC 2.0（MCP 兼容）。
  - initialize      -> protocolVersion / capabilities.tools / serverInfo
  - tools/list      -> 由 tools_spec.py（单一来源）生成
  - tools/call      -> 按工具名分发，返回 content:[{type:"text",text:"<JSON>"}]，顶层含 ok
  - 错误码：-32700 解析错误 / -32601 未知方法 / -32602 参数错误 / -32603 内部错误
  - 通知（无 id 的消息）一律不回包。

职责三分法（PLUGIN-API.md）：
  1) 图形语义 -> Node 桥 bridge.js（shared/lib 内核，白名单 fn）
  2) 网络调用 -> Python urllib 直连 DeepSeek（key 不进 Node、不写日志）
  3) 文件/导出 -> py/docio.py + 内核 SVG 经 py/figraster.py 统一转换

健壮性约定：
  - 任何工具异常都转成 ok:false + 中文 error，绝不抛出未捕获异常导致进程退出。
  - bridge.js 子进程崩溃自动重启一次，第二次失败返回可读中文排查提示。
"""

import base64
from bisect import bisect_right
from contextlib import contextmanager
import collections
import hashlib
import json
import math
import os
for _thread_env in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_thread_env, "1")
import re
import sys
import threading
import time
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent


def _resolve_node():
    explicit = os.environ.get("FIGURE_NODE")
    if explicit:
        return explicit
    root = PLUGIN_DIR.parent
    for candidate in (root / "runtime" / "node" / "node.exe",
                      root / ".tools" / "node" / "node.exe"):
        if candidate.is_file():
            return str(candidate)
    import shutil
    return shutil.which("node") or "node"

# 自包含预设目录解析（插件副本补丁，原版只有最后一级回退）：
#   1) 本目录 presets/          —— MCP 独立安装形态（presets 与 server.py 同目录）
#   2) 上一级 presets/          —— bundle 完整插件包形态（presets 在插件根）
#   3) ../shared/presets        —— 与框架仓库同置时的原始布局（兼容回退）
_PRESETS_CANDIDATES = (
    PLUGIN_DIR / "presets",
    PLUGIN_DIR.parent / "presets",
    PLUGIN_DIR.parent / "shared" / "presets",
)
SHARED_PRESETS_DIR = next(
    (d for d in _PRESETS_CANDIDATES if d.is_dir()),
    PLUGIN_DIR.parent / "shared" / "presets",
)
PY_DIR = PLUGIN_DIR / "py"

sys.path.insert(0, str(PLUGIN_DIR))
sys.path.insert(0, str(PY_DIR))

import applog  # noqa: E402
from build_identity import BUILD, VERSION, matches as _matches_build  # noqa: E402
import figpaths as FIGPATHS  # noqa: E402
from figure_input import FigureInputError  # noqa: E402


# The host and stdio backend share the same generated schema. Importing the
# schema generator itself scans every instrument reader, including SciPy.
def _tool_catalog():
    path = PLUGIN_DIR / "tools.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf8"))["tools"]
    import tools_spec
    return tools_spec.mcp_tools()


def __getattr__(name):
    if name in ("queue", "shutil", "subprocess"):
        from importlib import import_module
        return import_module(name)
    # Keep the existing module aliases (including urlopen mocks) without
    # importing the HTTP, XML and workbook stacks for initialize / tools/list.
    if name == "urllib":
        import urllib.request
        return urllib
    if name == "ET":
        import xml.etree.ElementTree as ET
        return ET
    if name == "SPREADSHEET":
        return _spreadsheet_module()
    if name in _IO_MODULES:
        return _io_module(name)
    # Preserve access for callers that regenerate or inspect the schema.
    if name == "tools_spec":
        import tools_spec
        return tools_spec
    # viewer.py imports these public aliases even when running without readers.
    if name in ("INSTRUMENTS", "FITTING"):
        from importlib import import_module
        try:
            return import_module(name.lower())
        except ImportError:
            return None
    raise AttributeError(name)


MCP_TOOLS = _tool_catalog()
MCP_INPUTS = {tool["name"]: tool["inputSchema"] for tool in MCP_TOOLS}


# ---------------------------------------------------------------------------
# 全局状态
# ---------------------------------------------------------------------------

SERVER_INFO = {"name": "figure-plugin", "title": "科研绘图 MCP 插件 (v3)", "version": VERSION, **BUILD}
PROTOCOL_VERSION_DEFAULT = "2024-11-05"

API_BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEFAULT_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")

_VIEWER_PORT_DEFAULT = 8770
_KEY_FROM_FILE = {"value": None}

_BRIDGE = None
_BRIDGE_LOCK = threading.Lock()

_IO_MODULES = {
    "DOCIO": ("docio", "提示：py/docio.py 尚未就绪，工程文件读写将使用内置兜底实现"),
    "FIGRASTER": ("figraster", "提示：py/figraster.py 尚未就绪，位图/PDF 导出将返回中文错误"),
}


def _io_module(name):
    # Preserve module attributes and explicit overrides, including None.
    # Defer optional I/O while the client initializes or browses tools.
    if name not in globals():
        from importlib import import_module
        module, diagnostic = _IO_MODULES[name]
        try:
            globals()[name] = import_module(module)
        except Exception:
            globals()[name] = None
            _log(diagnostic)
    return globals()[name]


def _spreadsheet_module():
    # Keep the same optional-reader semantics and respect an explicit override.
    global SPREADSHEET
    if "SPREADSHEET" not in globals():
        try:
            import spreadsheet as SPREADSHEET
        except Exception:
            SPREADSHEET = None
    return SPREADSHEET


def _optional_module(name, diagnostic):
    from importlib import import_module
    try:
        return import_module(name)
    except ImportError as exc:
        raise ToolError(f"{diagnostic}：{exc}") from exc


SPREADSHEET_EXTENSIONS = frozenset((".xlsx", ".xlsm", ".xls"))
SPREADSHEET_MIME_TYPES = frozenset((
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel.sheet.macroenabled.12",
    "application/vnd.ms-excel",
    "application/octet-stream",
))
MAX_SPREADSHEET_BYTES = 20 * 1024 * 1024
MAX_INSTRUMENT_BYTES = 300 * 1024 * 1024


def _log(msg):
    """日志只写 stderr；严禁输出 API key。"""
    sys.stderr.write("[mcp_server] %s\n" % msg)
    sys.stderr.flush()


# ---------------------------------------------------------------------------
# 预设加载（journals / templates / palettes 来自 shared/presets）
# ---------------------------------------------------------------------------

def _load_preset_file(name):
    path = SHARED_PRESETS_DIR / name
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:  # pragma: no cover
        _log("读取预设失败 %s：%s" % (path, e))
        return None


_PRESETS_RAW = {
    "journals": _load_preset_file("journals.json"),
    "templates": _load_preset_file("templates.json"),
    "palettes": _load_preset_file("palettes.json"),
    "styles": _load_preset_file("styles.json"),
    "peak_references": _load_preset_file("peak_references.json"),
}


def _journal_preset(journal_id):
    raw = _PRESETS_RAW.get("journals")
    if not raw or not journal_id:
        return None
    for item in raw.get("presets", []):
        if item.get("id") == journal_id:
            return item
    return None


def _template_by_chart_type(chart_type):
    raw = _PRESETS_RAW.get("templates")
    if not raw or not chart_type:
        return None
    for item in raw.get("templates", []):
        if item.get("chart_type") == chart_type:
            return item
    return None


_TEMPLATE_CAPABILITY_NOTES = {
    "full": "本地可按有效数据真实生成 SVG；仍须检查数据映射与最终视觉质量。",
    "layout": "仅创建空白复合版式，不会自动填入真实图表；请逐面板添加数据与图形。",
    "unsupported": "仅供示意和预览，当前不能真实生成，禁止通过 MCP/AI 应用。",
}
_RENDER_TYPE_CACHE = {"types": None}
_RENDERER_DEFINITION_RE = re.compile(
    r"^\s*RENDERS\.([A-Za-z_$][\w$]*)\s*=\s*function\s*\(", re.M)


def _fallback_render_chart_types():
    path = PLUGIN_DIR / "lib" / "data.js"
    try:
        with open(path, "r", encoding="utf-8") as f:
            source = f.read()
    except Exception as exc:
        raise ToolError("无法读取当前 FigData 渲染器能力表：%s" % exc) from exc
    types = frozenset(_RENDERER_DEFINITION_RE.findall(source))
    if not types:
        raise ToolError("当前 FigData 未暴露任何 RENDERS 实现，无法判定模板能力")
    return types


def _render_chart_types():
    cached = _RENDER_TYPE_CACHE.get("types")
    if cached is not None:
        return cached
    try:
        result = bcall("data.chart_types")
        if isinstance(result, dict):
            result = result.get("chartTypes", result.get("chart_types"))
        if isinstance(result, (list, tuple, set, frozenset)) and all(
                isinstance(item, str) and item for item in result):
            types = frozenset(result)
            _RENDER_TYPE_CACHE["types"] = types
            return types
    except (BridgeCallError, BridgeError):
        pass

    try:
        result = bcall("data.supports_chart_type", chart_type="__capability_probe__")
        if isinstance(result, dict):
            result = result.get("supported")
        if isinstance(result, bool):
            raw = _PRESETS_RAW.get("templates") or {}
            supported = set()
            for item in raw.get("templates", []):
                chart_type = item.get("chart_type")
                if not isinstance(chart_type, str) or not chart_type:
                    continue
                verdict = bcall("data.supports_chart_type", chart_type=chart_type)
                if isinstance(verdict, dict):
                    verdict = verdict.get("supported")
                if not isinstance(verdict, bool):
                    raise BridgeCallError("supportsChartType 返回格式异常")
                if verdict:
                    supported.add(chart_type)
            types = frozenset(supported)
            _RENDER_TYPE_CACHE["types"] = types
            return types
    except (BridgeCallError, BridgeError):
        pass

    types = _fallback_render_chart_types()
    _RENDER_TYPE_CACHE["types"] = types
    return types


def _template_with_capability(item):
    template = dict(item)
    chart_type = template.get("chart_type")
    if template.get("category") == "diagram":
        try:
            support = bcall("diagram.supports_template", template_id=template.get("id"))
            capability = "full" if support.get("supported") is True else "unsupported"
            template["schematic_mode"] = "raw_parameters_only"
            template["schematic_reason"] = support.get("reason")
        except (BridgeError, BridgeCallError):
            capability = "unsupported"
    elif chart_type is None:
        capability = "layout"
    elif isinstance(chart_type, str) and chart_type in _render_chart_types():
        capability = "full"
    else:
        capability = "unsupported"
    template["capability"] = capability
    template["can_apply"] = capability != "unsupported"
    template["auto_generate"] = capability == "full" and template.get("category") != "diagram"
    template["capability_note"] = (template.get("schematic_reason") or _TEMPLATE_CAPABILITY_NOTES[capability]) \
        if template.get("category") == "diagram" else _TEMPLATE_CAPABILITY_NOTES[capability]
    return template


def _require_template_applicable(template_id):
    raw = _PRESETS_RAW.get("templates") or {}
    item = next((tpl for tpl in raw.get("templates", [])
                 if tpl.get("id") == template_id), None)
    if item is None:
        raise ToolError("未找到模板：%s" % template_id)
    template = _template_with_capability(item)
    if not template["can_apply"]:
        raise ToolError(
            "模板「%s」当前仅支持示意预览，不能真实生成；已禁止应用。"
            "请改用 capability=full 的模板或 capability=layout 的空白版式。"
            % (template.get("name") or template_id))
    return template


def _require_chart_renderable(chart_type):
    if not isinstance(chart_type, str) or not chart_type:
        raise ToolError("图表缺少有效的 chartType，已停止真实渲染")
    if chart_type not in _render_chart_types():
        raise ToolError(
            "chartType=%s 当前本地 FigData 不支持真实 SVG 渲染；"
            "已停止生成占位成功结果。请改用 capability=full 的模板。" % chart_type)


# ---------------------------------------------------------------------------
# Node 桥（bridge.js）
# ---------------------------------------------------------------------------

class ToolError(Exception):
    """工具级业务错误 -> ok:false + 中文 error。"""


class BridgeError(Exception):
    """桥进程级错误（启动失败/崩溃/超时），消息含排查提示。"""


class BridgeCallError(Exception):
    """桥返回 ok:false（业务失败，不需要重启重试）。"""


class Bridge(object):
    """常驻 Node 子进程；stdin 每行一个请求，stdout 每行一个响应。

    崩溃自动重启一次并重试当前调用；第二次失败抛 BridgeError（含排查提示）。
    """

    def __init__(self, plugin_dir):
        self._dir = str(plugin_dir)
        self._proc = None
        self._lock = threading.RLock()
        self._requests = self._resp_q = None
        self._req_seq = 0
        self._stderr_tail = collections.deque(maxlen=30)
        self._last_start_error = None

    # -- 进程管理 ----------------------------------------------------------

    def _alive(self):
        return self._requests is not None and self._proc is not None and self._proc.poll() is None

    def _spawn(self):
        from draw_start import spawn_bridge
        try:
            proc = spawn_bridge(self._dir, _resolve_node())
        except OSError as e:
            self._last_start_error = str(e)
            raise BridgeError("无法启动 Node 桥（node bridge.js）：%s" % e)
        self.attach(proc)

    def attach(self, proc):
        """Bind each worker and both queues to a single renderer generation."""
        import queue
        with self._lock:
            if self._proc is not None:
                raise BridgeError("Node 桥已启动")
            self._requests = queue.SimpleQueue()
            self._resp_q = queue.SimpleQueue()
            self._proc = proc
            try:
                threading.Thread(target=self._exchange_loop,
                                 args=(proc, self._requests, self._resp_q), daemon=True).start()
                threading.Thread(target=self._stderr_loop, args=(proc.stderr,), daemon=True).start()
            except RuntimeError:
                self.close()
                raise

    def close(self):
        with self._lock:
            self._kill()

    def _kill(self):
        import subprocess
        proc = self._proc
        if proc is None:
            return
        # End the child before touching buffered streams. A blocked writer can
        # hold the stdin lock, so closing stdin first could hang the caller.
        if self._requests is not None:
            self._requests.put(None)  # release an idle worker, too
            self._requests = self._resp_q = None
        try:
            proc.kill()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired) as exc:
            # Retain ownership for the next cleanup attempt. Never launch a
            # replacement alongside a renderer we could not stop.
            if proc.poll() is None:
                raise BridgeError("无法停止失联的 Node 桥，请核对进程状态") from exc
        self._proc = None
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except (OSError, ValueError):
                pass

    def _restart(self):
        self._kill()
        try:
            self._spawn()
            return True
        except BridgeError:
            return False

    def start_if_idle(self):
        """Start a cold kernel without sending a request or waiting on another caller."""
        if self._lock.acquire(blocking=False):
            try:
                # call() still owns retries and reporting any startup failure.
                return self._proc is None and self._restart()
            finally:
                self._lock.release()
        return False

    def _exchange_loop(self, proc, requests, responses):
        """One request at a time. Keep both blocking pipe operations off the caller."""
        try:
            while True:
                task = requests.get()
                if task is None:
                    return
                rid, payload = task
                del task
                proc.stdin.write(payload)
                proc.stdin.flush()
                del payload
                for line in proc.stdout:
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        self._stderr_tail.append("stdout 非法 JSON 行: %s" % line[:200])
                        continue
                    if not isinstance(msg, dict) or msg.get("id") != rid:
                        continue
                    responses.put(msg)
                    # No document or encoded reply should survive an idle wait.
                    del msg, line
                    break
                else:
                    return  # EOF even if the process is still alive
        except (OSError, ValueError) as exc:
            self._stderr_tail.append("桥管道中断: %s" % str(exc)[:200])
        finally:
            responses.put({"__bridge_eof__": True})

    def _stderr_loop(self, stream):
        try:
            for line in stream:
                self._stderr_tail.append(line.rstrip()[:300])
        except Exception:
            pass

    def _stderr_dump(self):
        if not self._stderr_tail:
            return ""
        return "；桥 stderr 末尾记录：%s" % " | ".join(list(self._stderr_tail)[-5:])

    @staticmethod
    def _hint(detail):
        return (
            "%s。Node 桥已自动重启一次仍失败，请排查："
            "1) 运行 `node --version` 确认 Node.js ≥22 已安装且在 PATH 中；"
            "2) 确认本插件目录（mcp/）下的 bridge.js 存在，并手动运行 `node bridge.js` 观察是否报错；"
            "3) 桥依赖本插件目录 mcp/lib/ 下的内核文件（shared/lib 逐字节副本）。"
        ) % detail

    # -- 调用 ---------------------------------------------------------------

    def call(self, fn, args, timeout=60):
        import queue
        with self._lock:
            last_err = None
            for attempt in (1, 2):  # 崩溃后只自动重启重试一次
                if not self._alive():
                    if not self._restart():
                        raise BridgeError(self._hint(
                            self._last_start_error or "启动失败" + self._stderr_dump()))
                    # Load the validator and SVG geometry code during the kernel's
                    # cold start. Font and raster engines still load only on demand.
                    # On an already running bridge this would delay creation.
                    if fn == "doc.create":
                        _io_module("DOCIO")
                        import export_bounds  # noqa: F401
                self._req_seq += 1
                rid = self._req_seq
                try:
                    payload = json.dumps(
                        {"id": rid, "fn": fn, "args": args}, ensure_ascii=False) + "\n"
                except (TypeError, ValueError, RecursionError) as exc:
                    raise BridgeError("无法编码桥请求（fn=%s）：%s" % (fn, exc)) from exc
                deadline = time.monotonic() + timeout
                self._requests.put((rid, payload))
                del payload
                while True:
                    remain = deadline - time.monotonic()
                    if remain <= 0:
                        last_err = "桥在 %g 秒内未响应（fn=%s）" % (timeout, fn)
                        break
                    try:
                        msg = self._resp_q.get(timeout=min(remain, 1.0))
                    except queue.Empty:
                        continue
                    if msg.get("__bridge_eof__"):
                        last_err = "Node 桥管道已断开（fn=%s）" % fn
                        break
                    if msg.get("id") != rid:
                        continue  # 上一次超时请求的迟到响应，忽略
                    if msg.get("ok"):
                        return msg.get("result")
                    # 桥业务失败：不重启不重试，原样转成中文错误
                    raise BridgeCallError(str(msg.get("error") or "桥返回未知错误"))
                # A live process with a disconnected pipe cannot be retried.
                self._kill()
            raise BridgeError(self._hint(last_err or "未知桥错误" + self._stderr_dump()))


def _get_bridge():
    global _BRIDGE
    with _BRIDGE_LOCK:
        if _BRIDGE is None:
            _BRIDGE = Bridge(PLUGIN_DIR)
        return _BRIDGE


def bcall(fn, timeout=60, **kwargs):
    """Send each document or table once. Only apply_all consumes nested options."""
    if fn == "ops.apply_all":
        kwargs["opts"] = {k: v for k, v in kwargs.items() if k not in ("doc", "ops")}
    return _get_bridge().call(fn, kwargs, timeout=timeout)


# ---------------------------------------------------------------------------
# doc / 工程文件（优先 docio.py，缺失时内置兜底）
# ---------------------------------------------------------------------------

def _require_doc(a):
    doc = a.get("doc")
    if not isinstance(doc, dict) or "canvas" not in doc or "elements" not in doc:
        raise ToolError("缺少有效的 doc 参数（应为 FigureDocument 对象，含 canvas/elements 字段）")
    return doc


def _as_doc_result(res, fn_name):
    """桥返回值 -> (doc, extra)；兼容 {doc, ...} 与直接返回 doc 两种形状。"""
    if isinstance(res, dict) and "doc" in res:
        extra = {k: v for k, v in res.items() if k != "doc"}
        return res["doc"], extra
    if isinstance(res, dict):
        return res, {"changed": True}
    raise ToolError("桥调用 %s 返回结果格式异常，无法取得文档" % fn_name)


def _validate_doc(doc):
    """结构校验：优先 docio/figraster 的实现，否则内置最小校验。返回中文错误列表。"""
    for alias, names in (("DOCIO", ("validate_doc", "validate")),
                         ("FIGRASTER", ("validate_doc",))):
        mod = _io_module(alias)
        if mod is None:
            continue
        for name in names:
            fn = getattr(mod, name, None)
            if callable(fn):
                try:
                    return list(fn(doc) or [])
                except TypeError:
                    continue  # 签名不匹配，尝试下一个
                except Exception as e:
                    return ["结构校验失败：%s" % e]
    errors = []
    if not isinstance(doc, dict):
        return ["doc 必须是 JSON 对象"]
    if doc.get("schema_version") != "1.0":
        errors.append("schema_version 必须为 \"1.0\"")
    canvas = doc.get("canvas")
    if not isinstance(canvas, dict):
        errors.append("缺少 canvas 画布对象")
    else:
        for k in ("width_mm", "height_mm", "dpi", "background"):
            if k not in canvas:
                errors.append("canvas 缺少必填字段 %s" % k)
        if not isinstance(canvas.get("width_mm"), (int, float)) or canvas.get("width_mm", 0) <= 0:
            errors.append("canvas.width_mm 必须为正数")
        if not isinstance(canvas.get("height_mm"), (int, float)) or canvas.get("height_mm", 0) <= 0:
            errors.append("canvas.height_mm 必须为正数")
    if not isinstance(doc.get("elements"), list):
        errors.append("elements 必须是数组")
    if not isinstance(doc.get("meta"), dict):
        errors.append("缺少 meta 对象")
    return errors


def _save_project_file(doc, path, assets, *, on_bytes=None):
    """保存工程文件；优先 docio.save_project，否则内置实现。"""
    docio = _io_module("DOCIO")
    if callable(getattr(docio, "save_project", None)):
        try:
            res = docio.save_project(doc, path, assets, on_bytes=on_bytes)
            return str(res) if res else str(path)
        except Exception as e:
            raise ToolError("保存工程失败：%s" % e)
    doc2 = json.loads(json.dumps(doc, ensure_ascii=False))
    history = doc2.pop("history", [])
    project = {
        "format": "figure-project",
        "format_version": "1.0",
        "doc": doc2,
        "history": history,
        "assets": assets if isinstance(assets, dict) else {},
    }
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(project, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_output(p, payload)
    if on_bytes is not None:
        on_bytes(payload)
    return str(p)


def _atomic_output(p, payload):
    """Preserve a previous file on write errors, even without optional docio."""
    docio = _io_module("DOCIO")
    if callable(getattr(docio, "atomic_write", None)):
        docio.atomic_write(str(p), payload)
        return
    import tempfile
    fd, temp = tempfile.mkstemp(dir=str(p.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, p)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def _load_project_file(path, *, on_bytes=None):
    """读取工程文件；优先 docio.load_project，否则内置实现。"""
    if not os.path.isfile(path):
        raise ToolError("文件不存在：%s" % path)
    docio = _io_module("DOCIO")
    if callable(getattr(docio, "load_project", None)):
        try:
            return docio.load_project(path, on_bytes=on_bytes)
        except FigureInputError:
            raise
        except Exception as e:
            raise ToolError("读取工程失败：%s" % e)
    payload = Path(path).read_bytes()
    if on_bytes is not None:
        on_bytes(payload)
    obj = json.loads(payload.decode("utf-8-sig"))
    if isinstance(obj, dict) and obj.get("format") == "figure-project" and isinstance(obj.get("doc"), dict):
        doc = obj["doc"]
        history = obj.get("history", [])
        doc["history"] = history
        return {"doc": doc, "history": history}
    if isinstance(obj, dict) and "canvas" in obj:
        return {"doc": obj, "history": obj.get("history", [])}
    raise ToolError("不是有效的工程文件（*.figureproj.json）：%s" % path)


# ---------------------------------------------------------------------------
# DeepSeek（网络走 Python，key 不进 Node、不写日志、不进返回值）
# ---------------------------------------------------------------------------

def get_api_key():
    if _KEY_FROM_FILE.get("value"):
        return _KEY_FROM_FILE["value"]
    return os.environ.get("DEEPSEEK_API_KEY") or None


MAX_REVIEW_IMAGE_BYTES = 20 * 1024 * 1024


def _validate_review_image(value):
    """Return a canonical PNG/JPEG data URL without accepting remote resources."""
    if not isinstance(value, str):
        raise ToolError("png_base64 必须是 PNG/JPEG 的 Base64 字符串或 data URL")
    value = value.strip()
    if not value:
        raise ToolError("png_base64 不能为空；不传图时请省略该字段")
    if value.lower().startswith(("http://", "https://", "//")):
        raise ToolError("png_base64 不接受远程 URL；请提供 PNG/JPEG Base64 或光栅 data URL")

    declared_mime = None
    payload = value
    if value.lower().startswith("data:"):
        header, separator, payload = value.partition(",")
        header_parts = header.split(";")
        if not separator or len(header_parts) != 2 or header_parts[1].lower() != "base64":
            raise ToolError("png_base64 data URL 格式无效，应为 data:image/png;base64,... 或 JPEG 等价形式")
        declared_mime = header_parts[0][5:].lower()
        if declared_mime not in ("image/png", "image/jpeg", "image/jpg"):
            raise ToolError("png_base64 只接受 PNG/JPEG 光栅 data URL，不支持 SVG 或其他格式")

    if not payload:
        raise ToolError("png_base64 缺少 Base64 图片数据")
    max_base64_chars = 4 * ((MAX_REVIEW_IMAGE_BYTES + 2) // 3)
    if len(payload) > max_base64_chars:
        raise ToolError("png_base64 图片过大：解码后不得超过 %d 字节" % MAX_REVIEW_IMAGE_BYTES)
    try:
        raw = base64.b64decode(payload.encode("ascii"), validate=True)
    except (UnicodeEncodeError, ValueError) as exc:
        raise ToolError("png_base64 不是合法的 Base64 图片数据") from exc
    if len(raw) > MAX_REVIEW_IMAGE_BYTES:
        raise ToolError("png_base64 图片过大：解码后不得超过 %d 字节" % MAX_REVIEW_IMAGE_BYTES)

    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        actual_mime = "image/png"
    elif raw.startswith(b"\xff\xd8\xff"):
        actual_mime = "image/jpeg"
    else:
        raise ToolError("png_base64 不是有效的 PNG/JPEG 光栅图；不支持 SVG 或其他格式")
    declared_mime = "image/jpeg" if declared_mime == "image/jpg" else declared_mime
    if declared_mime is not None and declared_mime != actual_mime:
        raise ToolError("png_base64 data URL 声明的 %s 与实际 %s 图片不一致"
                        % (declared_mime, actual_mime))
    return "data:%s;base64,%s" % (actual_mime, payload)


def _deepseek_chat(messages, timeout=60, image_data_url=None):
    key = get_api_key()
    if not key:
        raise ToolError("未配置 DeepSeek API key（设置环境变量 DEEPSEEK_API_KEY 或 --key-file）")
    if image_data_url is not None:
        messages = list(messages)
        for index in range(len(messages) - 1, -1, -1):
            if messages[index].get("role") == "user":
                last_user = dict(messages[index])
                content = last_user.get("content")
                if isinstance(content, str):
                    parts = [{"type": "text", "text": content}]
                elif isinstance(content, list):
                    parts = list(content)
                else:
                    raise ToolError("附带审阅图片时，最后一个 user content 必须是字符串或内容 parts 数组")
                parts.append({"type": "image_url", "image_url": {"url": image_data_url}})
                last_user["content"] = parts
                messages[index] = last_user
                break
        else:
            raise ToolError("附带审阅图片时 messages 中必须至少有一条 user 消息")
    body = {
        "model": DEFAULT_MODEL,
        "messages": messages,
        "stream": False,
    }
    import urllib.request
    req = urllib.request.Request(
        API_BASE_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def _parse_json_items(text):
    """从模型回复中提取 JSON（容忍 ``` 围栏与前后说明文字）。"""
    if text is None:
        raise ValueError("模型回复为空")
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.S).strip()
    try:
        return json.loads(s)
    except ValueError:
        pass
    for lo, hi in ((s.find("["), s.rfind("]")), (s.find("{"), s.rfind("}"))):
        if lo >= 0 and hi > lo:
            try:
                return json.loads(s[lo:hi + 1])
            except ValueError:
                continue
    raise ValueError("模型回复中未找到合法 JSON")


# ---------------------------------------------------------------------------
# 桥批量应用 EditOp 的公共流程
# ---------------------------------------------------------------------------

def _order_elements_parents_first(elements):
    """容器（group/panel）必须先于其子元素入档，否则 add_element 报父元素不存在。"""
    remaining = list(elements)
    ordered, placed = [], set()
    while remaining:
        progressed = False
        for el in list(remaining):
            pid = el.get("parent_id")
            if pid and pid not in placed:
                continue
            ordered.append(el)
            if el.get("id"):
                placed.add(el["id"])
            remaining.remove(el)
            progressed = True
        if not progressed:  # 悬挂引用：按原顺序兜底
            ordered.extend(remaining)
            break
    return ordered


# ---------------------------------------------------------------------------
# 历史记录以当前文档的持久检查点及操作为准。
# 不按 doc.id / rev / 历史哈希在会话之间共享快照，导入的副本可能已被修改。
# ---------------------------------------------------------------------------


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()) + \
        time.strftime("%z")[:3] + ":" + time.strftime("%z")[3:]


def _last_rev(doc):
    hist = doc.get("history") or []
    if not hist:
        return 0
    return hist[-1].get("rev") or 0



def _fill_sha256(doc, rev, extra=None):
    """优先使用同一事务的摘要。旧桥和回退操作单独请求，计算失败保留 null。"""
    try:
        sha = (extra["history_digest"] if extra is not None and "history_digest" in extra
               else bcall("doc.sha256", doc=doc))
        if isinstance(sha, str) and sha:
            for rec in doc.get("history", []):
                if rec.get("rev") == rev and not rec.get("doc_sha256"):
                    rec["doc_sha256"] = sha
                    break
    except Exception:
        pass


def _record_history(doc, ops, label, source="ai", checkpoint=False, pre_doc=None):
    """从变更前文档经 FigOps 生成同一事务，避免旁路裁剪与持久基线推进。"""
    if not isinstance(pre_doc, dict):
        raise ToolError("历史事务缺少变更前文档，已停止生成可能无法回放的记录")
    work = pre_doc if isinstance(pre_doc.get("history"), list) else {**pre_doc, "history": []}
    res = bcall(
        "ops.apply_all", doc=work, ops=ops, label=label, source=source,
        ts=_now_iso(), checkpoint=bool(checkpoint), returnHistoryDigest=True,
    )
    work, extra = _as_doc_result(res, "ops.apply_all")
    applied = extra.get("applied")
    if not isinstance(applied, int) or isinstance(applied, bool) or applied < 0:
        raise ToolError("桥调用 ops.apply_all 返回的 applied 不是非负整数")
    if applied == 0 or extra.get("changed") is False:
        return doc
    rev = _last_rev(work)
    _fill_sha256(work, rev, extra)
    return work


class EditValidationError(ToolError):
    def __init__(self, verdict):
        errors = verdict.get("errors") or ["未知校验错误"]
        super().__init__("EditOp 校验失败，未应用任何变更：%s" % "；".join(map(str, errors)))
        self.failure = verdict.get("first_failure") or {}


def _apply_ops_with_history(doc, ops, label, source="ai"):
    """经内核完整校验和 applyAll 应用一批 EditOp，记录可重放的事务。"""
    work = doc if isinstance(doc.get("history"), list) else {**doc, "history": []}
    # The JS transaction validates the whole batch, then checks each op against
    # the preceding revision. Comparing every op to the original corrupts A→B→A.
    res = bcall(
        "ops.apply_all", doc=work, ops=ops, label=label, source=source,
        ts=_now_iso(), checkpoint=False, returnValidation=True, returnHistoryDigest=True,
    )
    if isinstance(res, dict) and "validation" in res:
        raise EditValidationError(res["validation"])
    work, extra = _as_doc_result(res, "ops.apply_all")
    applied = extra.get("applied")
    if not isinstance(applied, int) or isinstance(applied, bool) or applied < 0:
        raise ToolError("桥调用 ops.apply_all 返回的 applied 不是非负整数")
    if applied == 0 or extra.get("changed") is False:
        return doc, 0
    rev = _last_rev(work)
    _fill_sha256(work, rev, extra)
    return work, applied


# ---------------------------------------------------------------------------
# 工具实现（名称与 tools_spec.py 一一对应）
# ---------------------------------------------------------------------------

def tool_figure_create(a):
    opts = {}
    for k in ("width_mm", "height_mm", "dpi", "title"):
        if k in a and a[k] is not None:
            opts[k] = a[k]
    doc, _ = _as_doc_result(bcall("doc.create", **opts), "doc.create")
    payload = {"ok": True, "doc": doc}
    if a.get("journal_id"):
        jid = a["journal_id"]
        pre_doc = json.loads(json.dumps(doc, ensure_ascii=False))
        res = bcall("presets.apply_canvas", preset_id=jid, doc=doc)
        doc, extra = _as_doc_result(res, "presets.apply_canvas")
        op = extra.get("op")
        if isinstance(op, dict):
            doc = _record_history(doc, [op], "套用画布预设 %s" % jid, "preset",
                                  pre_doc=pre_doc)
        payload["doc"] = doc
        warnings = extra.get("warnings") or []
        if warnings:
            payload["warnings"] = warnings
    return payload


def tool_figure_templates(a):
    raw = _PRESETS_RAW.get("templates")
    if not raw:
        raise ToolError("无法读取 presets/templates.json（应位于 %s）" % SHARED_PRESETS_DIR)
    include_unsupported = a.get("include_unsupported", False)
    if not isinstance(include_unsupported, bool):
        raise ToolError("include_unsupported 必须是布尔值")
    capability = a.get("capability")
    if capability is not None and capability not in _TEMPLATE_CAPABILITY_NOTES:
        raise ToolError("capability 必须是 full / layout / unsupported")
    items = [_template_with_capability(t) for t in raw.get("templates", [])]
    cat = a.get("category")
    ctype = a.get("chart_type")
    if cat:
        items = [t for t in items if t.get("category") == cat]
    if ctype:
        items = [t for t in items if t.get("chart_type") == ctype]
    if capability:
        items = [t for t in items if t["capability"] == capability]
    elif not include_unsupported:
        items = [t for t in items if t["can_apply"]]
    return {"ok": True, "templates": items}


def tool_figure_journals(a):
    raw = _PRESETS_RAW.get("journals")
    if not raw:
        raise ToolError("无法读取 presets/journals.json（应位于 %s）" % SHARED_PRESETS_DIR)
    items = raw.get("presets", [])
    cat = a.get("category")
    if cat:
        items = [j for j in items if j.get("category") == cat]
    return {"ok": True, "journals": items}


def _resolve_data_path(path):
    path = str(path)
    if os.path.isfile(path):
        return path
    for base in (PLUGIN_DIR, Path.cwd()):
        candidate = base / path
        if candidate.is_file():
            return str(candidate)
    raise ToolError("数据文件不存在：%s" % path)


def _validate_instrument_file_name(file_name):
    if not isinstance(file_name, str) or not file_name.strip():
        raise ToolError("仪器 file_name 必须是非空文件名")
    file_name = file_name.strip()
    if (len(file_name) > 255 or file_name in (".", "..")
            or "/" in file_name or "\\" in file_name
            or any(ord(char) < 32 for char in file_name)):
        raise ToolError("仪器 file_name 只能是不含路径与控制字符的文件名")
    return file_name


def _validate_instrument_base64(value):
    if not isinstance(value, str) or not value:
        raise ToolError("data_base64 必须是非空 Base64 字符串")
    max_chars = 4 * ((MAX_INSTRUMENT_BYTES + 2) // 3)
    if len(value) > max_chars:
        raise ToolError("仪器文件过大：解码后不得超过 %d 字节" % MAX_INSTRUMENT_BYTES)
    try:
        raw = base64.b64decode(value.encode("ascii"), validate=True)
    except (UnicodeEncodeError, ValueError) as exc:
        raise ToolError("data_base64 不是合法的 Base64 仪器文件数据") from exc
    if not raw:
        raise ToolError("仪器文件解码后为空")
    if len(raw) > MAX_INSTRUMENT_BYTES:
        raise ToolError("仪器文件过大：解码后不得超过 %d 字节" % MAX_INSTRUMENT_BYTES)
    return raw


def _instrument_input(args):
    allowed = {"path", "file_name", "data_base64", "format_id", "layout", "block_ids"}
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise ToolError("仪器请求包含不支持的字段：%s" % "、".join(unknown))
    if (args.get("path") is not None) == (args.get("data_base64") is not None):
        raise ToolError("必须且只能提供 path 或 data_base64 之一")
    if args.get("path") is not None:
        if args.get("file_name") is not None:
            raise ToolError("path 模式不接受 file_name")
        path = _resolve_data_path(args["path"])
        size = Path(path).stat().st_size
        if size <= 0 or size > MAX_INSTRUMENT_BYTES:
            raise ToolError("仪器文件必须非空且不得超过 %d 字节" % MAX_INSTRUMENT_BYTES)
        return path, Path(path).name
    file_name = _validate_instrument_file_name(args.get("file_name"))
    return _validate_instrument_base64(args["data_base64"]), file_name


def tool_figure_detect_instrument(args):
    if set(args) - {"path", "file_name", "data_base64"}:
        raise ToolError("仪器检测请求包含不支持的字段")
    INSTRUMENTS = _optional_module("instruments", "仪器读取模块不可用")
    path_or_bytes, file_name = _instrument_input(args)
    if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
        raw = bytes(path_or_bytes)
        candidates = INSTRUMENTS.detect(file_name, raw, len(raw))
    else:
        candidates = INSTRUMENTS.detect_path(path_or_bytes)
    return {"ok": True, "file_name": file_name, "candidates": candidates}


def tool_figure_open_instrument(args):
    INSTRUMENTS = _optional_module("instruments", "仪器读取模块不可用")
    path_or_bytes, file_name = _instrument_input(args)
    format_id = args.get("format_id")
    if format_id is not None and (not isinstance(format_id, str) or not format_id.strip()):
        raise ToolError("format_id 必须是非空字符串")
    layout = args.get("layout", "long")
    block_ids = args.get("block_ids")
    if block_ids is not None and (
            not isinstance(block_ids, list)
            or any(not isinstance(value, str) for value in block_ids)):
        raise ToolError("block_ids 必须是字符串数组")
    if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
        raw = bytes(path_or_bytes)
        candidates = INSTRUMENTS.detect(file_name, raw, len(raw))
    else:
        candidates = INSTRUMENTS.detect_path(path_or_bytes)
    dataset = INSTRUMENTS.read(path_or_bytes, file_name, format_id=format_id)
    if "ms_scans" in dataset:
        from ms import store as ms_store
        ms_store.capture(dataset, FIGPATHS.data_dir())
    result = {
        "ok": True,
        "detection": candidates,
        "dataset": INSTRUMENTS.summarize(dataset),
        "table": INSTRUMENTS.to_table(dataset, block_ids=block_ids, layout=layout),
    }
    elements = INSTRUMENTS.detect_elements(dataset)
    if elements is not None:
        result["elements"] = elements
        result["drift"] = INSTRUMENTS.check_drift(dataset)
    return result


def tool_figure_fit_peaks_series(args):
    """Read-only series model comparison; fitting reuses the joint engine."""
    FITTING = _optional_module("fitting", "分峰拟合引擎不可用")
    if (not isinstance(args, dict) or set(args) - {"datasets", "spec", "offset_exceptions"} or
            not isinstance(args.get("spec"), dict)):
        raise ToolError("系列拟合请求需要 datasets、spec 及可选 offset_exceptions")
    try:
        result = FITTING.fit_peaks_series(args.get("datasets"), args["spec"], args.get("offset_exceptions"))
    except (TypeError, ValueError, IndexError) as exc:
        raise ToolError("系列拟合失败：%s" % exc) from exc
    return {"ok": True, "result": result}


def tool_figure_fit_peaks_global(args):
    """HTTP joint-fit adapter; no document mutation."""
    FITTING = _optional_module("fitting", "分峰拟合引擎不可用")
    if (not isinstance(args, dict) or set(args) - {"datasets", "spec", "shared"} or
            not isinstance(args.get("spec"), dict)):
        raise ToolError("联合拟合请求需要 datasets、spec 及可选 shared")
    try:
        result = FITTING.fit_peaks_global(args.get("datasets"), args["spec"], args.get("shared"))
    except (TypeError, ValueError, IndexError) as exc:
        raise ToolError("联合拟合失败：%s" % exc) from exc
    return {"ok": True, "result": result}


def tool_figure_fit_peaks(args):
    FITTING = _optional_module("fitting", "分峰拟合引擎不可用")
    allowed = {"doc", "chart_id", "data", "x_column", "y_column", "spec", "approved"}
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise ToolError("分峰拟合请求包含不支持的字段：%s" % "、".join(unknown))
    spec = args.get("spec")
    if not isinstance(spec, dict):
        raise ToolError("spec 必须是峰拟合参数对象")
    chart = None
    if args.get("chart_id"):
        doc = _require_doc(args)
        chart = next((item for item in doc.get("elements", [])
                      if isinstance(item, dict) and item.get("type") == "chart"
                      and item.get("id") == args["chart_id"]), None)
        if chart is None:
            raise ToolError("未找到 chart_id：%s" % args["chart_id"])
        chart_spec = chart.get("chart") or {}
        technique = str(((chart_spec.get("characterization") or {}).get("technique") or "")).lower()
        if not any(value in technique for value in ("xps", "raman", "拉曼")):
            raise ToolError("仅支持 XPS/Raman chart")
        table = (chart_spec.get("data") or {}).get("inline")
        if not isinstance(table, dict):
            raise ToolError("目标图表必须包含 inline 数据")
        columns, rows = table.get("columns"), table.get("rows")
        mapping = chart_spec.get("mapping") or {}
        x_column = args.get("x_column") or mapping.get("x")
        y_column = args.get("y_column") or mapping.get("y")
    else:
        if args.get("approved") is True:
            raise ToolError("写入拟合结果时必须提供 chart_id")
        doc = None
        data = args.get("data")
        if not isinstance(data, dict):
            raise ToolError("必须提供 chart_id 或 data:{columns,rows}")
        columns, rows = data.get("columns"), data.get("rows")
        x_column, y_column = args.get("x_column"), args.get("y_column")
    if (not isinstance(columns, list) or not isinstance(rows, list) or
            any(not isinstance(item, str) for item in columns)):
        raise ToolError("拟合数据必须是 {columns:[字符串], rows:[数组]}")
    if len(rows) < 5 or len(rows) > 300000:
        raise ToolError("拟合数据必须为 5–300000 行")
    if x_column not in columns or y_column not in columns:
        raise ToolError("x_column/y_column 必须是数据中的列名")
    xi, yi = columns.index(x_column), columns.index(y_column)
    try:
        x = [float(row[xi]) for row in rows]
        y = [float(row[yi]) for row in rows]
        result = FITTING.fit_peaks(x, y, spec)
    except (TypeError, ValueError, IndexError) as exc:
        raise ToolError("峰拟合失败：%s" % exc) from exc
    payload = {"ok": True, "result": result}
    if args.get("approved") is True:
        current = chart["chart"]["data"]["inline"]
        source_data = chart["chart"]["data"]
        existing_cols = list(current["columns"])
        derived_names = ["Background", "Envelope"] + [
            "Component: " + item["label"] for item in result["components"]
        ] + ["Residual"]
        if any(name in existing_cols for name in derived_names):
            raise ToolError("图表已含分峰拟合列；请先删除旧拟合列或选择其他图表")
        row_by_x = {float(value): index for index, value in enumerate(result["x"])}
        output = {
            "Background": result["background"],
            "Envelope": result["envelope"],
            "Residual": result["residual"],
        }
        for component in result["components"]:
            output["Component: " + component["label"]] = [
                baseline + value for baseline, value in
                zip(result["background"], component["curve"])
            ]
        shift = result.get("charge_correction") and float(
            result["charge_correction"].get("shift") or 0) or 0.0
        original_x_name = "Original " + x_column
        keep_original_x = bool(shift and original_x_name not in existing_cols)
        merged_cols = existing_cols + ([original_x_name] if keep_original_x else [])
        merged_rows = []
        for row in rows:
            old = list(row)
            x_value = float(row[xi]) + shift
            if shift:
                old[xi] = x_value
                if keep_original_x:
                    old.append(float(row[xi]))
            fit_index = row_by_x.get(x_value)
            merged_rows.append(old + [
                output[name][fit_index] if fit_index is not None else None
                for name in derived_names
            ])
        merged_data = {"columns": merged_cols + derived_names, "rows": merged_rows}
        for key in ("source_info", "source_ref", "version"):
            if key in source_data:
                merged_data[key] = source_data[key]
        raw_sha = (source_data.get("raw_source_sha256")
                   or (source_data.get("source_info") or {}).get("sha256"))
        has_raw_sha = isinstance(raw_sha, str) and bool(
            re.fullmatch(r"(?:sha256:)?[0-9a-fA-F]{64}", raw_sha))
        source_info = json.loads(json.dumps(
            source_data.get("source_info") or {}, ensure_ascii=False, allow_nan=False))
        if has_raw_sha:
            source_info.pop("value_fingerprint", None)
        else:
            source_info = {}
            merged_data.pop("source_info", None)
        for key in ("version", "source_version"):
            if isinstance(source_info.get(key), str):
                source_info[key] = "peak-fit/1"
        if source_info:
            merged_data["source_info"] = source_info
        source_ref = next((source_info[key] for key in
                           ("locator", "uri", "path", "ref", "id", "file_name")
                           if isinstance(source_info.get(key), str) and source_info[key]),
                          source_data.get("source_ref") or source_data.get("ref")
                          or ("peak-fit:" + chart["id"]))
        merged_data["source_ref"] = source_ref
        merged_data["version"] = "peak-fit/1"
        summary = {
            "schema": "peak-fit/1", "engine_version": FITTING.ENGINE_VERSION,
            "spec": spec,
            "result": {key: result[key] for key in (
                "r_squared", "reduced_chi2", "iterations", "converged", "message"
            )},
            "components": [{key: item[key] for key in (
                "id", "label", "center", "fwhm", "height", "area", "area_percent",
                "eta", "bounds_hit", "standard_errors"
            )} for item in result["components"]],
            "references_used": spec.get("references_used", []),
            "created_at": _now_iso(),
        }
        curves = [
            {"role": "baseline", "column": "Background", "label": "Background"},
            {"role": "fit", "column": "Envelope", "label": "Envelope"},
        ] + [{"role": "component", "column": "Component: " + item["label"],
              "label": re.sub(r"\s*\([^)]*\)|\s*卫星峰$", "", item["label"])}
             for item in result["components"]]
        properties = {
            "characterization": {
                "fit_model": str(spec.get("background", "none")) + " + " +
                    ", ".join(item["shape"] for item in result["components"]),
                "fit_source": "fitted_in_app", "curves": curves,
                "peak_annotations": [],
            },
            "presentation": {"version": 1, "plot": {"componentFill": True},
                             "legend": {"position": "inside-tl",
                                        "fontSizePt": 5, "frame": False}},
            "fit": summary,
        }
        data_op = {
            "op": "set_chart_data", "targets": [chart["id"]],
            "data": merged_data, "approved": True,
            "source_ref": source_ref, "version": "peak-fit/1",
        }
        if has_raw_sha:
            data_op["raw_source_sha256"] = raw_sha
            data_op["source_info"] = source_info
        ops = [
            data_op,
            {"op": "set_chart_properties", "targets": [chart["id"]],
             "properties": properties},
        ]
        doc, applied = _apply_ops_with_history(doc, ops, "确认分峰拟合", "user")
        payload.update({"doc": doc, "applied": applied})
    return payload


# ---------------------------------------------------------------------------
# BET / BJH 与 EIS 等效电路分析（引擎：py/fitting/bet.py、py/fitting/eis.py）
# ---------------------------------------------------------------------------

EIS_IM_CONVENTIONS = ("Z''", "-Z''")
EIS_WEIGHTINGS = ("modulus", "unit", "proportional")
EIS_FIT_COLUMNS = ("Z′ fit (Ω)", "−Z″ fit (Ω)")


def _analysis_chart(args, words, label):
    """chart_id 模式：返回 (doc, chart_el, chart_spec, columns, rows)。"""
    doc = _require_doc(args)
    chart = next((item for item in doc.get("elements", [])
                  if isinstance(item, dict) and item.get("type") == "chart"
                  and item.get("id") == args["chart_id"]), None)
    if chart is None:
        raise ToolError("未找到 chart_id：%s" % args["chart_id"])
    spec = chart.get("chart") or {}
    data = spec.get("data") or {}
    info = data.get("source_info") or {}
    inst = info.get("instrument") if isinstance(info.get("instrument"), dict) else {}
    tech = " ".join(str(v or "") for v in (
        (spec.get("characterization") or {}).get("technique"),
        inst.get("technique"), info.get("technique"))).lower()
    if not any(w in tech for w in words):
        raise ToolError("仅支持 %s chart（characterization.technique 或仪器来源 technique）" % label)
    table = data.get("inline")
    if not isinstance(table, dict):
        raise ToolError("目标图表必须包含 inline 数据")
    return doc, chart, spec, table.get("columns"), table.get("rows")


def _analysis_table(columns, rows, names, min_rows):
    if (not isinstance(columns, list) or not isinstance(rows, list) or
            any(not isinstance(item, str) for item in columns)):
        raise ToolError("数据必须是 {columns:[字符串], rows:[数组]}")
    if len(rows) < min_rows or len(rows) > 300000:
        raise ToolError("数据必须为 %d–300000 行" % min_rows)
    for key, name in names.items():
        if name not in columns:
            raise ToolError("%s 必须是数据中的列名（当前：%r）" % (key, name))
    return [columns.index(name) for name in names.values()]


def _num(value):
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _bet_unit_from_column(name):
    text = str(name or "").replace("³", "3").replace(" ", "").lower()
    if "mmol/g" in text:
        return "mmol/g"
    if "cm3/g" in text or "cc/g" in text or "ml/g" in text:
        return "cm3/g STP"
    return None


def bet_analyze_arrays(p, n, unit, adsorbate="N2", p_range=None, bjh=None):
    """BET（+可选 BJH）纯计算；供 MCP 工具与 /api/fit/bet 共用。"""
    from fitting import bet as BET
    if unit not in ("cm3/g STP", "mmol/g"):
        raise ValueError("unit 必须是 'cm3/g STP' 或 'mmol/g'")
    if p_range is not None:
        if (not isinstance(p_range, (list, tuple)) or len(p_range) != 2
                or any(_num(v) is None for v in p_range)):
            raise ValueError("p_range 必须是 [lo, hi]")
        p_range = [float(p_range[0]), float(p_range[1])]
    p = [float(v) for v in p]
    n = [float(v) for v in n]
    result = {"bet": BET.bet_surface_area(p, n, unit=unit, adsorbate=adsorbate,
                                          p_range=p_range)}
    if bjh is not None:
        if not isinstance(bjh, dict) or set(bjh) - {"branch"}:
            raise ValueError("bjh 只能是 {branch}")
        if adsorbate != "N2":
            raise ValueError("BJH 仅实现 N2 77 K 参数（Kelvin/Harkins–Jura）")
        n_cm3 = [v * (BET.V_STP / 1000.0) for v in n] if unit == "mmol/g" else n
        try:
            result["bjh"] = BET.bjh_pore_distribution(
                p, n_cm3, branch=bjh.get("branch", "desorption"),
                s_bet=result["bet"]["S_BET_m2_g"])
        except ValueError as exc:
            result["bjh_error"] = str(exc)
    return result


def tool_figure_analyze_bet(args):
    allowed = {"doc", "chart_id", "data", "p_column", "n_column", "unit", "adsorbate",
               "p_range", "bjh", "approved"}
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise ToolError("BET 分析请求包含不支持的字段：%s" % "、".join(unknown))
    chart = None
    adsorbate = args.get("adsorbate")
    if args.get("chart_id"):
        doc, chart, spec, columns, rows = _analysis_chart(args, ("bet",), "BET 等温线")
        mapping = spec.get("mapping") or {}
        p_column = args.get("p_column") or mapping.get("x")
        n_column = args.get("n_column") or mapping.get("y")
        if adsorbate is None:
            acq = ((spec.get("data") or {}).get("source_info") or {}).get("acquisition") or {}
            gas = acq.get("adsorptive")
            gas = gas.get("value") if isinstance(gas, dict) else gas
            if isinstance(gas, str) and gas.strip() in ("N2", "Ar", "Kr"):
                adsorbate = gas.strip()
    else:
        if args.get("approved") is True:
            raise ToolError("写入分析结果时必须提供 chart_id")
        data = args.get("data")
        if not isinstance(data, dict):
            raise ToolError("必须提供 chart_id 或 data:{columns,rows}")
        columns, rows = data.get("columns"), data.get("rows")
        p_column, n_column = args.get("p_column"), args.get("n_column")
    pi, ni = _analysis_table(columns, rows, {"p_column": p_column, "n_column": n_column}, 4)
    unit = args.get("unit") or _bet_unit_from_column(n_column)
    if unit is None:
        raise ToolError("无法从列名「%s」判断吸附量单位；请显式提供 unit（'cm3/g STP' 或 'mmol/g'）"
                        % n_column)
    adsorbate = adsorbate if adsorbate is not None else "N2"
    pairs = [(_num(row[pi]), _num(row[ni])) for row in rows
             if isinstance(row, list) and len(row) > max(pi, ni)]
    pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
    try:
        result = bet_analyze_arrays([a for a, _ in pairs], [b for _, b in pairs], unit,
                                    adsorbate, args.get("p_range"), args.get("bjh"))
    except (TypeError, ValueError, IndexError) as exc:
        raise ToolError("BET 分析失败：%s" % exc) from exc
    result["inputs"] = {"p_column": p_column, "n_column": n_column, "unit": unit,
                        "adsorbate": adsorbate}
    payload = {"ok": True, "result": result}
    if args.get("approved") is True:
        bet = result["bet"]
        ops = bet_writeback_ops(chart, bet, result.get("bjh"),
                                "S_BET = %.0f m² g⁻¹" % bet["S_BET_m2_g"])
        doc, applied = _apply_ops_with_history(doc, ops, "写入 BET 分析", "user")
        payload.update({"doc": doc, "applied": applied})
    return payload


def _annotation_box(chart):
    tr = chart.get("transform") or {}
    x, y = _num(tr.get("x")) or 10.0, _num(tr.get("y")) or 10.0
    w, h = _num(tr.get("w")) or 120.0, _num(tr.get("h")) or 90.0
    if w <= 2 or h <= 2:  # 相对坐标的 chart：退回画布左上角
        x, y, w, h = 10.0, 10.0, 120.0, 90.0
    return {"x": round(x + w * 0.12, 3), "y": round(y + h * 0.62, 3),
            "w": round(w * 0.52, 3), "h": 6.0, "rotation": 0}


def bet_writeback_ops(chart, bet, bjh, text):
    """BET 写回：表征元数据（fit_model）+ 文本标注 + provenance 摘要；不改数据。"""
    summary = {key: bet[key] for key in (
        "S_BET_m2_g", "C", "n_m", "n_m_unit", "r2", "p_range_used", "points_used",
        "range_mode", "all_criteria_pass", "cross_section_nm2", "engine_version")}
    summary["criteria"] = {k: bool(v.get("pass")) for k, v in bet["criteria"].items()}
    if bjh:
        summary["bjh"] = {key: bjh.get(key) for key in (
            "branch", "bjh_cumulative_volume_cm3_g", "bjh_cumulative_area_m2_g",
            "average_pore_diameter_bjh_nm", "total_pore_volume_cm3_g")}
    note = dict(summary, schema="bet-analysis/1", chart_id=chart["id"])
    return [
        {"op": "set_chart_properties", "targets": [chart["id"]], "properties": {
            "characterization": {
                "fit_model": "BET %s, p/p0 %.4g–%.4g, C=%.4g, R²=%.5f" % (
                    "Rouquerol" if bet["range_mode"] == "rouquerol" else "手动范围",
                    bet["p_range_used"][0], bet["p_range_used"][1], bet["C"], bet["r2"]),
                "fit_source": "fitted_in_app"}}},
        {"op": "add_element", "element": {
            "type": "text", "name": "BET 面积", "text": text,
            "transform": _annotation_box(chart),
            "style": {"fontSizePt": 8, "fill": "#000000"}}},
        {"op": "note", "note": json.dumps(note, ensure_ascii=False, allow_nan=False)},
    ]


def eis_detect_convention(column_name, meta=None):
    """从仪器列元数据（quantity）或列名判定虚部约定；无法判定返回 None。"""
    quantity = str((meta or {}).get("quantity") or "").lower()
    if quantity in ("minus_z_imag", "-z_imag", "neg_z_imag"):
        return "-Z''"
    if quantity in ("z_imag", "im_z", "zimag"):
        return "Z''"
    text = (str(column_name or "").replace("″", "''").replace("′′", "''")
            .replace("−", "-").replace("–", "-").replace(" ", "").lower())
    imag = ("im(z)" in text or "z''" in text or "zimag" in text or "z_imag" in text
            or text.lstrip("-").startswith("im"))
    if not imag:
        return None
    return "-Z''" if text.startswith("-") else "Z''"


def _eis_column_meta(spec, name):
    info = ((spec.get("data") or {}).get("source_info") or {})
    for block in info.get("blocks") or []:
        for col in (block.get("columns") if isinstance(block, dict) else None) or []:
            if isinstance(col, dict) and col.get("name") == name:
                return col
    return None


def eis_initial_guess(parsed, f, zr, zi):
    """自动初值：R0=高频实轴截距，R1=低频弧直径估计，CPE n=0.9、Q=1e-5。"""
    order = sorted(range(len(f)), key=lambda i: -f[i])
    r0 = max(zr[order[0]], 1e-6)
    arc = max(zr[order[-1]] - r0, 2.0 * max(abs(v) for v in zi), 1e-3)
    w_min = 2 * math.pi * f[order[-1]]
    guess, r_count = {}, 0
    for e in parsed["elements"]:
        t, name = e["type"], e["name"]
        if t == "R":
            guess[name] = r0 if r_count == 0 else arc / r_count
            r_count += 1
        elif t == "C":
            guess[name] = 1e-5
        elif t == "L":
            guess[name] = 1e-7
        elif t == "CPE":
            guess[name + "_Q"], guess[name + "_n"] = 1e-5, 0.9
        elif t == "W":
            guess[name] = max(arc * 0.1 * math.sqrt(w_min), 1e-6)
        else:  # Wo / Ws
            guess[name + "_R"], guess[name + "_tau"] = arc, 1.0
    return guess


def eis_fit_arrays(f, z_real, im, im_convention, circuit, initial=None, bounds=None,
                   weighting="modulus"):
    """EIS 拟合纯计算；im 按 im_convention 解释（"-Z''" 时取负还原 Z''）。"""
    from fitting import eis as EIS
    if im_convention not in EIS_IM_CONVENTIONS:
        raise ValueError("im_convention 必须是 \"Z''\" 或 \"-Z''\"")
    if weighting not in EIS_WEIGHTINGS:
        raise ValueError("weighting 必须是 modulus / unit / proportional")
    if not isinstance(circuit, str) or not circuit.strip() or len(circuit) > 200:
        raise ValueError("circuit 必须是非空电路字符串")
    sign = -1.0 if im_convention == "-Z''" else 1.0
    f = [float(v) for v in f]
    zr = [float(v) for v in z_real]
    zi = [sign * float(v) for v in im]
    if not (len(f) == len(zr) == len(zi)) or len(f) < 4:
        raise ValueError("f/Z′/虚部长度必须一致且至少 4 点")
    parsed = EIS.parse_circuit(circuit)
    guess = eis_initial_guess(parsed, f, zr, zi)
    if initial is None:
        initial = guess
    elif isinstance(initial, dict):
        initial = dict(guess, **initial)
    if bounds is not None:
        if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
            raise ValueError("bounds 必须是 [lower, upper]")
        bounds = (bounds[0], bounds[1])
    result = EIS.fit_circuit(f, [complex(a, b) for a, b in zip(zr, zi)], circuit,
                             initial, bounds=bounds, weighting=weighting)
    result["initial"] = (initial if isinstance(initial, dict)
                         else dict(zip(parsed["param_names"], initial)))
    result["im_convention"] = im_convention
    result["Z_fit"]["minus_imag"] = [-v for v in result["Z_fit"]["imag"]]
    return result


def tool_figure_fit_eis(args):
    allowed = {"doc", "chart_id", "data", "f_column", "re_column", "im_column",
               "im_convention", "circuit", "initial", "bounds", "weighting", "approved"}
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise ToolError("EIS 拟合请求包含不支持的字段：%s" % "、".join(unknown))
    chart, spec = None, {}
    if args.get("chart_id"):
        doc, chart, spec, columns, rows = _analysis_chart(args, ("eis",), "EIS")
        mapping = spec.get("mapping") or {}
        re_column = args.get("re_column") or mapping.get("x")
        im_column = args.get("im_column") or mapping.get("y")
        f_column = args.get("f_column") or next(
            (c for c in (columns or []) if isinstance(c, str) and
             (c.lower().startswith("freq") or (_eis_column_meta(spec, c) or {}).get(
                 "quantity") in ("frequency", "freq"))), None)
    else:
        if args.get("approved") is True:
            raise ToolError("写入拟合结果时必须提供 chart_id")
        data = args.get("data")
        if not isinstance(data, dict):
            raise ToolError("必须提供 chart_id 或 data:{columns,rows}")
        columns, rows = data.get("columns"), data.get("rows")
        f_column, re_column, im_column = (args.get("f_column"), args.get("re_column"),
                                          args.get("im_column"))
    fi, ri, ii = _analysis_table(columns, rows, {
        "f_column": f_column, "re_column": re_column, "im_column": im_column}, 4)
    detected = eis_detect_convention(im_column, _eis_column_meta(spec, im_column))
    conv = args.get("im_convention")
    if conv is not None and conv not in EIS_IM_CONVENTIONS:
        raise ToolError("im_convention 必须是 \"Z''\" 或 \"-Z''\"")
    if conv is None and detected is None:
        raise ToolError("无法从列「%s」判定虚部符号约定；请显式提供 im_convention："
                        "\"Z''\"（原始虚部，容性为负）或 \"-Z''\"（取负后的虚部）" % im_column)
    if conv is not None and detected is not None and conv != detected:
        raise ToolError("im_convention=%s 与列「%s」标注的约定 %s 冲突；请核对数据列" % (
            conv, im_column, detected))
    conv = conv or detected
    used = []
    for index, row in enumerate(rows):
        if not isinstance(row, list) or len(row) <= max(fi, ri, ii):
            continue
        fv, rv, iv = _num(row[fi]), _num(row[ri]), _num(row[ii])
        if fv is not None and fv > 0 and rv is not None and iv is not None:
            used.append((index, fv, rv, iv))
    if len(used) < 4:
        raise ToolError("有效 EIS 数据点少于 4 个")
    try:
        result = eis_fit_arrays([u[1] for u in used], [u[2] for u in used],
                                [u[3] for u in used], conv, args.get("circuit"),
                                args.get("initial"), args.get("bounds"),
                                args.get("weighting", "modulus"))
    except (TypeError, ValueError, IndexError, KeyError) as exc:
        raise ToolError("EIS 拟合失败：%s" % exc) from exc
    result["inputs"] = {"f_column": f_column, "re_column": re_column, "im_column": im_column,
                        "im_convention": conv, "im_convention_detected": detected}
    import numpy as np
    from fitting import eis as EIS
    dense_f = np.geomspace(min(item[1] for item in used),
                           max(item[1] for item in used), 300)
    dense_z = EIS.impedance(result["circuit"], result["params"], dense_f)
    result["Z_fit_dense"] = {
        "frequency": dense_f.tolist(),
        "real": dense_z.real.tolist(),
        "minus_imag": (-dense_z.imag).tolist(),
    }
    payload = {"ok": True, "result": result}
    if args.get("approved") is True:
        if any(name in columns for name in EIS_FIT_COLUMNS):
            raise ToolError("图表已含 EIS 拟合列；请先撤销或删除旧拟合列")
        fit_re = {u[0]: v for u, v in zip(used, result["Z_fit"]["real"])}
        fit_mi = {u[0]: v for u, v in zip(used, result["Z_fit"]["minus_imag"])}
        merged_rows = [list(row) + [fit_re.get(i), fit_mi.get(i)]
                       for i, row in enumerate(rows)]
        for real, minus_imag in zip(result["Z_fit_dense"]["real"],
                                    result["Z_fit_dense"]["minus_imag"]):
            point = [None] * len(columns)
            point[ri] = real
            merged_rows.append(point + [real, minus_imag])
        merged = {"columns": list(columns) + list(EIS_FIT_COLUMNS),
                  "rows": merged_rows}
        ops = eis_writeback_ops(chart, merged, result)
        doc, applied = _apply_ops_with_history(doc, ops, "写入 EIS 拟合", "user")
        payload.update({"doc": doc, "applied": applied})
    return payload


def eis_writeback_ops(chart, merged, result):
    """EIS 写回：追加 Z′/−Z″ 拟合列 + characterization fit 曲线 + provenance 摘要。"""
    source_data = chart["chart"].get("data") or {}
    source_info = json.loads(json.dumps(source_data.get("source_info") or {},
                                        ensure_ascii=False, allow_nan=False))
    source_info.pop("value_fingerprint", None)
    source_ref = next((source_info[key] for key in
                       ("locator", "uri", "path", "ref", "id", "file_name")
                       if isinstance(source_info.get(key), str) and source_info[key]),
                      source_data.get("source_ref") or source_data.get("ref")
                      or ("eis-fit:" + chart["id"]))
    raw_sha = next((v for v in (source_data.get("raw_source_sha256"),
                                (source_data.get("source_info") or {}).get("sha256"))
                    if isinstance(v, str) and re.fullmatch(r"(sha256:)?[0-9a-fA-F]{64}", v)), None)
    params = ", ".join("%s=%.4g" % (k, v) for k, v in result["params"].items())
    note = {"schema": "eis-fit/1", "chart_id": chart["id"],
            "circuit": result["circuit"], "weighting": result["weighting"],
            "params": result["params"], "std_errors": result["std_errors"],
            "chi2": result["chi2"], "reduced_chi2": result["reduced_chi2"],
            "active_bounds": result["convergence"]["active_bounds"],
            "im_convention": result["im_convention"],
            "engine_version": result["engine_version"]}
    return [
        {"op": "set_chart_data", "targets": [chart["id"]], "data": merged, "approved": True,
         "source_ref": source_ref, "version": "eis-fit/1",
         # 只有带真实 raw 文件 SHA（仪器导入）时才延续 source_info；否则旧来源进 data_history
         **({"raw_source_sha256": raw_sha, "source_info": source_info or None}
            if raw_sha else {})},
        {"op": "set_chart_properties", "targets": [chart["id"]], "properties": {
            "characterization": {
                "fit_model": "EIS %s (%s)" % (result["circuit"], params),
                "fit_source": "fitted_in_app",
                "curves": [{"role": "fit", "column": EIS_FIT_COLUMNS[1],
                            "label": "拟合 " + result["circuit"]}]}}},
        {"op": "note", "note": json.dumps(note, ensure_ascii=False, allow_nan=False)},
    ]


def _validate_spreadsheet_file_name(file_name):
    if not isinstance(file_name, str) or not file_name.strip():
        raise ToolError("工作簿 file_name 必须是非空文件名")
    file_name = file_name.strip()
    if (len(file_name) > 255 or file_name in (".", "..")
            or "/" in file_name or "\\" in file_name
            or any(ord(char) < 32 for char in file_name)):
        raise ToolError("工作簿 file_name 只能是不含路径与控制字符的文件名")
    if Path(file_name).suffix.lower() not in SPREADSHEET_EXTENSIONS:
        raise ToolError("工作簿仅支持 .xlsx / .xlsm / .xls 文件")
    return file_name


def _validate_spreadsheet_base64(value, field_name="xlsx_base64"):
    if not isinstance(value, str) or not value:
        raise ToolError("%s 必须是非空 Base64 字符串" % field_name)
    payload = value
    if value.lower().startswith("data:"):
        header, separator, payload = value.partition(",")
        parts = header.split(";")
        if not separator or len(parts) != 2 or parts[1].lower() != "base64":
            raise ToolError("%s data URL 格式无效，必须使用 ;base64," % field_name)
        mime = parts[0][5:].lower()
        if mime not in SPREADSHEET_MIME_TYPES:
            raise ToolError("%s data URL 的 MIME 不是受支持的 Excel 工作簿类型" % field_name)
    max_chars = 4 * ((MAX_SPREADSHEET_BYTES + 2) // 3)
    if len(payload) > max_chars:
        raise ToolError("工作簿过大：解码后不得超过 %d 字节" % MAX_SPREADSHEET_BYTES)
    try:
        raw = base64.b64decode(payload.encode("ascii"), validate=True)
    except (UnicodeEncodeError, ValueError) as exc:
        raise ToolError("%s 不是合法的 Base64 工作簿数据" % field_name) from exc
    if not raw:
        raise ToolError("%s 解码后为空" % field_name)
    if len(raw) > MAX_SPREADSHEET_BYTES:
        raise ToolError("工作簿过大：解码后不得超过 %d 字节" % MAX_SPREADSHEET_BYTES)
    return payload


def _sheet_argument(source):
    sheet_name = source.get("sheet_name")
    sheet = source.get("sheet")
    if (sheet_name is not None and sheet is not None
            and sheet_name != sheet):
        raise ToolError("sheet_name 与 sheet 指向不同工作表；请只保留一个选择")
    return sheet_name if sheet_name is not None else sheet


def _open_spreadsheet_source(path=None, data_base64=None, file_name=None,
                             sheet=None, header_row=None, *, require_visible=False):
    if (path is None) == (data_base64 is None):
        raise ToolError("工作簿必须且只能提供 path 或 Base64 内容之一")
    reader = _spreadsheet_module()
    if not callable(getattr(reader, "open_spreadsheet", None)):
        raise ToolError("py/spreadsheet.py 不可用，无法导入 Excel 工作簿")
    if path is not None:
        path = _resolve_data_path(path)
        if Path(path).suffix.lower() not in SPREADSHEET_EXTENSIONS:
            raise ToolError("该路径不是受支持的 Excel 工作簿（.xlsx/.xlsm/.xls）")
        try:
            size = os.path.getsize(path)
        except OSError as exc:
            raise ToolError("无法读取工作簿大小：%s" % exc) from exc
        if size <= 0 or size > MAX_SPREADSHEET_BYTES:
            raise ToolError("工作簿必须非空且不得超过 %d 字节" % MAX_SPREADSHEET_BYTES)
        source = dict(path=path)
    else:
        file_name = _validate_spreadsheet_file_name(file_name or "workbook.xlsx")
        payload = _validate_spreadsheet_base64(data_base64)
        source = dict(data_base64=payload, file_name=file_name)
    # Every accepted workbook needs the bridge for stats or value provenance.
    # Do not start it for initialize, tools/list or invalid source arguments.
    _get_bridge().start_if_idle()
    if require_visible:
        source["require_visible"] = True
    result = reader.open_spreadsheet(**source, sheet=sheet, header_row=header_row)
    if not isinstance(result, dict):
        raise ToolError("工作簿解析结果格式异常：应为对象")
    data = result.get("data")
    if (not isinstance(data, dict) or not isinstance(data.get("columns"), list)
            or not isinstance(data.get("rows"), list)):
        raise ToolError("工作簿解析结果缺少有效的 data:{columns,rows}")
    for key, expected_type in (("sheets", list), ("notices", list), ("source_info", dict)):
        if not isinstance(result.get(key), expected_type):
            raise ToolError("工作簿解析结果缺少有效的 %s" % key)
    if "sheet_name" not in result or "header_row" not in result:
        raise ToolError("工作簿解析结果缺少 sheet_name/header_row")
    try:
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ToolError("工作簿包含不能安全编码为 JSON 的单元格：%s" % exc) from exc
    return result


def _capability_recommendations(stats, include_unsupported=False):
    if not isinstance(include_unsupported, bool):
        raise ToolError("include_unsupported 必须是布尔值")
    recommended = bcall("presets.recommend", column_stats=stats)
    if isinstance(recommended, dict):
        recommended = recommended.get("recommended", [])
    raw_templates = (_PRESETS_RAW.get("templates") or {}).get("templates", [])
    by_id = {tpl.get("id"): tpl for tpl in raw_templates}
    visible = []
    for rec in recommended if isinstance(recommended, list) else []:
        if not isinstance(rec, dict):
            continue
        item = by_id.get(rec.get("template_id"))
        if item is None:
            continue
        template = _template_with_capability(item)
        if not include_unsupported and not template["can_apply"]:
            continue
        decorated = dict(rec)
        decorated["capability"] = template["capability"]
        decorated["can_apply"] = template["can_apply"]
        decorated["auto_generate"] = template["auto_generate"]
        decorated["capability_note"] = template["capability_note"]
        visible.append(decorated)
    return visible


def _spreadsheet_preview(path=None, data_base64=None, file_name=None,
                         sheet=None, header_row=None, include_unsupported=False):
    workbook = _open_spreadsheet_source(
        path=path, data_base64=data_base64, file_name=file_name,
        sheet=sheet, header_row=header_row)
    data = workbook["data"]
    preview = bcall("data.workbook_preview", data=data)
    stats = preview["stats"]
    notices = workbook.get("notices") or []
    return {
        "ok": True,
        "data": data,
        "columns": data.get("columns", []),
        "stats": stats,
        "recommended": _capability_recommendations(stats, include_unsupported),
        "sheets": workbook.get("sheets") or [],
        "sheet_name": workbook.get("sheet_name"),
        "header_row": workbook.get("header_row"),
        "notices": notices,
        "warnings": notices,
        "source_info": _workbook_source_info(workbook, path, preview_hash=preview["sha256"]),
    }


def _json_deep_equal(left, right):
    if isinstance(left, (int, float)) and not isinstance(left, bool) \
            and isinstance(right, (int, float)) and not isinstance(right, bool):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _json_deep_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _json_deep_equal(left[key], right[key]) for key in left)
    return type(left) is type(right) and left == right


def _table_value_sha256(data, *, preview_hash=None):
    """Compare stored numbers as rendered by the JS core. Raw file hashes are separate."""
    rows = data.get("rows") or []
    # Never erase a difference introduced by converting an unsafe integer to JS Number.
    if any(type(v) is int and abs(v) > 9007199254740991 for row in rows for v in row):
        return _legacy_table_sha256(data)
    if preview_hash is not None:
        return preview_hash
    return bcall("data.table_fingerprint", columns=data.get("columns"), rows=rows)


def _legacy_table_sha256(data):
    values = {"columns": data.get("columns"), "rows": data.get("rows")}
    canonical = json.dumps(values, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _text_source_info(data, kind, raw, path=None):
    is_file = path is not None
    source = {
        "kind": kind,
        "format": kind,
        "locator": str(Path(path).resolve()) if is_file else "provided_%s_text" % kind,
        "locator_kind": "local_path" if is_file else "provided_text_not_a_file",
        "file_name": Path(path).name if is_file else None,
        "input_mode": "local_file_bytes" if is_file else "provided_text_utf8_bytes",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "version": None,
        "content_version": None,
        "verification_status": "input_bytes_hashed_unverified_origin",
        "source_identity": "provided_%s_input_not_publication_verification" % kind,
        "read_only": True,
        "value_fingerprint": {
            "algorithm": "canonical_columns_rows_json_sha256",
            "sha256": _table_value_sha256(data),
            "columns": list(data.get("columns") or []),
            "row_count": len(data.get("rows") or []),
        },
    }
    source["content_version"] = "sha256:" + source["sha256"]
    return source


def _workbook_origin(workbook, path):
    source = json.loads(json.dumps(workbook.get("source_info") or {}, ensure_ascii=False))
    source.update({
        "kind": "workbook",
        "locator": str(Path(path).resolve()) if path is not None else source.get("file_name"),
        "locator_kind": "local_path" if path is not None else "provided_base64_bytes",
        "input_mode": "local_file_bytes" if path is not None else "provided_base64_bytes",
        "source_identity": "provided_workbook_not_publication_verification",
        "verification_status": "input_bytes_hashed_unverified_origin",
    })
    source.setdefault("version", None)
    if source.get("sha256"):
        source["content_version"] = "sha256:" + source["sha256"]
    return source


def _workbook_source_info(workbook, path=None, data_base64=None, *, preview_hash=None):
    source = _workbook_origin(workbook, path)
    source["value_fingerprint"] = {
        "algorithm": "canonical_columns_rows_json_sha256",
        "sha256": _table_value_sha256(workbook["data"], preview_hash=preview_hash),
        "columns": list(workbook["data"].get("columns") or []),
        "row_count": len(workbook["data"].get("rows") or []),
    }
    return source


def _parse_data_source_with_info(source, where="data", *, pair_field=None):
    """Parse one explicit source without changing its table shape or rows."""
    if not isinstance(source, dict):
        raise ToolError("%s 必须是对象（csv/json/inline/path/xlsx_base64 五选一）" % where)
    present = [key for key in ("csv", "json", "inline", "path", "xlsx_base64")
               if source.get(key) is not None]
    if len(present) > 1:
        raise ToolError("%s 同时提供多个数据源（%s）；必须且只能选择一个"
                        % (where, "、".join(present)))
    if "csv" in source and source["csv"] is not None:
        text = str(source["csv"])
        data = bcall("data.parse_csv", text=text)
        return data, _text_source_info(data, "csv", text.encode("utf-8"))
    if "json" in source and source["json"] is not None:
        text = str(source["json"])
        data = bcall("data.parse_json", text=text)
        return data, _text_source_info(data, "json", text.encode("utf-8"))
    if "inline" in source and source["inline"] is not None:
        inline = source["inline"]
        if not isinstance(inline, dict) or "columns" not in inline or "rows" not in inline:
            raise ToolError("inline 数据必须是 {columns:[...], rows:[[...]]} 结构")
        info = inline.get("source_info")
        if isinstance(info, dict):
            info = json.loads(json.dumps(info, ensure_ascii=False, allow_nan=False))
        else:
            info = {
                "kind": "inline",
                "locator": inline.get("source_ref") or inline.get("ref"),
                "version": inline.get("version"),
                "verification_status": "inline_values_unverified",
                "source_identity": "provided_inline_values_not_file_verification",
            }
        if info.get("kind") == "workbook" and "value_fingerprint" in info:
            # Keep the original import digest even if a caller edited a
            # detached preview. Lineage will flag it and suppress sheet rows.
            return inline, info
        info["value_fingerprint"] = {
            "algorithm": "canonical_columns_rows_json_sha256",
            "sha256": _table_value_sha256(inline),
            "columns": list(inline.get("columns") or []),
            "row_count": len(inline.get("rows") or []),
        }
        return inline, info
    if present and present[0] == "path" \
            and Path(str(source["path"])).suffix.lower() not in SPREADSHEET_EXTENSIONS:
        path = _resolve_data_path(source["path"])
        if Path(path).suffix.lower() not in (".csv", ".json", ".tsv", ".txt"):
            raise ToolError("文本数据路径只允许显式 .csv/.json/.tsv/.txt 文件；不按路径引用读取其他文件")
        with open(path, "rb") as stream:
            pair_text = pair_field and path.lower().endswith((".csv", ".tsv", ".txt"))
            raw = stream.read(20 * 1024**2 + 1) if pair_text or path.lower().endswith(".txt") else stream.read()
        if pair_text:
            from pair_data import parse_pair_text
            return parse_pair_text(sys.modules[__name__], raw, Path(path).name, pair_field, path)
        if path.lower().endswith(".txt"):
            from spectrum_text import spectrum
            try:
                data, headers = spectrum(raw)
            except ValueError as exc:
                raise ToolError(str(exc)) from exc
            info = _text_source_info(data, "txt", raw, path=path)
            info.update(headers=headers, reader="spectrum_text", line_order="input")
            return data, info
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        kind = "json" if path.lower().endswith(".json") else "csv"
        data = bcall("data.parse_csv", text=text) if kind == "csv" \
            else bcall("data.parse_json", text=text)
        return data, _text_source_info(data, kind, raw, path=path)
    if present and present[0] in ("path", "xlsx_base64"):
        workbook = _open_spreadsheet_source(
            path=source.get("path"), data_base64=source.get("xlsx_base64"),
            file_name=source.get("file_name"), sheet=_sheet_argument(source),
            header_row=source.get("header_row"), require_visible=bool(pair_field))
        return workbook["data"], _workbook_source_info(
            workbook, path=source.get("path"), data_base64=source.get("xlsx_base64"))
    raise ToolError("%s 必须提供 csv、json、inline、path 或 xlsx_base64 之一" % where)


def _parse_data_source(source, where="data"):
    return _parse_data_source_with_info(source, where)[0]


def _attach_source_to_elements(elements, source_info):
    if not isinstance(source_info, dict):
        return
    for element in elements:
        if not isinstance(element, dict) or element.get("type") != "chart":
            continue
        chart = element.get("chart")
        if not isinstance(chart, dict) or not isinstance(chart.get("data"), dict):
            continue
        stored = json.loads(json.dumps(source_info, ensure_ascii=False, allow_nan=False))
        chart["data"]["source_info"] = stored
        if stored.get("locator"):
            chart["data"]["source_ref"] = stored["locator"]
            chart["data"]["ref"] = stored["locator"]
        if stored.get("version") is not None:
            chart["data"]["version"] = str(stored["version"])


def tool_figure_open_data(a):
    present = [key for key in ("csv", "json", "path", "xlsx_base64")
               if a.get(key) is not None]
    if len(present) > 1:
        raise ToolError("同时提供多个数据源（%s）；必须且只能选择 csv/json/path/xlsx_base64 之一"
                        % "、".join(present))
    if a.get("xlsx_base64") is not None:
        return _spreadsheet_preview(
            data_base64=a.get("xlsx_base64"), file_name=a.get("file_name"),
            sheet=_sheet_argument(a), header_row=a.get("header_row"),
            include_unsupported=a.get("include_unsupported", False))
    if a.get("csv") is not None:
        text, kind = str(a["csv"]), "csv"
    elif a.get("json") is not None:
        text, kind = str(a["json"]), "json"
    elif a.get("path"):
        path = _resolve_data_path(a["path"])
        if Path(path).suffix.lower() in SPREADSHEET_EXTENSIONS:
            return _spreadsheet_preview(
                path=path, sheet=_sheet_argument(a), header_row=a.get("header_row"),
                include_unsupported=a.get("include_unsupported", False))
        if Path(path).suffix.lower() not in (".csv", ".json", ".tsv", ".txt"):
            raise ToolError("文本数据路径只允许显式 .csv/.json/.tsv/.txt 文件；不按路径引用读取其他文件")
        if path.lower().endswith(".txt"):
            data, info = _parse_data_source_with_info({"path": path})
            stats = bcall("data.column_stats", data=data)
            return {"ok": True, "columns": data["columns"], "stats": stats, "source_info": info,
                    "recommended": _capability_recommendations(stats, a.get("include_unsupported", False))}
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
        kind = "json" if path.lower().endswith(".json") else "csv"
    else:
        raise ToolError("必须提供 csv、json、path 或 xlsx_base64 之一")
    parsed = bcall("data.parse_csv", text=text) if kind == "csv" else bcall("data.parse_json", text=text)
    stats = bcall("data.column_stats", data=parsed)
    return {"ok": True, "columns": parsed.get("columns", []), "stats": stats,
            "recommended": _capability_recommendations(
                stats, a.get("include_unsupported", False))}


def _chart_slot_binding(doc, elements, args):
    scene_id = args.get("scene_id")
    node_id = args.get("node_id")
    for name, value in (("scene_id", scene_id), ("node_id", node_id)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ToolError("%s 必须是非空字符串" % name)
    slots = bcall("diagram.chart_slots", doc=doc, scene_id=scene_id)
    if not isinstance(slots, list):
        raise ToolError("chart slot 查询返回格式异常，未修改文档")
    candidates = [slot for slot in slots if node_id is None or slot.get("node_id") == node_id]
    if not candidates:
        if scene_id is not None or node_id is not None:
            available = ["%s/%s" % (slot.get("scene_id"), slot.get("node_id")) for slot in slots]
            raise ToolError("CHART_SLOT_NOT_FOUND: 找不到 scene_id=%r node_id=%r；已声明 slot=%s"
                            % (scene_id, node_id, available))
        return elements, None, None
    if len(candidates) != 1:
        choices = [{"scene_id": slot.get("scene_id"), "node_id": slot.get("node_id")}
                   for slot in candidates]
        raise ToolError("CHART_SLOT_AMBIGUOUS: 多个显式数据 slot；必须同时提供 scene_id 与 node_id；可选=%s"
                        % json.dumps(choices, ensure_ascii=False))
    slot = candidates[0]
    if args.get("transform") is not None:
        raise ToolError("CHART_SLOT_TRANSFORM_CONFLICT: 绑定 slot 时使用其真实 bbox，请省略 transform")
    charts = [el for el in elements if isinstance(el, dict) and el.get("type") == "chart"]
    if len(charts) != 1:
        raise ToolError("CHART_SLOT_SINGLE_CHART_REQUIRED: 一个 slot 只接受模板/生成链产生的单个 chart；"
                        "只提取真实 chart，不提交其默认大 panel、标题或多面板覆盖")
    chart = charts[0].get("chart")
    if not isinstance(chart, dict) or not chart.get("chartType"):
        raise ToolError("CHART_SLOT_DATA_REQUIRED: 空白复合 layout 不能冒充已填数据 slot，请提供有真实 chartType 的数据图")
    generated_ids = slot.get("generated_chart_ids") or []
    if len(generated_ids) > 1:
        raise ToolError("CHART_SLOT_CONFLICT: 同 slot 存在多个 plugin-owned chart，未删除任何用户内容：%s"
                        % generated_ids)
    old_id = generated_ids[0] if generated_ids else None
    stable_id = old_id or "diagram-%s:slot:%s:chart" % (slot["scene_id"], slot["node_id"])
    occupied = {el.get("id") for el in doc.get("elements") or [] if isinstance(el, dict)}
    if stable_id in occupied and stable_id != old_id:
        raise ToolError("ELEMENT_ID_CONFLICT: slot 稳定 chart id 已被其他内容占用：%s" % stable_id)
    bound = charts[0]
    bound["id"] = stable_id
    bound["parent_id"] = slot["parent_id"]
    bound["transform"] = json.loads(json.dumps(slot["transform"]))
    bound["z"] = max([el.get("z", 0) for el in doc.get("elements") or []
                      if isinstance(el, dict) and isinstance(el.get("z", 0), (int, float))] or [0]) + 1
    bound["diagram_id"] = slot["scene_id"]
    bound["diagramId"] = slot["scene_id"]
    bound["diagramNodeId"] = slot["node_id"]
    bound["diagram_part"] = "slot_chart"
    bound["diagram_slot_id"] = slot["node_id"]
    bound["slot_generated_chart"] = True
    bound["semantic_node"] = {"id": slot["node_id"]}
    bound["source_claim"] = "user_provided_unverified"
    bound["intentional_overlap"] = {"element_id": slot["slot_element_id"], "declared": True,
                                   "reason": "chart contained by explicit declared data slot"}
    binding = {"scene_id": slot["scene_id"], "node_id": slot["node_id"],
               "slot_element_id": slot["slot_element_id"], "chart_element_id": stable_id,
               "coordinate_space": "element-mm", "transform": bound["transform"],
               "replaces_owned_chart_id": old_id, "user_content_preserved": True}
    return [bound], ({"delete_chart_id": old_id} if old_id else {}), binding


def _layout_audit_result(doc):
    result = bcall("diagram.audit", doc=doc)
    if not isinstance(result, dict) or not isinstance(result.get("warnings"), list):
        raise ToolError("diagram.audit 返回格式异常")
    return result


def tool_figure_xrd_analyze(a):
    import xml.etree.ElementTree as ET
    from xrd import analyze
    allowed = {
        "mode", "table", "patterns", "reference_peaks",
        "svg", "svg_path", "repairs", "out_path", "root", "ylabel",
    }
    if set(a) - allowed:
        raise ToolError("未知 XRD 分析参数：%s" % ", ".join(sorted(set(a) - allowed)))
    try:
        return {"ok": True, "result": analyze(**a)}
    except (TypeError, ValueError, ET.ParseError, OSError) as exc:
        raise ToolError(str(exc)) from exc


def tool_figure_battery_analyze(a):
    from battery import analyze
    allowed = {"table", "column_roles", "units", "active_mass_mg", "selected_cycles", "dq_dv"}
    if set(a) - allowed:
        raise ToolError("未知电池分析参数：%s" % ", ".join(sorted(set(a) - allowed)))
    try:
        return {"ok": True, "result": analyze(**a)}
    except (TypeError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


def tool_figure_ms_analyze(a):
    import ms
    name, body = a.get("route"), a.get("body")
    ms.discover()
    if not isinstance(name, str) or name not in ms.ROUTES:
        raise ToolError("未找到已注册 MS 接口：%s" % name)
    if not isinstance(body, dict):
        raise ToolError("MS body 必须是对象")
    try:
        return {"ok": True, "result": ms.dispatch(name, body, {"data_dir": FIGPATHS.data_dir()})}
    except (ValueError, LookupError, TypeError) as exc:
        raise ToolError("MS 分析失败：%s" % exc) from exc


def tool_figure_ms_figure(a):
    from ms import composition
    doc = _require_doc(a)
    template_id = a.get("template_id")
    if template_id not in ("tpl-gcms-tic-overlay", "tpl-ms-stick", "tpl-gcms-class-composition"):
        raise ToolError("MS 图表只支持三种已注册 MS 模板")
    if ("data" in a) == ("result" in a):
        raise ToolError("须且只能提供 data 或 result")
    p = a.get("parameters", {})
    if not isinstance(p, dict):
        raise ToolError("MS 图表 parameters 必须是对象")
    allowed = {"language", "label_map", "figure_notes", "journal_id", "allow_preview", "title", "x_label", "y_label"} | (
               {"offset_fraction", "peak_labels", "numbered_labels", "normalization_note", "x_range"} if template_id == "tpl-gcms-tic-overlay" else
               {"top_n", "mirror_query_peaks", "nominal_mass", "library_name", "library_score", "normalization_note", "x_range", "peak_labels",
                "run_label", "rt_min", "background_window", "query_name", "library_record_id", "score_scale"} if template_id == "tpl-ms-stick" else
               {"merge_below_pct", "horizontal", "value_label_min_pct"})
    if set(p) - allowed:
        raise ToolError("当前 MS 模板不支持参数：%s" % "、".join(sorted(set(p) - allowed)))
    p = {"language": "en", **p}
    if p["language"] not in ("en", "zh"):
        raise ToolError("language 必须是 en 或 zh")
    if not isinstance(p.get("label_map", {}), dict) or any(
            not isinstance(k, str) or not isinstance(v, str) or not v.strip()
            for k, v in p.get("label_map", {}).items()):
        raise ToolError("label_map 必须是 category → 非空英文标签的对象")
    if not isinstance(p.get("figure_notes", []), list) or any(not isinstance(v, str) for v in p.get("figure_notes", [])):
        raise ToolError("figure_notes 必须是字符串数组")
    for key in ("horizontal", "numbered_labels", "nominal_mass", "allow_preview"):
        if key in p and not isinstance(p[key], bool):
            raise ToolError(key + " 必须是布尔值")
    if "x_range" in p and (not isinstance(p["x_range"], list) or len(p["x_range"]) != 2 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in p["x_range"]) or
            not 0 <= p["x_range"][0] < p["x_range"][1]):
        raise ToolError("x_range 必须是非负递增 [min,max]")
    if "peak_labels" in p and (not isinstance(p["peak_labels"], list) or any(
            not isinstance(v, dict) or isinstance(v.get("x"), bool) or not isinstance(v.get("x"), (int, float)) or
            not math.isfinite(v["x"]) or v["x"] < 0 or not isinstance(v.get("label"), str) or not v["label"].strip() or
            ("down" in v and not isinstance(v["down"], bool)) for v in p["peak_labels"])):
        raise ToolError("peak_labels 必须是 [{x:非负有限数值,label:非空字符串,down:可选布尔值}]")
    if "value_label_min_pct" in p and (isinstance(p["value_label_min_pct"], bool) or
            not isinstance(p["value_label_min_pct"], (int, float)) or not math.isfinite(p["value_label_min_pct"]) or
            not 0 <= p["value_label_min_pct"] <= 100):
        raise ToolError("value_label_min_pct 必须是 0–100 的有限数值")
    if "normalization_note" in p and not isinstance(p["normalization_note"], (str, bool)):
        raise ToolError("normalization_note 必须是字符串或布尔值")
    for key in ("journal_id", "library_name", "title", "x_label", "y_label", "run_label", "background_window", "query_name", "library_record_id", "score_scale"):
        if key in p and not isinstance(p[key], str):
            raise ToolError(key + " 必须是字符串")
    if "library_score" in p and (isinstance(p["library_score"], bool) or not isinstance(p["library_score"], (int, float)) or not math.isfinite(p["library_score"])):
        raise ToolError("library_score 必须是有限数值（保留调用方量表）")
    if "rt_min" in p and (isinstance(p["rt_min"], bool) or not isinstance(p["rt_min"], (int, float)) or not math.isfinite(p["rt_min"]) or p["rt_min"] < 0):
        raise ToolError("rt_min 必须是非负有限数值")
    journal_id = p.get("journal_id") or doc.get("canvas", {}).get("journal_preset_id") or "nature-single"
    journal = _journal_preset(journal_id)
    if not journal:
        raise ToolError("未找到期刊预设：" + journal_id)
    result = a.get("result", {})
    if not isinstance(result, dict) or result.get("requires_confirmation"):
        raise ToolError("请提供已确认的 MS 分析结果")
    resolution_messages = []
    preview_used = False
    source_warnings = []

    def collect_warnings(source):
        source_warnings.extend(source.get("warnings", []))
        for key in ("summary", "source_summary", "spectrum", "match", "library"):
            if isinstance(source.get(key), dict):
                collect_warnings(source[key])
        for step in source.get("steps", {}).values():
            if isinstance(step, dict):
                collect_warnings(step)
        for trace in source.get("traces", []):
            collect_warnings(trace)

    def full_resolution(source, route):
        nonlocal preview_used
        chart = source.get("chart", {})
        if not (source.get("decimated") or source.get("omitted_points", 0) or chart.get("decimated") or chart.get("omitted_points", 0)):
            return source
        if p.get("allow_preview") is True:
            preview_used = True
            resolution_messages.append("PREVIEW：显式允许降采样色谱/截断质谱；不适合完整分辨率报告")
            return source
        import ms
        from ms import chromatography as gc
        source_p = source.get("summary", {}).get("parameters", {})
        request_keys = ("sha256", "peak_id", "rt_min") if route == "gcms/spectrum" else ("sha256",)
        request = {k: v for k, v in source_p.get("request", {}).items() if k in request_keys}
        sha = source.get("sha256") or request.get("sha256")
        suggestion = "请用 figure_ms_analyze 重新请求 %s，parameters.max_points=10000；或显式 parameters.allow_preview=true（图注标为预览）" % route
        if not sha:
            raise ToolError("拒绝降采样/截断 MS 结果；" + suggestion)
        request["sha256"] = sha
        request["confirmed"] = True
        if route == "gcms/spectrum" and not any(k in request for k in ("peak_id", "rt_min")):
            if "rt_min" not in source:
                raise ToolError("缺少质谱提取位置；" + suggestion)
            request["rt_min"] = source["rt_min"]
        request["template"] = source.get("summary", {}).get("template", "gcms-product-screen")
        request["parameters"] = {k: v for k, v in source_p.items() if k in gc.TEMPLATES.get(request["template"], {})}
        # The summary's resolved bin is evidence, not an explicit user override.
        if route == "gcms/spectrum" and source_p.get("spectrum_bin_source") == "query_mode":
            request["parameters"].pop("spectrum_bin_da", None)
        total_needed = max(
            10000,
            int(chart.get("total_scans") or 0),
            int((source.get("summary", {}).get("counts") or {}).get("spectrum_points") or 0),
        )
        req_max = min(100000, total_needed)
        request["parameters"]["max_points"] = req_max
        try:
            full = ms.dispatch(route, request, {"data_dir": FIGPATHS.data_dir()})
        except (ValueError, LookupError, TypeError) as exc:
            raise ToolError("无法重取完整分辨率 MS 数据：%s；%s" % (exc, suggestion)) from exc
        if full.get("omitted_points", 0) or full.get("decimated") or full.get("chart", {}).get("decimated"):
            raise ToolError("完整数据超过当前接口点数上限；" + suggestion)
        resolution_messages.append("已从 SHA-256 %s 重新请求完整分辨率 %s（max_points=%d）" % (sha, route, req_max))
        return {**source, **full}

    if template_id == "tpl-gcms-tic-overlay":
        result = ({**result, "traces": [full_resolution(t, "gcms/chromatogram") for t in result["traces"]]}
                  if "traces" in result else full_resolution(result, "gcms/chromatogram"))
    elif template_id == "tpl-ms-stick":
        if result.get("match") and result.get("spectrum", {}).get("omitted_points", 0) and not p.get("allow_preview"):
            raise ToolError("联动谱库分数来自截断查询谱；请用原 SHA-256 重请求 link/gcms-library，parameters.max_points=10000 后重新匹配；或显式 parameters.allow_preview=true")
        result = ({**result, "spectrum": full_resolution(result["spectrum"], "gcms/spectrum")}
                  if "spectrum" in result else full_resolution(result, "gcms/spectrum"))
    if "data" in a:
        supplied = a["data"]
        flags = [supplied, supplied.get("source_info", {})] if isinstance(supplied, dict) else []
        if any(f.get("decimated") or f.get("omitted_points", 0) for f in flags):
            if not p.get("allow_preview"):
                raise ToolError("拒绝降采样/截断 MS 显式表格；请从原 SHA-256 用 figure_ms_analyze 重新请求完整分辨率 result，或显式 parameters.allow_preview=true")
            preview_used = True
            resolution_messages.append("PREVIEW：显式表格标记为降采样/截断")
    if not isinstance(result.get("figure_notes", []), list) or any(not isinstance(v, str) for v in result.get("figure_notes", [])):
        raise ToolError("result.figure_notes 必须是字符串数组")
    if result.get("report_rule") is not None and not isinstance(result["report_rule"], dict):
        raise ToolError("result.report_rule 必须是对象")
    if template_id == "tpl-gcms-class-composition":
        source_params = (result.get("summary") or {}).get("parameters") or {}
        if "merge_below_pct" not in p:
            default_merge = source_params.get("merge_below_pct")
            if default_merge is None and source_params.get("basis") != "area":
                default_merge = 2
            p = {**p, "merge_below_pct": default_merge}
        try:
            composition.parameters({"basis": source_params.get("basis", "area_pct_computed"),
                                    "merge_below_pct": p["merge_below_pct"]})
            if "categories" in result and "table" in result and "totals" in result:
                result = composition.present(result, p["merge_below_pct"])
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
    data = a.get("data")
    if data is None:
        if template_id == "tpl-ms-stick":
            source = result.get("spectrum", result)
            rows = source.get("query_peaks")
            if rows is None and "mz" in source and "intensity" in source:
                if len(source["mz"]) != len(source["intensity"]):
                    raise ToolError("mz/intensity 长度必须一致")
                rows = list(map(list, zip(source["mz"], source["intensity"])))
            if rows is None and isinstance(source.get("peaks"), list):
                rows = []
                for r in source["peaks"]:
                    if not isinstance(r, dict) or "mz" not in r:
                        raise ToolError("MS peaks 元素必须包含 mz 与强度字段")
                    if "intensity" in r:
                        y_val = r["intensity"]
                    elif "relative_intensity" in r:
                        rel = r["relative_intensity"]
                        y_val = rel * 100.0 if isinstance(rel, (int, float)) and not isinstance(rel, bool) else rel
                    else:
                        raise ToolError("MS peaks 元素必须包含 intensity 或 relative_intensity")
                    rows.append([r["mz"], y_val])
            data = {"columns": ["m/z", "Relative abundance (%)"], "rows": rows}
        elif template_id == "tpl-gcms-class-composition":
            totals = result.get("totals", {})
            rows = [[str(x), value, category] for x, category, value in result.get("chart_rows", [])]
            basis = result.get("summary", {}).get("parameters", {}).get("basis")
            data = {"columns": ["Condition", "Peak area (a.u.)" if basis == "area" else "Peak area (%)", "Category"], "rows": rows}
        else:
            traces = result.get("traces", [result])
            rows = []
            for trace in traces:
                chart = trace.get("chart", {})
                columns = chart.get("columns", [])
                if "rt_min" not in columns or "raw" not in columns:
                    raise ToolError("TIC trace.chart 需要 rt_min、raw 列")
                rows.extend([[r[columns.index("rt_min")], r[columns.index("raw")], trace.get("run_label", "TIC")]
                             for r in chart.get("rows", [])])
            data = {"columns": ["Retention time (min)", "Intensity (a.u.)", "Run"], "rows": rows}
    if not isinstance(data, dict) or not isinstance(data.get("columns"), list) or not isinstance(data.get("rows"), list) or not data["rows"]:
        raise ToolError("MS data 需要非空 {columns,rows}")
    data = json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False))
    needed = 2 if template_id == "tpl-ms-stick" else 3
    if len(data["columns"]) != needed or any(not isinstance(r, list) or len(r) != needed for r in data["rows"]):
        raise ToolError("MS 显式表格列顺序必须是 x、y、group（杆谱仅 x、y）")
    for row in data["rows"]:
        indices = (0, 1) if template_id != "tpl-gcms-class-composition" else (1,)
        if any(isinstance(row[i], bool) or not isinstance(row[i], (int, float)) or not math.isfinite(row[i]) or row[i] < 0 for i in indices):
            raise ToolError("MS 质量/时间与强度必须是非负有限数值")
    explicit_merged = []
    if template_id == "tpl-gcms-class-composition" and a.get("data") is not None:
        source_params = (result.get("summary") or {}).get("parameters") or {}
        try:
            data["rows"], explicit_merged = composition.present_rows(
                data["rows"], p["merge_below_pct"],
                source_params.get("unassigned_label", "未归类"))
        except (TypeError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
    meta = {**p, "template_id": template_id, "top_n": p.get("top_n", 6),
            "figure_notes": list(result.get("figure_notes_en" if p["language"] == "en" and "figure_notes_en" in result else "figure_notes", [])) + p.get("figure_notes", []),
            "report_rule": result.get("report_rule")}
    if template_id == "tpl-gcms-class-composition":
        meta["merge_below_pct"] = p["merge_below_pct"]
        meta["bars"] = result.get("bars", [])
    if preview_used:
        meta["figure_notes"].append("PREVIEW: decimated chromatogram / truncated spectrum; incomplete resolution." if p["language"] == "en" else "预览：降采样色谱 / 截断质谱，非完整分辨率。")
    if template_id == "tpl-ms-stick":
        source = result.get("spectrum", result)
        meta["background_subtracted"] = bool(source.get("background_indices"))
        request = source.get("summary", {}).get("parameters", {}).get("request", {})
        sha = source.get("sha256") or request.get("sha256")
        provenance = source.get("source", result.get("source"))
        if isinstance(provenance, dict):
            data.setdefault("source_info", {})["source"] = provenance
            sha = provenance.get("sha256")
            filename = provenance.get("file_name")
            if filename:
                meta["figure_notes"].append(("源文件：" if p["language"] == "zh" else "Source file: ") + filename)
            if sha:
                meta["figure_notes"].append("SHA-256: " + sha)
            elif provenance.get("kind") == "inline" or provenance.get("inline"):
                meta["figure_notes"].append("来源：内联质谱（无文件 SHA-256）" if p["language"] == "zh" else "Source: inline spectrum (no file SHA-256).")
            if provenance.get("rt_min") is not None:
                meta.setdefault("rt_min", provenance["rt_min"])
            window = provenance.get("rt_window")
            if window is not None:
                meta["figure_notes"].append(("RT 窗口：" if p["language"] == "zh" else "RT window: ") +
                                            "%s–%s min" % tuple(window))
            if filename:
                meta.setdefault("run_label", filename)
        meta.setdefault("run_label", source.get("run_label") or ("SHA-256 " + sha[:12] if sha else "未提供" if p["language"] == "zh" else "not supplied"))
        if source.get("rt_min") is not None:
            meta.setdefault("rt_min", source["rt_min"])
        if "background_window" not in meta:
            indices = source.get("background_indices", [])
            if indices and sha:
                from ms import store as ms_store
                try:
                    times = ms_store.load(FIGPATHS.data_dir(), sha)["rt_min"]
                    ranges = []
                    for i in indices:
                        if ranges and i == ranges[-1][-1] + 1:
                            ranges[-1].append(i)
                        else:
                            ranges.append([i])
                    meta["background_window"] = "; ".join("%.5g-%.5g min" % (times[r[0]], times[r[-1]]) for r in ranges)
                except (ValueError, LookupError):
                    meta["background_window"] = "scan indices " + ", ".join(map(str, indices))
            else:
                meta["background_window"] = ("scan indices " + ", ".join(map(str, indices))) if indices else "未提供" if p["language"] == "zh" else "not supplied"
    if isinstance(meta["top_n"], bool) or not isinstance(meta["top_n"], int) or not 0 <= meta["top_n"] <= 20:
        raise ToolError("top_n 必须是 0–20 的整数（经验显示上限）")
    if "mirror_query_peaks" in p:
        mirror = p["mirror_query_peaks"]
        if not isinstance(mirror, list) or not mirror:
            raise ToolError("mirror_query_peaks 必须是非空参考谱")
        for row in mirror:
            if not isinstance(row, list) or len(row) != 2 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in row):
                raise ToolError("镜像参考谱需要非负有限 [m/z,intensity]")
        data["rows"].extend([[x, -y] for x, y in mirror])
        meta["mirror"] = True
    if template_id == "tpl-ms-stick" and "nominal_mass" not in p:
        # QGD nominal scans carry small instrument offsets; do not round HRMS.
        spectrum_source = result.get("spectrum", result)
        meta["nominal_mass"] = (spectrum_source.get("nominal_mass") is True or
                                all(abs(row[0] - round(row[0])) < 1e-8 for row in data["rows"]))
    collect_warnings(result)
    summary = {"template": template_id, "parameters": {**p, "top_n": meta["top_n"]} if template_id == "tpl-ms-stick" else p,
               "source_summary": result.get("summary"), "defaults_basis": "经验默认值：TIC 最大强度偏移比例 0.35、杆谱最强标签数 6、显示上限 20",
               "warnings": list(dict.fromkeys(source_warnings + resolution_messages))}
    data["source_info"] = {**data.get("source_info", {}), "ms_figure": meta, "ms_summary": summary}
    _require_template_applicable(template_id)
    built = bcall("presets.template_from_stats", template_id=template_id, data=data,
                  journal_id=journal_id, palette_id=a.get("palette_id"))
    charts = [e for e in built.get("elements", []) if e.get("type") == "chart"]
    if len(charts) != 1:
        raise ToolError("MS 模板未生成唯一图表")
    element = charts[0]
    element.pop("parent_id", None)
    element["transform"] = a.get("transform") or {"x": 4, "y": 4, "w": doc["canvas"]["width_mm"] - 8,
                                                   "h": doc["canvas"]["height_mm"] - 8, "rotation": 0}
    spec = element["chart"]
    for key, axis in (("x_label", "xLabel"), ("y_label", "yLabel")):
        if key in p:
            spec["characterization"][key] = p[key]
            spec["axes"][axis] = p[key]
    if "title" in p:
        spec["title"] = p["title"]
    spec["journalId"] = journal_id
    element["style"] = {**element.get("style", {}), "fontFamily": journal["font_family"],
                        "fontSizePt": journal["base_font_pt"], "strokeWidthPt": journal["line_width_pt"]}
    spec["mapping"] = {"x": data["columns"][0], "y": data["columns"][1]}
    if needed == 3:
        spec["mapping"]["group"] = data["columns"][2]
    spec["data"]["source_info"] = data["source_info"]
    if template_id == "tpl-gcms-tic-overlay":
        offset = p.get("offset_fraction", 0.35)
        if isinstance(offset, bool) or not isinstance(offset, (int, float)) or not math.isfinite(offset) or offset < 0:
            raise ToolError("offset_fraction 必须是非负有限数值")
        spec["characterization"]["offset_each_series"] = offset
        annotations = p.get("peak_labels", [])
        if not isinstance(annotations, list) or any(not isinstance(v, dict) or not isinstance(v.get("x"), (int, float)) or isinstance(v.get("x"), bool) or not math.isfinite(v["x"]) or not isinstance(v.get("label"), str) for v in annotations):
            raise ToolError("peak_labels 必须是 [{x:有限数值,label:字符串}]")
        spec["characterization"]["peak_annotations"] = annotations
        summary["parameters"] = {**p, "offset_fraction": offset, "peak_labels": annotations}
    if template_id == "tpl-gcms-class-composition":
        basis = result.get("summary", {}).get("parameters", {}).get("basis", "area_pct_reported")
        spec["axes"]["yLabel"] = "Peak area (a.u.)" if basis == "area" else "Peak area (%)"
        # A raw-area result must never acquire a percent label through the template.
        spec["characterization"]["y_label"] = spec["axes"]["yLabel"]
        meta["caption"] = (("峰面积不等于质量；未应用响应因子" if basis == "area" else "峰面积百分比不等于质量分数或浓度；未应用响应因子")
                           if p["language"] == "zh" else ("Peak area is not mass; no response factors applied." if basis == "area" else
                           "Peak area % is not mass % or concentration; no response factors applied."))
        meta["merged_categories"] = explicit_merged or (result.get("summary") or {}).get("merged_categories", [])
        meta["unassigned_label"] = (result.get("summary") or {}).get("parameters", {}).get("unassigned_label", "未归类")
        if p["merge_below_pct"] is not None:
            summary["defaults_basis"] = "merge_below_pct=%s%% 为经验默认值，仅用于呈现" % format(p["merge_below_pct"], "g")
        if explicit_merged:
            summary["warnings"].append(
                "展示时将 %s 合并为「其他（各条件均 <%s%%）」；仅用于呈现" %
                ("、".join(explicit_merged), format(p["merge_below_pct"], "g")))
        summary["warnings"].append(meta["caption"])
    if p["language"] == "en":
        labels = {str(row[2]) for row in data["rows"]} if needed == 3 else set()
        for label in sorted(labels):
            if (any("\u2e80" <= c <= "\uffff" for c in label) and label not in p.get("label_map", {}) and
                    label != meta.get("unassigned_label", "未归类") and not label.startswith("其他（各条件均 <")):
                summary["warnings"].append("Missing label_map: " + label)
    summary["warnings"] = list(dict.fromkeys(summary["warnings"]))
    # Render before adding: invalid geometry or label crowding cannot create a broken canvas chart.
    _render_svg({**doc, "elements": [element], "panels": []})
    out, _ = _apply_ops_with_history(doc, [{"op": "add_element", "element": element}], "创建 MS 发表图", "template")
    return {"ok": True, "doc": out, "template_id": template_id, "summary": summary, "warnings": summary["warnings"]}


def _chart_source(source):
    if not isinstance(source, dict) or "instrument_path" not in source:
        if isinstance(source, dict) and ("block_ids" in source or "format_id" in source):
            raise ToolError("block_ids、format_id 仅随 instrument_path 使用")
        return _parse_data_source_with_info(source)
    if set(source) - {"instrument_path", "format_id", "block_ids"}:
        raise ToolError("instrument_path 只能与 format_id、block_ids 一起使用，不能同时提供多个数据源")
    args = {key: source[key] for key in ("format_id", "block_ids") if key in source}
    table = tool_figure_open_instrument({"path": source["instrument_path"], **args})["table"]
    if not table.get("source_info", {}).get("scan_mapping"):
        raise FigureInputError("SCAN_MAPPING", "未找到唯一的电位和电流列。请用 figure_open_instrument 核对方法、数据块和单位后明确映射",
                               "data.instrument_path", "inspect_instrument")
    return _parse_data_source_with_info({"inline": table})


def _scan_defaults(source_info, chart_type, template_id, mapping, warnings):
    # Only an instrument reader can declare the roles. Never use the order of
    # numeric columns to distinguish current from potential or infer a CV.
    if mapping is not None and not isinstance(mapping, dict):
        raise ToolError("mapping 必须是 {槽位: 列名|null} 对象")
    if source_info.get("line_order") != "input":
        return chart_type, mapping
    if isinstance(source_info.get("warnings"), list):
        warnings.extend(w for w in source_info["warnings"] if isinstance(w, str))
    declared = source_info.get("scan_mapping")
    if not isinstance(declared, dict) or not declared.get("x") or not declared.get("y"):
        return chart_type, mapping
    multiple = bool(declared.get("group") or declared.get("ys"))
    if not chart_type and not template_id:
        chart_type = "line_multi" if multiple else "line"
    if chart_type in ("line", "line_multi", "scatter") or template_id in ("tpl-line", "tpl-line-multi", "tpl-scatter"):
        if multiple and (chart_type == "line" or template_id == "tpl-line"):
            raise FigureInputError("SCAN_GROUP", "多段扫描不能合并为单条折线。请用 line_multi 或指定一个 block_ids 数据块",
                                   "chart_type", "keep_scan_groups", suggested_chart_type="line_multi")
        scatter = chart_type == "scatter" or template_id == "tpl-scatter"
        if not mapping and not scatter:
            mapping = dict(declared)
        else:
            # A client may send {} or a subset of fields. Never let those
            # missing axes fall back to the first numeric column in the file.
            mapping = dict(mapping or {})
            for axis in ("x", "y"):
                if not mapping.get(axis):
                    mapping[axis] = declared[axis]
        if mapping["x"] == mapping["y"]:
            raise FigureInputError("SCAN_MAPPING", "横纵轴指向同一列。请核对仪器列角色，或移除 mapping 以使用仪器声明",
                                   "mapping", "inspect_instrument", suggested_mapping=declared)
        if any(mapping[k] != declared[k] for k in ("x", "y")):
            warnings.append("自选坐标列与仪器声明的电位-电流不同，请确认横纵轴与单位")
        if declared.get("group") and not scatter:
            if mapping.get("group") and mapping["group"] != declared["group"]:
                raise FigureInputError("SCAN_GROUP", "按仪器扫描块分组时请使用 Block 列，避免合并不同采集段",
                                       "mapping.group", "keep_scan_groups", suggested_group=declared["group"])
            mapping["group"] = declared["group"]
    return chart_type, mapping


def tool_figure_create_chart(a):
    doc = _require_doc(a)
    parsed, source_info = _chart_source(a.get("data"))
    parsed_before = json.loads(json.dumps(parsed, ensure_ascii=False, allow_nan=False))
    stats = bcall("data.column_stats", data=parsed)
    warnings = []
    template_id = a.get("template_id")
    chart_type, explicit_mapping = _scan_defaults(
        source_info, a.get("chart_type"), template_id, a.get("mapping"), warnings)
    mapping = explicit_mapping
    template = _require_template_applicable(template_id) if template_id else None
    if template is not None and not chart_type:
        chart_type = template.get("chart_type") or template_id
    if not chart_type:
        infer = bcall("data.infer_chart_type", column_stats=stats)
        chart_type = infer.get("chart_type")
        if mapping is None:
            mapping = infer.get("mapping")
        for r in infer.get("reasons", []):
            warnings.append("自动推断图表类型为 %s：%s" % (chart_type, r))
        if not chart_type:
            raise ToolError("无法从数据推断图表类型，请显式指定 chart_type")
    if not template_id:
        tpl = _template_by_chart_type(chart_type)
        template_id = tpl.get("id") if tpl else None
        if template_id:
            template = _require_template_applicable(template_id)
    if template_id:
        if template["capability"] == "layout":
            warnings.append(_TEMPLATE_CAPABILITY_NOTES["layout"])
        tpl_kwargs = {"template_id": template_id, "data": parsed,
                      "journal_id": a.get("journal_id"), "palette_id": a.get("palette_id")}
        # The journal sets style, but its default page may be taller than this document.
        first_chart = (not doc.get("elements") and not doc.get("panels")
                       and template["capability"] == "full" and template.get("category") == "chart"
                       and template.get("panels") == [1, 1])
        scan_canvas = (source_info.get("line_order") == "input" and not doc.get("elements")
                       and not a.get("transform"))
        if ((first_chart or scan_canvas)
                and all(k in doc["canvas"] for k in ("width_mm", "height_mm"))):
            tpl_kwargs["canvas"] = {k: doc["canvas"][k] for k in ("width_mm", "height_mm")}
        if explicit_mapping is not None:
            tpl_kwargs["mapping"] = explicit_mapping
        built = bcall("presets.template_from_stats", **tpl_kwargs)
        if isinstance(built, dict) and "elements" in built:
            elements = built["elements"]
            warnings.extend(built.get("warnings") or [])
            placement = a.get("transform")
            if first_chart and placement is not None:
                if not isinstance(placement, dict):
                    raise ToolError("transform 必须是 {x,y,w,h} 对象")
                # A manually positioned chart owns its exact rectangle, even at the page edge.
                panel, chart = elements
                rect = chart["transform"]
                for key in ("x", "y", "w", "h"):
                    if key in placement:
                        value = placement[key]
                        if type(value) not in (int, float) or not math.isfinite(value):
                            raise ToolError("transform.%s 必须为有限数值" % key)
                        rect[key] = value
                if rect["w"] <= 0 or rect["h"] <= 0:
                    raise ToolError("transform.w/h 必须为正数")
                panel["transform"] = dict(rect)
                panel["panelLayout"]["padding_mm"] = 0
        else:
            elements = [built]
    else:
        _require_chart_renderable(chart_type)
        element = bcall("data.make_chart_element", data=parsed, chart_type=chart_type, mapping=mapping,
                        journal_id=a.get("journal_id"), palette_id=a.get("palette_id"),
                        transform=a.get("transform"))
        elements = [element]
    if not isinstance(elements, list) or not elements:
        raise ToolError("模板/图表元素生成失败，未得到任何元素")
    if not _json_deep_equal(parsed, parsed_before):
        raise ToolError("数据导入过程中 columns/rows 被意外修改，已停止建图")
    if a.get("point_errors") is not None:
        err = a["point_errors"]
        if (not isinstance(err, dict) or err.get("column") not in parsed["columns"]
                or err.get("spread") not in ("SD", "SEM", "95CI")):
            raise ToolError("point_errors 需要实际存在的 column 和 SD/SEM/95CI 类型")
        charts = [el["chart"] for el in elements if el.get("type") == "chart"]
        if len(charts) != 1 or charts[0]["chartType"] not in ("line", "line_multi", "scatter") or charts[0].get("characterization"):
            raise ToolError("逐点误差棒适用普通折线、分组折线和散点，需单个 chart")
        chart = charts[0]
        if err["column"] in (chart["mapping"].get("x"), chart["mapping"].get("y")):
            raise ToolError("误差列须独立于 x、y 列")
        chart["mapping"]["error"] = err["column"]
        chart["statistics"] = dict(uncertainty_source="column", uncertainty_column=err["column"],
                                   spread=err["spread"])
        chart.setdefault("presentation", {}).setdefault("plot", {})["errorStyle"] = "bars"
    line_order = a.get("line_order")
    if line_order is not None and line_order not in ("input", "x"):
        raise ToolError("line_order 仅允许 input 或 x")
    plain_lines = [e["chart"] for e in elements if e.get("type") == "chart"
                   and e["chart"].get("chartType") in ("line", "line_multi")
                   and not e["chart"].get("characterization")]
    if line_order is not None and (
            len(plain_lines) != 1 or sum(e.get("type") == "chart" for e in elements) != 1):
        raise ToolError("line_order 仅适用于单张普通折线或分组折线图")
    if source_info.get("line_order") == "input":
        if line_order == "x" and source_info.get("scan_mapping"):
            raise FigureInputError("SCAN_ORDER", "伏安扫描必须保留采集顺序。请去掉 line_order 或指定 input，避免将正扫和回扫错误连线",
                                   "line_order", "keep_input_order", suggested_line_order="input")
        line_order = line_order or "input"
    if line_order:
        for chart in plain_lines:
            chart.setdefault("presentation", {}).setdefault("plot", {})["lineOrder"] = line_order
    if source_info.get("line_order") == "input":
        units = source_info.get("column_units", {})
        for element in elements:
            chart = element.get("chart", {})
            if chart.get("chartType") not in ("line", "line_multi", "scatter") or chart.get("characterization"):
                continue
            for axis in ("x", "y"):
                col = chart.get("mapping", {}).get(axis)
                if isinstance(col, str) and isinstance(units, dict) and isinstance(units.get(col), str):
                    chart.setdefault("statistics", {})["unit_" + axis] = units[col]
    _attach_source_to_elements(elements, source_info)
    elements, replacement, binding = _chart_slot_binding(doc, elements, a)
    try:
        _render_svg({**doc, "elements": elements, "panels": []})
    except (ToolError, BridgeCallError) as exc:
        missing = sorted({"mapping." + slot for el in elements if el.get("type") == "chart"
                          for slot in re.findall(r"mapping\.(\w+)", str(exc))
                          if not el.get("chart", {}).get("mapping", {}).get(slot)})
        if missing:
            raise ToolError("缺少必需映射：%s；请提供对应数据列并确认模板映射，未创建图表" % "、".join(missing)) from exc
        raise
    ops = []
    if replacement and replacement.get("delete_chart_id"):
        ops.append({"op": "delete", "targets": [replacement["delete_chart_id"]]})
    ops.extend({"op": "add_element", "element": el}
               for el in _order_elements_parents_first(elements) if isinstance(el, dict))
    # Record the import once inside the transaction. The previous revision
    # must not acquire this chart's source, even when the document is blank.
    for op in ops:
        el = op.get("element", {})
        if el.get("type") == "chart" and isinstance(
                el.get("chart", {}).get("data", {}).get("source_info"), dict):
            op["record_source"] = True
            break
    doc, _applied = _apply_ops_with_history(
        doc, ops, "绑定数据 slot（%s）" % chart_type if binding else "创建图表（%s）" % chart_type, "template")
    layout_audit = _layout_audit_result(doc)
    if template_id and first_chart and a.get("transform"):
        from export_bounds import frame_issue
        page = (0, 0, doc["canvas"]["width_mm"], doc["canvas"]["height_mm"])
        for added in elements:
            if added.get("type") == "chart":
                issue = frame_issue(added["id"], _chart_scope_box(doc, added), page)
                if issue:
                    layout_audit["warnings"].append(issue)
                    layout_audit.update(status="needs_layout_review", risk_count=len(layout_audit["warnings"]))
    warnings.extend(layout_audit["warnings"])
    payload = {"ok": True, "doc": doc, "warnings": warnings, "source_info": source_info,
               "capability": template["capability"] if template_id else "full",
               "layout_audit": layout_audit, "slot_binding": binding,
               "status": "partial_layout_review" if layout_audit["warnings"] else "ready_for_human_review"}
    if template_id:
        payload["template_id"] = template_id
    return payload


def tool_figure_apply_edits(a):
    doc = _require_doc(a)
    ops = a.get("ops")
    if not isinstance(ops, list) or not ops:
        raise ToolError("ops 必须是非空的 EditOp 数组")
    for i, op in enumerate(ops):
        if not isinstance(op, dict) or "op" not in op:
            return {"ok": False,
                    "error_code": "EDIT_INVALID", "field": "ops[%d]" % i, "retry_unchanged": False,
                    "next_action": "correct_edit_parameters",
                    "error": "第 %d 条不是有效 EditOp（缺少 op 字段），未做任何修改" % (i + 1),
                    "errors": ["第 %d 条不是有效 EditOp（缺少 op 字段）" % (i + 1)], "doc": doc}
    ops = [{**op, "op": "set_canvas"} if op["op"] == "update_canvas" else op for op in ops]
    layout_warnings = []
    # 内核 validateAll 按操作顺序模拟父子链；非法批次保留原始 ops[i] 索引，
    # applyAll 对有效批次统一规范化并只生成一条事务历史。
    try:
        for op in ops:
            if op.get("op") == "apply_template":
                template = _require_template_applicable(op.get("template_id"))
                note = _TEMPLATE_CAPABILITY_NOTES[template["capability"]]
                if note not in layout_warnings:
                    layout_warnings.append(note)
        doc, applied = _apply_ops_with_history(doc, ops, "AI 编辑（%d 条）" % len(ops), "ai")
    except ToolError as e:
        msg = "%s；整批未应用（不部分应用）" % e
        failure = e.failure if isinstance(e, EditValidationError) else {}
        index = failure.get("index")
        return {"ok": False, "error": msg, "errors": [msg], "doc": doc,
                "error_code": "EDIT_INVALID", "retry_unchanged": False,
                "field": "ops[%d]" % index if index is not None else "ops",
                "next_action": "correct_edit_parameters",
                **({"usage": failure["usage"]} if failure.get("usage") else {})}
    return {"ok": True, "doc": doc, "applied": applied, "errors": [],
            "warnings": layout_warnings}


def tool_figure_apply_journal(a):
    doc = _require_doc(a)
    jid = a.get("journal_id")
    if not jid:
        raise ToolError("缺少 journal_id")
    if _journal_preset(jid) is None:
        raise ToolError("未找到期刊预设：%s（可用 id 见 figure_journals）" % jid)
    pre_doc = json.loads(json.dumps(doc, ensure_ascii=False))
    res = bcall("presets.apply_canvas", preset_id=jid, doc=doc)
    doc, extra = _as_doc_result(res, "presets.apply_canvas")
    op = extra.get("op")
    if isinstance(op, dict):
        doc = _record_history(doc, [op], "套用期刊预设 %s" % jid, "preset",
                              pre_doc=pre_doc)
    return {"ok": True, "doc": doc, "warnings": extra.get("warnings") or []}


def tool_figure_recolor(a):
    doc = _require_doc(a)
    pid = a.get("palette_id")
    if not pid:
        raise ToolError("缺少 palette_id")
    op = {"op": "recolor", "palette_id": pid,
          "recolor_strategy": a.get("strategy") or "byHue"}
    doc, _ = _apply_ops_with_history(doc, [op], "重新配色 → %s" % pid, "user")
    return {"ok": True, "doc": doc}


def _fresh_anchor_id(doc):
    """生成文档内不重复的锚点 id（anchor-xxxxxx）。"""
    existing = set()
    if isinstance(doc, dict):
        existing = {anc.get("id") for anc in doc.get("anchors", []) if isinstance(anc, dict)}
    for _ in range(100):
        cand = "anchor-%s" % os.urandom(3).hex()
        if cand not in existing:
            return cand
    return "anchor-%d" % int(time.time() * 1000)


def tool_figure_add_anchor(a):
    doc = _require_doc(a)
    label = a.get("label")
    if not label:
        raise ToolError("缺少 label（锚点标签，如 (a)、主标题）")
    anchor = {"label": label, "id": _fresh_anchor_id(doc)}
    if a.get("bbox_mm") is not None:
        anchor["bbox_mm"] = a["bbox_mm"]
    elif a.get("bbox_norm") is not None:
        anchor["bbox_norm"] = a["bbox_norm"]
    else:
        raise ToolError("必须提供 bbox_norm 或 bbox_mm 之一")
    if a.get("note") is not None:
        anchor["note"] = a["note"]
    if a.get("element_ids") is not None:
        anchor["element_ids"] = a["element_ids"]
    old_ids = {anc.get("id") for anc in doc.get("anchors", []) if isinstance(anc, dict)}
    op = {"op": "add_anchor", "anchor": anchor}
    doc, _ = _apply_ops_with_history(doc, [op], "添加锚点 %s" % label, "user")
    new_anchor = None
    for anc in doc.get("anchors", []):
        if isinstance(anc, dict) and anc.get("id") not in old_ids:
            new_anchor = anc
            break
    if new_anchor is None:
        for anc in reversed(doc.get("anchors", [])):
            if isinstance(anc, dict) and anc.get("label") == label:
                new_anchor = anc
                break
    return {"ok": True, "doc": doc, "anchor": new_anchor}


def tool_figure_anchors(a):
    doc = _require_doc(a)
    out = []
    for anc in doc.get("anchors", []):
        if not isinstance(anc, dict):
            continue
        out.append({
            "id": anc.get("id"),
            "label": anc.get("label"),
            "bbox_mm": anc.get("bbox_mm"),
            "note": anc.get("note"),
            "element_ids": anc.get("element_ids") or [],
        })
    return {"ok": True, "anchors": out}


def tool_figure_place(a):
    doc = _require_doc(a)
    target = a.get("target")
    if not target:
        raise ToolError("缺少 target（元素 id 或 @锚点id）")
    if a.get("x_mm") is None or a.get("y_mm") is None:
        raise ToolError("缺少 x_mm / y_mm（绝对坐标，单位 mm）")
    ops = [{"op": "move", "targets": [target], "x": a["x_mm"], "y": a["y_mm"]}]
    if a.get("w_mm") is not None or a.get("h_mm") is not None:
        resize = {"op": "resize", "targets": [target]}
        if a.get("w_mm") is not None:
            resize["w"] = a["w_mm"]
        if a.get("h_mm") is not None:
            resize["h"] = a["h_mm"]
        ops.append(resize)
    doc, _ = _apply_ops_with_history(doc, ops, "放置 %s" % target, "user")
    return {"ok": True, "doc": doc}


def tool_figure_panel_layout(a):
    doc = _require_doc(a)
    panel_id = a.get("panel_id")
    if not panel_id:
        raise ToolError("缺少 panel_id")
    cols, rows = a.get("cols"), a.get("rows")
    if not isinstance(cols, int) or cols < 1 or not isinstance(rows, int) or rows < 1:
        raise ToolError("cols / rows 必须是 ≥1 的整数")
    panel = {"cols": cols, "rows": rows, "gap_mm": a.get("gap_mm", 2)}
    labels = a.get("labels")
    if isinstance(labels, str):
        panel["label"] = labels
    elif isinstance(labels, list):
        panel["labels"] = labels
    op = {"op": "panel_layout", "targets": [panel_id], "panel": panel}
    doc, _ = _apply_ops_with_history(doc, [op], "面板布局 %d×%d" % (cols, rows), "user")
    return {"ok": True, "doc": doc}


def _check_pair_measurements(doc, *, exporting=True):
    from pair_review import inspect_pair_labels, verify_for_export
    try:
        return verify_for_export(doc) if exporting else inspect_pair_labels(doc)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


_INK_LOCK = threading.Lock()
_LAST_CLEAN_INK = None


def _review_ink(svg, doc, *, fresh):
    """Reuse one successful mask check, never the document, XML, or output files."""
    from pair_review import inspect_svg
    if "<text" not in svg and ":text" not in svg:
        return inspect_svg(svg, doc)

    from svg_export import _load_pdf_engine
    # In addition to the SVG (including viewBox, fonts and transforms), layer
    # selection uses the recipe and background removal uses the canvas.
    context = (doc.get("canvas"), (doc.get("meta") or {}).get("recipe"))
    digest = hashlib.sha256(svg.encode("utf-8"))
    digest.update(b"\0")
    digest.update(json.dumps(context, sort_keys=True).encode("utf-8"))
    key = digest.digest()
    global _LAST_CLEAN_INK
    with _INK_LOCK:
        engine = _load_pdf_engine()
        last = _LAST_CLEAN_INK
        if not fresh and last and last[0] is engine and last[1] == key:
            return dict(status="pass", issues=[], overlap_mm=None, dpi=last[2], scope=last[3])
        _LAST_CLEAN_INK = None
        review = inspect_svg(svg, doc)
        if review["status"] == "pass" and not review["issues"]:
            _LAST_CLEAN_INK = (engine, key, review["dpi"], review["scope"])
        return review


def _rendered_layout(svg, doc, bounds, *, fresh=False):
    """Recheck geometry for each request, even if the rendered ink is unchanged."""
    try:
        review = _review_ink(svg, doc, fresh=fresh)
    except FigureInputError:
        raise
    except Exception as exc:
        review = {"status": "needs_review", "issues": ["渲染检查无法完成：" + str(exc)]}
    if bounds and bounds["issues"]:
        review["issues"].extend(issue["message"] for issue in bounds["issues"])
        if any(i["code"] in ("AXIS_TITLE_OUTSIDE_PAGE", "CHART_OUTSIDE_PAGE")
               for i in bounds["issues"]):
            review["status"] = "issue"
        elif review["status"] == "pass":
            review["status"] = "needs_review"
    return review


def _require_layout(review, args):
    """Keep explicitly requested drafts possible, never certify them as finished."""
    draft = args.get("layout_draft", False)
    if type(draft) is not bool:
        raise ToolError("layout_draft 必须是布尔值")
    if review["status"] != "pass" and not draft:
        raise FigureInputError(
            "EXPORT_LAYOUT_ISSUE" if review["status"] == "issue" else "EXPORT_LAYOUT_UNVERIFIED",
            "版面核验未通过，已停止导出。%s。请调整文字或画布后重新核对。"
            % "；".join(s.rstrip("。") for s in review["issues"]),
            "doc", "review_layout", rendered_layout=review)


def _export_review(svg, doc, panel_id, fmt, args):
    """Use the same visible scope for single files, downloads and directory saves."""
    size_mm, bounds = _export_page(svg, doc, panel_id)
    visible = _filter_scoped_svg_content(svg, doc, panel_id) if panel_id else svg
    review = _rendered_layout(visible, doc, bounds)
    _require_layout(review, args)
    return (svg if fmt == "svg" else visible), size_mm, bounds, review


def tool_figure_check(a):
    doc = _require_doc(a)
    res = bcall("presets.check", doc=doc)
    layout_audit = _layout_audit_result(doc)
    warnings = (res.get("warnings") or []) if isinstance(res, dict) else []
    review = _review_rendered_document(doc)
    ok = bool(res.get("ok", True)) if isinstance(res, dict) else True
    return {**review, "ok": ok and review["ok"], "layout_audit": layout_audit,
            "warnings": list(warnings) + layout_audit["warnings"] + review["warnings"]}


def _review_rendered_document(doc):
    """Use the same SVG geometry, ink and paired-value checks in both audits."""
    warnings = []
    rendered = {"status": "not_applicable"}
    guidance = {}
    if doc.get("elements"):
        bounds = None
        try:
            svg = _render_svg(doc)
            _, bounds = _export_page(svg, doc)
            rendered = _rendered_layout(svg, doc, bounds)
        except FigureInputError as exc:
            guidance = {k: exc.response[k] for k in (
                "status", "error_code", "field", "next_action", "retry_unchanged")}
            rendered = {"status": "needs_review", "issues": [str(exc)]}
        except Exception as exc:
            rendered = {"status": "needs_review", "issues": ["渲染检查无法完成：" + str(exc)]}
        geometry = {i["message"]: i for i in (bounds or {}).get("issues", [])}
        for message in rendered.get("issues", []):
            issue = geometry.get(message) or {
                "code": guidance.get("error_code", "RENDERED_LAYOUT"), "message": message}
            warnings.append({"severity": "error" if rendered["status"] == "issue" else "warning",
                             **issue})
    ok = True
    messages = list(rendered.get("issues", []))
    pair = {}
    try:
        annotations = _check_pair_measurements(doc, exporting=False)
        if annotations["status"] != "not_applicable":
            pair["annotations"] = annotations
            for item in annotations["issues"]:
                warnings.append({"code": item["code"], "message": item["message"],
                                 "element_id": item["element_id"],
                                 "severity": "error" if item["blocking"] else "warning"})
                if item["blocking"]:
                    ok = False
                    messages.append(item["message"])
    except ToolError as exc:
        ok = False
        messages.append(str(exc))
        response = getattr(exc.__cause__, "response", {})
        warnings.append({"code": response.get("error_code", "PAIR_DATA_CHANGED"),
                         "message": str(exc), "severity": "error"})
    except Exception as exc:
        ok = False
        message = "标注检查无法完成：" + str(exc)
        messages.append(message)
        pair["annotations"] = {"status": "needs_review", "issues": [], "repairable": [],
                               "repair_ops": []}
        warnings.append({"code": "PAIR_REVIEW_INCOMPLETE", "message": message,
                         "severity": "warning"})
    return {**pair, **guidance, "ok": ok and rendered["status"] not in ("issue", "needs_review"),
            **({"error": "；".join(messages)} if messages else {}),
            "rendered_layout": rendered, "warnings": warnings,
            "human_visual_review": "not_performed"}


def _validate_export_panel(doc, panel_id):
    if panel_id is None:
        return None
    if not isinstance(panel_id, str) or not panel_id.strip():
        raise ValueError("panel_id 必须是非空的 panel 或 chart 元素 id")
    matches = [el for el in doc.get("elements") or []
               if isinstance(el, dict) and el.get("id") == panel_id]
    if not matches:
        raise ValueError("找不到要单独导出的 panel 或 chart：%s" % panel_id)
    if len(matches) != 1:
        raise ValueError("panel_id 在 doc 中不唯一：%s" % panel_id)
    element = matches[0]
    if element.get("type") not in ("panel", "chart"):
        raise ValueError("panel_id 必须指向 type=panel 或 type=chart 的元素，实际为 %s：%s"
                         % (element.get("type"), panel_id))
    if element.get("visible") is False:
        name = "panel" if element.get("type") == "panel" else "chart 子图"
        raise ValueError("选中的%s不可见，无法单独导出：%s" % (name, panel_id))
    return panel_id


def _export_scope_element(doc, panel_id):
    if panel_id is None:
        return None
    return next(el for el in doc.get("elements") or []
                if isinstance(el, dict) and el.get("id") == panel_id)


def _charts_for_render(doc, panel_id=None):
    elements = [el for el in doc.get("elements") or []
                if isinstance(el, dict) and el.get("type") == "chart"]
    if panel_id is None:
        return elements
    scope = _export_scope_element(doc, panel_id)
    if scope.get("type") == "chart":
        return [scope]
    descendants = set()

    def collect(element):
        if not isinstance(element, dict):
            return
        for child_id in element.get("children") or []:
            if child_id not in descendants:
                descendants.add(child_id)
                collect(next((el for el in doc.get("elements") or []
                              if isinstance(el, dict) and el.get("id") == child_id), None))

    collect(scope)
    return [el for el in elements if el.get("id") in descendants]


def _is_empty_layout_chart(chart):
    if not isinstance(chart, dict) or chart.get("chartType") is not None:
        return False
    mapping = chart.get("mapping") if isinstance(chart.get("mapping"), dict) else {}
    if any(value not in (None, "") for value in mapping.values()):
        return False
    data = chart.get("data") if isinstance(chart.get("data"), dict) else {}
    inline = data.get("inline") if isinstance(data.get("inline"), dict) else None
    return inline is None or not isinstance(inline.get("rows"), list) or not inline["rows"]


def _chart_scope_box(doc, chart):
    transform = chart.get("transform") or {}
    try:
        box = {name: float(transform[name]) for name in ("x", "y", "w", "h")}
    except (KeyError, TypeError, ValueError) as exc:
        raise ToolError("chart 子图缺少有效 transform，无法单独导出：%s"
                        % chart.get("id")) from exc
    if not all(math.isfinite(value) for value in box.values()) \
            or box["w"] <= 0 or box["h"] <= 0:
        raise ToolError("chart 子图导出范围必须是有限正数：%s" % chart.get("id"))
    style = chart.get("style") if isinstance(chart.get("style"), dict) else {}
    parent = next((el for el in doc.get("elements") or []
                   if isinstance(el, dict) and el.get("id") == chart.get("parent_id")), None)
    if style.get("panelRelative") is True and parent is not None \
            and parent.get("type") == "panel":
        parent_box = parent.get("transform") or {}
        layout = parent.get("panelLayout") or {}
        try:
            padding = float(layout.get("padding_mm", 0))
            px = float(parent_box["x"])
            py = float(parent_box["y"])
            pw = float(parent_box["w"])
            ph = float(parent_box["h"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolError("chart 子图的父 panel 几何非法，无法单独导出：%s"
                            % chart.get("id")) from exc
        if not math.isfinite(padding) or padding < 0:
            padding = 0.0
        inner_w = max(0.0, pw - 2 * padding)
        inner_h = max(0.0, ph - 2 * padding)
        box = {"x": px + padding + box["x"] * inner_w,
               "y": py + padding + box["y"] * inner_h,
               "w": box["w"] * inner_w, "h": box["h"] * inner_h}
    for name, value in list(box.items()):
        rounded = math.floor(value * 1000 + 0.5) / 1000
        box[name] = 0.0 if rounded == 0 else rounded
    if box["w"] <= 0 or box["h"] <= 0:
        raise ToolError("chart 子图导出范围舍入后无效：%s" % chart.get("id"))
    return box


def _svg_scope_number(value):
    if value == int(value):
        return str(int(value))
    return ("%.3f" % value).rstrip("0").rstrip(".")


def _crop_chart_svg(svg, doc, chart_id):
    import xml.etree.ElementTree as ET
    chart = _export_scope_element(doc, chart_id)
    box = _chart_scope_box(doc, chart)
    try:
        root = ET.fromstring(svg)
    except (ET.ParseError, TypeError, ValueError) as exc:
        raise ToolError("chart 子图 SVG 裁剪失败：%s" % exc) from exc
    width = _svg_scope_number(box["w"])
    height = _svg_scope_number(box["h"])
    root.set("width", width + "mm")
    root.set("height", height + "mm")
    root.set("viewBox", " ".join(_svg_scope_number(box[name])
                                 for name in ("x", "y", "w", "h")))
    background = doc.get("canvas", {}).get("background")
    if isinstance(background, str) and background not in ("", "none"):
        for child in root:
            if child.tag.rsplit("}", 1)[-1].lower() != "rect" \
                    or set(child.attrib) != {"x", "y", "width", "height", "fill"} \
                    or child.get("fill") != background:
                continue
            child.set("x", _svg_scope_number(box["x"]))
            child.set("y", _svg_scope_number(box["y"]))
            child.set("width", width)
            child.set("height", height)
            break
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    return ET.tostring(root, encoding="unicode", short_empty_elements=True)


def _filter_scoped_svg_content(svg, doc, scope_id):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(svg)
    scope = _export_scope_element(doc, scope_id)
    if scope.get("type") == "chart":
        box = _chart_scope_box(doc, scope)
    else:
        try:
            box = {key: float(scope["transform"][key]) for key in ("x", "y", "w", "h")}
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolError("panel 导出范围缺少有效 transform：%s" % scope_id) from exc
    raw_view_box = root.get("viewBox")
    if raw_view_box:
        try:
            view_box = [float(value) for value in re.split(r"[\s,]+", raw_view_box.strip())]
        except ValueError as exc:
            raise ToolError("scoped SVG viewBox 无效：%s" % scope_id) from exc
        if len(view_box) != 4 or not all(math.isfinite(value) for value in view_box) \
                or view_box[2] <= 0 or view_box[3] <= 0:
            raise ToolError("scoped SVG viewBox 无效：%s" % scope_id)
        box = dict(zip(("x", "y", "w", "h"), view_box))

    elements = {el.get("id"): el for el in doc.get("elements") or []
                if isinstance(el, dict) and isinstance(el.get("id"), str)}
    keep = {scope_id}

    def element_box(el):
        if el.get("type") == "chart":
            return _chart_scope_box(doc, el)
        transform = el.get("transform")
        if not isinstance(transform, dict):
            return None
        try:
            x, y, w, h = (float(transform[key]) for key in ("x", "y", "w", "h"))
        except (KeyError, TypeError, ValueError):
            return None
        style = el.get("style") if isinstance(el.get("style"), dict) else {}
        parent = elements.get(el.get("parent_id"))
        if style.get("panelRelative") is True and parent and parent.get("type") == "panel":
            pt = parent.get("transform") or {}
            layout = parent.get("panelLayout") or {}
            try:
                pad = float(layout.get("padding_mm", 0))
                x0, y0 = float(pt["x"]) + pad, float(pt["y"]) + pad
                w0, h0 = float(pt["w"]) - 2 * pad, float(pt["h"]) - 2 * pad
            except (KeyError, TypeError, ValueError):
                return None
            x, y, w, h = x0 + x * w0, y0 + y * h0, w * w0, h * h0
        rotation = float(transform.get("rotation", 0) or 0)
        if rotation:
            radians = math.radians(rotation)
            cos_a, sin_a = abs(math.cos(radians)), abs(math.sin(radians))
            w, h = cos_a * w + sin_a * h, sin_a * w + cos_a * h
            x -= (w - float(transform["w"])) / 2
            y -= (h - float(transform["h"])) / 2
        return {"x": x, "y": y, "w": w, "h": h}

    for el in elements.values():
        other = element_box(el)
        if other is None:
            continue
        if other["x"] <= box["x"] + box["w"] and box["x"] <= other["x"] + other["w"] \
                and other["y"] <= box["y"] + box["h"] and box["y"] <= other["y"] + other["h"]:
            current = el
            seen = set()
            while current and current.get("id") not in seen:
                keep.add(current["id"])
                seen.add(current["id"])
                current = elements.get(current.get("parent_id"))

    parents = {child: parent for parent in root.iter() for child in parent}
    for node in list(root.iter()):
        element_id = node.get("data-fig-id")
        parent = parents.get(node)
        if element_id and element_id not in keep and parent is not None:
            parent.remove(node)
    return ET.tostring(root, encoding="unicode", short_empty_elements=True)


def _render_svg(doc, panel_id=None):
    try:
        panel_id = _validate_export_panel(doc, panel_id)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    scope = _export_scope_element(doc, panel_id)
    charts = _charts_for_render(doc, panel_id)
    empty_layout_charts = []
    for element in charts:
        chart = element.get("chart")
        if _is_empty_layout_chart(chart):
            empty_layout_charts.append(element)
            continue
        if not isinstance(chart, dict):
            raise ToolError("图表元素 %s 缺少 chart 对象，已停止真实渲染"
                            % element.get("id"))
        _require_chart_renderable(chart.get("chartType"))
    opts = {"doc": doc, "scale": 1}
    if scope is not None and scope.get("type") == "panel":
        opts["panel_id"] = panel_id
    svg = bcall("render.to_svg", **opts)
    if isinstance(svg, dict):
        svg = svg.get("svg") or svg.get("result")
    if not isinstance(svg, str) or "<svg" not in svg:
        raise ToolError("渲染结果异常：未得到有效的 SVG 字符串")
    if ('data-render="unsupported-preview"' in svg
            or "data-render='unsupported-preview'" in svg):
        raise ToolError("不支持真实生成的 unsupported-preview 只能用于界面示意，"
                        "已停止 render/export，禁止作为成功结果返回或写盘")
    if "需 v2" in svg or 'data-render="placeholder"' in svg:
        if empty_layout_charts and len(empty_layout_charts) == len(charts):
            svg = svg.replace("该图表类型需 v2 服务端渲染", "空版式（未填图）")
        else:
            raise ToolError(
                "一个或多个图表的数据、映射或 chartType 无法被当前 FigData 真实绘制；"
                "已停止 render/export，不会把“需 v2”占位图冒充成功结果。")
    if scope is not None and scope.get("type") == "chart":
        svg = _crop_chart_svg(svg, doc, panel_id)
    return svg


_SVG_LENGTH = re.compile(
    r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*"
    r"(mm|cm|in|pt|pc|px)?\s*$")


def _svg_physical_dimensions(svg):
    """Return physical millimetres from the rendered root, never from doc.canvas."""
    return _export_page(svg)[0]


def _export_page(svg, doc=None, panel_id=None):
    """Share the parsed SVG between page sizing and the optional layout check."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(svg)
    except (ET.ParseError, TypeError, ValueError) as exc:
        raise ToolError("渲染结果不是可解析的 SVG：%s" % exc) from exc
    if not isinstance(root.tag, str) or root.tag.rsplit("}", 1)[-1].lower() != "svg":
        raise ToolError("渲染结果异常：XML root 不是 svg")
    dimensions = []
    for name in ("width", "height"):
        raw = root.get(name)
        if raw is None:
            raw = root.get(name + "_mm")
            if raw is not None:
                raw = str(raw) + "mm"
        match = _SVG_LENGTH.fullmatch(str(raw or ""))
        if match is None:
            raise ToolError("SVG root 的 %s 缺少有效的物理尺寸" % name)
        value = float(match.group(1))
        unit = match.group(2) or "mm"
        factor = {"mm": 1.0, "cm": 10.0, "in": 25.4,
                  "pt": 25.4 / 72.0, "pc": 25.4 / 6.0,
                  "px": 25.4 / 96.0}[unit]
        value *= factor
        if not math.isfinite(value) or value <= 0:
            raise ToolError("SVG root 的 %s 必须是有限正数物理尺寸" % name)
        dimensions.append(value)
    review = None
    charts = _charts_for_render(doc, panel_id) if doc else []
    if charts:
        from export_bounds import audit
        try:
            review = audit(root, doc, charts, _chart_scope_box)
        except (ValueError, TypeError, KeyError, AttributeError, ToolError, OverflowError):
            # A geometry diagnostic must never suppress a valid user-requested file.
            review = dict(name="export_bounds", status="needs_review", issues=[
                dict(code="BOUNDS_UNMEASURED", message="未能核对图表边界，请检查导出页面。")])
    return tuple(dimensions), review


def tool_figure_render(a):
    doc = _require_doc(a)
    fmt = a.get("format", "svg")
    if fmt != "svg":
        raise ToolError("figure_render 目前仅支持 format=svg，位图/PDF 请用 figure_export")
    svg = _render_svg(doc)
    _, bounds = _export_page(svg, doc)
    review = _rendered_layout(svg, doc, bounds)
    # A preview remains visible so the author can locate and correct the problem.
    return {"ok": True, "svg": svg, "rendered_layout": review,
            "status": "preview" if review["status"] == "pass" else "needs_layout_review"}


def _export_filename(doc, ext, dpi, size_mm=None, panel_id=None):
    title = doc.get("title") or doc.get("id") or "figure"
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", str(title)).strip("._") or "figure"
    if panel_id is not None:
        scope_id = re.sub(r'[\\/:*?"<>|\s]+', "_", str(panel_id)).strip("._") or "scope"
        scope = _export_scope_element(doc, panel_id)
        kind = scope.get("type") if isinstance(scope, dict) else "panel"
        safe += "_" + kind + "-" + scope_id
    if size_mm is None:
        canvas = doc.get("canvas", {})
        size_mm = (canvas.get("width_mm", 0), canvas.get("height_mm", 0))
    return "%s_%gx%gmm_%gdpi.%s" % (safe, size_mm[0], size_mm[1], dpi, ext)


def _suggest_out_path(doc, ext, dpi=None, size_mm=None, panel_id=None):
    if dpi is None:
        dpi = doc.get("canvas", {}).get("dpi", 300)
    return os.path.join(os.getcwd(), _export_filename(doc, ext, dpi, size_mm, panel_id))


def _export_source_paths(doc):
    """Use saved provenance only. Never open files named by an imported document."""
    meta = doc.get("meta")
    sources = meta.get("data_sources") if isinstance(meta, dict) else None
    records = list(sources) if isinstance(sources, list) else []
    for item in doc["elements"]:
        chart = item.get("chart") if isinstance(item, dict) else None
        data = chart.get("data") if isinstance(chart, dict) else None
        if isinstance(data, dict):
            records.extend(data.get(k) for k in ("source_info", "raw_source", "source",
                                                  "source_ref", "ref"))
    for source in records:
        if isinstance(source, dict):
            if source.get("locator_kind") not in (None, "local_path"):
                continue
            source = source.get("locator") or source.get("path")
        if isinstance(source, str) and source and "://" not in source and "\x00" not in source:
            yield Path(os.path.abspath(os.path.expanduser(source)))


def _single_export_target(doc, fmt, raw):
    """Check the actual destination before passing it to either atomic writer."""
    import stat

    suffixes = {"jpeg": (".jpg", ".jpeg"), "tiff": (".tif", ".tiff")}.get(fmt, ("." + fmt,))
    try:
        raw = os.fspath(raw)
        if not isinstance(raw, str) or not os.path.basename(raw):
            raise ValueError("输出路径必须包含文件名")
        validate = getattr(_io_module("DOCIO"), "safe_path", None)
        path = Path(validate(raw) if validate else os.path.abspath(os.path.expanduser(raw)))
        if path.suffix.lower() not in suffixes or (os.name == "nt" and ":" in path.name):
            raise ValueError("导出 %s 必须使用 %s 扩展名，不能覆盖工程或原表" %
                             (fmt, " / ".join(suffixes)))
        try:
            info = path.lstat()
        except FileNotFoundError:
            info = None
        if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink > 1):
            raise ValueError("不能将目录、链接或特殊文件用作单图输出")
        # Imported file locators are canonical. Compare both the supplied name
        # and the destination behind any directory aliases, even for missing inputs.
        sources = set(_export_source_paths(doc))
        if sources and (path in sources or path.resolve() in sources):
            raise ValueError("导出目标与文档记录的输入来源重叠")
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        raise FigureInputError("INVALID_EXPORT_TARGET", "%s。请用 out_path 指定独立的图件文件。" % exc,
                               "out_path", "choose_export_path") from exc
    return str(path)


def _warm_pdf_platform():
    # PDFium's first import calls platform.system(). On Windows this can
    # block on system identification. Prime only the standard library cache.
    try:
        import platform
        platform.system()
    except Exception:
        pass  # Optional hint. Let the real import handle errors as usual.


def _start_pdf_platform_probe():
    if sys.platform != "win32" or "pypdfium2" in sys.modules:
        return None
    thread = threading.Thread(target=_warm_pdf_platform, name="first-pdf-platform")
    try:
        thread.start()
    except RuntimeError:
        return None  # Thread creation is optional for prefetch.
    return thread


def _render_for_export(doc, panel_id, fmt):
    """Overlap the first Node render with converter startup, never PDF operations."""
    if not _get_bridge().start_if_idle():
        return _render_svg(doc, panel_id=panel_id)
    if fmt == "svg":
        import export_bounds  # noqa: F401
        return _render_svg(doc, panel_id=panel_id)

    # Only immutable input goes to the renderer. Keep native libraries on
    # the caller thread. Always join before returning a result or an error.
    probe = _start_pdf_platform_probe()
    try:
        import export_bounds  # noqa: F401
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="first-svg") as pool:
            render = pool.submit(_render_svg, doc, panel_id=panel_id)
            try:
                from svg_export import _load_pdf_engine
                if probe is not None:
                    import ctypes.util  # noqa: F401  # Also needed by PDFium.
                    probe.join()
                    probe = None
                _load_pdf_engine()
            except (ImportError, OSError, RuntimeError):
                # Preserve the render error if both fail. Conversion will retry.
                pass
            return render.result()
    finally:
        if probe is not None:
            probe.join()


def tool_figure_export(a):
    doc = _require_doc(a)
    annotations = _check_pair_measurements(doc)
    fmt = str(a.get("format") or "").lower()
    if fmt not in ("png", "jpeg", "tiff", "pdf", "svg"):
        raise ToolError("format 必须是 png/jpeg/tiff/pdf/svg 之一")
    transparent = a.get("transparent", False)
    if not isinstance(transparent, bool):
        raise ToolError("transparent 必须是布尔值")
    if transparent and fmt != "png":
        raise ToolError("transparent=true 仅支持 PNG；%s 请显式设置 transparent=false 或省略" % fmt)
    errors = _validate_doc(doc)
    if errors:
        raise ToolError("文档结构校验未通过，已停止导出：" + "；".join(errors))
    dpi = _export_dpi(doc, a.get("dpi"))
    try:
        panel_id = _validate_export_panel(doc, a.get("panel_id"))
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    out_path = a.get("out_path")
    if out_path is not None:
        out_path = _single_export_target(doc, fmt, out_path)
    svg = _render_for_export(doc, panel_id, fmt)
    svg, size_mm, bounds, review = _export_review(svg, doc, panel_id, fmt, a)
    if out_path is None:
        suggested = _suggest_out_path(doc, "jpg" if fmt == "jpeg" else fmt, dpi, size_mm, panel_id)
        out_path = _single_export_target(doc, fmt, suggested)
    result = _write_rendered_export(doc, svg, fmt, dpi, out_path, size_mm, annotations,
                                    panel_id=panel_id, transparent=transparent)
    if a.get("layout_draft"):
        result.update(status="needs_layout_review", rendered_layout=review)
    if bounds and bounds["issues"]:
        result["export_bounds"] = bounds
    return result


def _export_dpi(doc, dpi_raw):
    canvas = doc.get("canvas", {})
    if dpi_raw in (None, ""):
        dpi_raw = canvas.get("dpi") or 300
    try:
        dpi = float(dpi_raw)
    except (TypeError, ValueError):
        raise ToolError("dpi 必须是数字，实际为 %r" % dpi_raw)
    if not math.isfinite(dpi) or dpi <= 0:
        raise ToolError("dpi 必须大于 0，实际为 %r" % dpi_raw)
    return dpi


def _write_rendered_export(doc, svg, fmt, dpi, supplied_path, size_mm, annotations, *,
                           panel_id=None, transparent=False, bundle_pdf=None):
    """Write a validated render. No caller-supplied SVG or cross-request cache."""
    out_path = supplied_path or _suggest_out_path(
        doc, fmt if fmt != "jpeg" else "jpg", dpi=dpi,
        size_mm=size_mm, panel_id=panel_id)
    out_path = os.path.expanduser(os.fspath(out_path))
    if fmt == "svg":
        p = Path(out_path)
        if p.parent and str(p.parent):
            os.makedirs(str(p.parent), exist_ok=True)
        _atomic_output(p, svg.encode("utf-8"))
    else:
        raster = _io_module("FIGRASTER")
        if not callable(getattr(raster, "export_svg", None)):
            raise ToolError("未找到 py/figraster.py（或其缺少 export_svg 函数），无法导出 %s。"
                            "请确认 v3-agent-plugin/py/figraster.py 存在。" % fmt)
        try:
            written = raster.export_svg(
                svg, doc, str(out_path), fmt, dpi=dpi,
                panel_id=panel_id, transparent=transparent, _bundle_pdf=bundle_pdf)
        except FigureInputError:
            raise
        except Exception as e:
            raise ToolError("导出 %s 失败：%s" % (fmt, e))
        out_path = str(written) if written else str(out_path)
    if not os.path.isfile(out_path):
        raise ToolError("导出后未找到文件：%s" % out_path)
    n_bytes = os.path.getsize(out_path)
    px_w = int(math.ceil(size_mm[0] * float(dpi) / 25.4))
    px_h = int(math.ceil(size_mm[1] * float(dpi) / 25.4))
    return {**({"annotations": annotations} if annotations["issues"] else {}),
            "ok": True, "path": os.path.abspath(out_path), "bytes": n_bytes,
            "px": {"width": px_w, "height": px_h}}


def tool_figure_review(a):
    doc = _require_doc(a)
    journal_preset = _journal_preset(a.get("journal_id")) if a.get("journal_id") else None
    if a.get("journal_id") and journal_preset is None:
        raise ToolError("未找到期刊预设：%s（可用 id 见 figure_journals）" % a.get("journal_id"))
    build_messages_only = a.get("build_messages_only") is True
    img = a.get("png_base64")
    if build_messages_only and img is not None:
        raise ToolError("build_messages_only=true 是 DSH host 的纯文本结构化审阅模式，"
                        "不能与 png_base64 同时使用")
    image_data_url = _validate_review_image(img) if img is not None else None
    # build_messages_only 与 model_response 同为 host 内部字段，不进公开 input_schema。
    if build_messages_only:
        check = bcall("presets.check", doc=doc)
        messages = bcall("ai.build_review_messages", doc=doc, image_data_url=None,
                         journal_preset=journal_preset, check_result=check)
        if not isinstance(messages, list) or not messages:
            raise ToolError("ai.build_review_messages 未返回非空 messages 数组")
        for index, message in enumerate(messages):
            if not isinstance(message, dict) or not isinstance(message.get("role"), str) \
                    or not isinstance(message.get("content"), str):
                raise ToolError("审阅 messages[%d] 必须包含字符串 role/content" % index)
        return {"ok": True, "messages": messages}
    # DSH host 侧已用 ctx.llm（harness 自带的 DeepSeek 连接）拿到模型响应，
    # 这里只负责把响应解析成结构化 items，不再需要插件自己持有 API key。
    if "model_response" in a:
        model_response = a["model_response"]
        if not isinstance(model_response, str) or not model_response.strip():
            raise ToolError("模型审阅结果为空，未改用其他模型")
        items = _parse_json_items(model_response)
        if isinstance(items, dict):
            items = items.get("items")
        if not isinstance(items, list):
            raise ToolError("模型审阅结果不是数组（model_response 无法解析为 items）")
        return {"ok": True, "items": items, "mode": "model", "via": "harness"}
    # The host already chose a text-only route. Do not even look up a key on
    # its fallback path. Direct MCP requests keep their existing behaviour.
    if not a.get("offline_only") and get_api_key():
        try:
            check = bcall("presets.check", doc=doc)
            messages = bcall("ai.build_review_messages", doc=doc, image_data_url=image_data_url,
                             journal_preset=journal_preset, check_result=check)
            content = _deepseek_chat(messages, image_data_url=image_data_url)
            items = _parse_json_items(content)
            if isinstance(items, dict):
                items = items.get("items", [])
            if not isinstance(items, list):
                raise ValueError("模型审阅结果不是数组")
            return {"ok": True, "items": items, "mode": "model"}
        except Exception as e:
            # 不打印 key；只记录失败原因后回退
            _log("figure_review 模型审阅失败，回退离线模式：%s: %s" % (e.__class__.__name__, e))
    res = bcall("ai.fallback_review", doc=doc, journal_preset=journal_preset)
    if isinstance(res, list):
        items, explanation = res, None
    elif isinstance(res, dict):
        items = res.get("items", res.get("result", []))
        explanation = res.get("explanation")
    else:
        items, explanation = [], None
    if not isinstance(items, list):
        items = []
    payload = {"ok": True, "items": items, "mode": "fallback"}
    if explanation:
        payload["explanation"] = explanation
    return payload


def tool_figure_history(a):
    doc = _require_doc(a)
    history = doc.get("history")
    if not isinstance(history, list):
        history = []
    mode = a.get("reply_mode", "full")
    if mode not in ("compact", "full"):
        raise ToolError("figure_history 的 reply_mode 只能是 compact 或 full")
    if mode == "full" and "before_rev" not in a:
        return {"ok": True, "history": history}

    before = a.get("before_rev")
    if "before_rev" in a and (type(before) is not int or before < 0):
        raise ToolError("before_rev 必须是非负整数，请原样传回 next_before_rev")
    # Revisions can start above 1 after pruning. Never treat rev as a list offset.
    prev = -1
    records = []
    for item in history:
        rev = item.get("rev") if isinstance(item, dict) else None
        if type(rev) is not int or rev <= prev:
            raise ToolError("历史版本号缺失、重复或乱序，无法分页。请去掉 before_rev 并用 reply_mode=full 核对原记录")
        prev = rev
        if before is None or rev < before:
            records.append(item)
    page = records[-20:]
    next_before = page[0]["rev"] if len(page) < len(records) else None
    if mode == "compact":
        def summarize(item):
            entry = {key: item[key] for key in (
                "rev", "ts", "label", "source", "base_rev", "kind", "revert_to", "revert_kind"
            ) if key in item}
            if item.get("checkpoint") is True:
                entry["checkpoint"] = True
            ops = item.get("ops", [])
            if not isinstance(ops, list) or any(
                    not isinstance(op, dict) or not isinstance(op.get("op"), str) for op in ops):
                raise ToolError("版本 %d 的操作记录异常，请用 reply_mode=full 核对原记录" % item["rev"])
            entry["operation_types"] = list(dict.fromkeys(op["op"] for op in ops))
            return entry
        page = [summarize(item) for item in page]
    meta = doc.get("meta") or {}
    origin = meta.get("history_origin") if isinstance(meta, dict) else None
    return {"ok": True, "reply_mode": mode, "history": page, "history_count": len(history),
            "origin_rev": origin.get("rev") if isinstance(origin, dict) else None,
            "next_before_rev": next_before}


def tool_figure_revert(a):
    doc = _require_doc(a)
    rev = a.get("rev")
    if not isinstance(rev, int) or isinstance(rev, bool) or rev < 0:
        raise ToolError("rev 必须是非负整数（目标版本号，见 figure_history）")
    work = doc if isinstance(doc.get("history"), list) else {**doc, "history": []}
    cur = _last_rev(work)
    if rev > cur:
        raise ToolError("目标版本不存在：%d（当前最新版本为 %d）" % (rev, cur))

    try:
        res = bcall("ops.revert", doc=work, rev=rev)
        content, _ = _as_doc_result(res, "ops.revert")
    except BridgeCallError as exc:
        meta = work.get("meta") if isinstance(work.get("meta"), dict) else {}
        origin = meta.get("history_origin") if isinstance(meta.get("history_origin"), dict) else {}
        origin_rev = origin.get("rev")
        if isinstance(origin_rev, int) and rev < origin_rev:
            raise ToolError(
                "无法回到版本 %d：该旧工程只从 rev %d 建立了恢复检查点，"
                "更早的日志缺少可精确回放的基线。当前文档未改变，请选择检查点或之后的版本。"
                % (rev, origin_rev)) from exc
        raise ToolError(
            "无法回到版本 %d：恢复检查点或历史重放失败：%s。"
            "当前文档未改变，请先导出工程备份并检查历史记录。"
            % (rev, str(exc))) from exc

    new_rev = _last_rev(content)
    _fill_sha256(content, new_rev)
    return {"ok": True, "doc": content}


def _expected_project_hash(a):
    if "expected_sha256" not in a:
        return None
    value = a["expected_sha256"]
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise FigureInputError("INVALID_PROJECT_SHA256", "expected_sha256 须为上次保存或读取工程返回的 64 位十六进制 project_sha256。",
                               "expected_sha256", "check_project_sha256")
    return value.lower()


@contextmanager
def _project_write_lock(path):
    """Coordinate conditional writers across atomic replacements, without a sidecar."""
    busy = "未能取得工程保存锁，请核对其他窗口和文件后重试。"
    if os.name != "nt":
        # Lock the directory, not the inode that os.replace will unlink.
        import fcntl
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ToolError(busy) from None
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)
        return

    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    api.CreateMutexW.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.ReleaseMutex.argtypes = api.CloseHandle.argtypes = [wintypes.HANDLE]
    target = os.path.normcase(os.path.realpath(path))
    handle = api.CreateMutexW(None, False, "Local\\FigureStudio-" + hashlib.sha256(os.fsencode(target)).hexdigest())
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        status = api.WaitForSingleObject(handle, 30000)
        if status not in (0, 0x80):  # acquired or abandoned, always recheck file bytes
            raise ToolError(busy)
        try:
            yield
        finally:
            api.ReleaseMutex(handle)
    finally:
        api.CloseHandle(handle)


def _check_project_base(path, expected):
    current = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                current.update(block)
    except FileNotFoundError:
        pass
    else:
        if current.hexdigest() == expected:
            return
    raise FigureInputError("PROJECT_CHANGED", "原工程已变更或不存在，未覆盖。请保留当前草稿，另存新路径或核对磁盘版本。勿自动换指纹重试。",
                           "path", "save_as_or_compare_project")


def tool_figure_save_project(a):
    doc = _require_doc(a)
    path = a.get("path")
    if not path:
        raise ToolError("缺少 path（工程文件保存路径）")
    digest = hashlib.sha256()
    try:
        expected = _expected_project_hash(a)
        create_only = a.get("create_only", False)
        if type(create_only) is not bool or (create_only and expected is not None):
            raise FigureInputError("INVALID_PROJECT_CONDITION", "create_only 须为布尔值，且仅新建时不能指定原版本。",
                                   "create_only", "check_project_sha256")
        if expected is None and not create_only:
            written = _save_project_file(doc, str(path), a.get("assets") or {}, on_bytes=digest.update)
        else:
            docio = _io_module("DOCIO")
            target = Path(os.path.abspath(os.path.expanduser(str(path))))
            if docio:
                target = Path(docio.safe_path(str(path), allowed_ext=(docio.PROJECT_EXT,)))
            if not create_only and not target.is_file():
                raise FigureInputError("PROJECT_CHANGED", "找不到原工程，未覆盖。请保留当前草稿并核对路径。",
                                       "path", "save_as_or_compare_project")
            with _project_write_lock(target):
                if create_only:
                    if os.path.lexists(target):
                        raise FigureInputError("PROJECT_CHANGED", "另存目标已存在，未覆盖。请选择新路径或读取目标核对版本。",
                                               "path", "save_as_or_compare_project")
                else:
                    _check_project_base(target, expected)
                written = _save_project_file(doc, str(target), a.get("assets") or {}, on_bytes=digest.update)
    except FigureInputError as e:
        return e.response
    return {"ok": True, "path": os.path.abspath(written), "project_sha256": digest.hexdigest()}


def tool_figure_load_project(a):
    path = a.get("path")
    if not path:
        raise ToolError("缺少 path（工程文件路径）")
    try:
        expected = _expected_project_hash(a)
    except FigureInputError as e:
        return e.response
    digest = hashlib.sha256()

    def verify(payload):
        # Hash the same immutable bytes we parse. Reopening by path could
        # silently accept a different branch with the same document ID and rev.
        digest.update(payload)
        if expected is not None and digest.hexdigest() != expected:
            raise FigureInputError("PROJECT_CHANGED", "工程文件与预期保存版本不符，已停止加载。请核对文件路径或找到原版本，勿自动改用新指纹。",
                                   "path", "locate_saved_project")

    try:
        loaded = _load_project_file(str(path), on_bytes=verify)
    except FigureInputError as e:
        return e.response
    doc = loaded.get("doc")
    history = loaded.get("history", doc.get("history", []) if isinstance(doc, dict) else [])
    if not isinstance(doc, dict) or "canvas" not in doc:
        raise ToolError("工程文件内容异常：未找到有效文档")
    return {"ok": True, "doc": doc, "history": history if isinstance(history, list) else [],
            "project_sha256": digest.hexdigest()}


def tool_figure_open_viewer(a):
    port = _VIEWER_PORT["value"]
    url = "http://127.0.0.1:%d/" % port
    if not _probe_viewer(port, verify_build=True):
        viewer_py = PLUGIN_DIR / "viewer.py"
        if not viewer_py.is_file():
            # viewer.py 随插件发布，是唯一查看器实现；缺失即安装不完整，
            # 不再回退到任何内置备用服务（其 /api/doc 无防护，已移除）。
            raise ToolError(
                "插件目录缺少 viewer.py（%s），无法启动可视化工作台；"
                "请检查插件安装完整性。" % viewer_py)
        cmd = [sys.executable, str(viewer_py), "--port", str(port)]
        flags = 0x00000008 | 0x08000000 if os.name == "nt" else 0  # DETACHED_PROCESS | CREATE_NO_WINDOW
        # stderr 落临时文件：导入失败/启动崩溃时就绪超时能带出真实原因。
        err_path = None
        try:
            import subprocess
            import tempfile
            err_file = tempfile.NamedTemporaryFile(
                mode="w+b", prefix="fig-viewer-", suffix=".log",
                delete=False)
            err_path = err_file.name
            subprocess.Popen(cmd, cwd=str(PLUGIN_DIR), stdout=subprocess.DEVNULL,
                             stderr=err_file, creationflags=flags)
            err_file.close()
        except Exception as e:
            if err_path:
                try:
                    os.unlink(err_path)
                except OSError:
                    pass
            raise ToolError("查看器进程启动失败：%s。请手动运行 python %s --port %d 查看输出。"
                            % (e, viewer_py, port))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if _probe_viewer(port, verify_build=True):
                break
            time.sleep(0.3)
        else:
            hint = ""
            if _VIEWER_IMPORT_ERROR["msg"]:
                hint += "同进程查看器启动错误：%s；" % _VIEWER_IMPORT_ERROR["msg"]
            if err_path:
                try:
                    tail = Path(err_path).read_bytes()[-2000:] \
                        .decode("utf-8", "replace").strip()
                    if tail:
                        hint += "查看器进程最近输出：\n%s\n" % tail
                except OSError:
                    pass
            raise ToolError("查看器未能在 10 秒内就绪（端口 %d）。%s"
                            "请手动运行 python %s --port %d 查看输出。"
                            % (port, hint, viewer_py, port))
        if err_path:
            try:
                os.unlink(err_path)
            except OSError:
                pass  # Windows 上子进程仍持句柄时删除失败，留在临时目录无妨
    if a.get("doc") is not None:
        _push_doc_to_viewer(port, a["doc"])
    from urllib.parse import urlencode
    query = urlencode(dict(expect=VERSION, expect_build=BUILD["build_id"],
                           expect_protocol=BUILD["build_protocol"]))
    return {"ok": True, "url": url + "?" + query, **BUILD}


# ---------------------------------------------------------------------------
# 科学论证合同（figure_scientific_contract / figure_scientific_audit）
#
# 真实统计数据唯一来源是各 chart 元素的 chart.statistics；合同的 statistics
# 映射仅是提交/展示载体，桥端 FigOps.set_scientific_contract 应用时逐条写入
# 对应 chart 并不在 meta 留镜像。查询响应里的 statistics 同样由 chart 派生。
# ---------------------------------------------------------------------------

_CONTRACT_EMPTY = {
    "schema_version": 1,
    "results_question": None,
    "figure_claim": None,
    "falsifier": None,
    "archetype": None,
    "hero_panel": None,
    "panels": [],
    "statistics": {},
}


def _derive_contract_view(doc):
    """合同查询视图：空轮廓为默认（结构一致），statistics 由 chart 派生。"""
    meta = doc.get("meta") or {}
    stored = meta.get("scientific_contract")
    view = dict(_CONTRACT_EMPTY)
    view["statistics"] = {}
    if isinstance(stored, dict):
        for k in ("schema_version", "results_question", "figure_claim", "falsifier",
                  "archetype", "hero_panel", "panels"):
            if k in stored:
                view[k] = stored[k]
    for el in doc.get("elements") or []:
        if not isinstance(el, dict) or el.get("type") != "chart":
            continue
        chart = el.get("chart") or {}
        stats = chart.get("statistics")
        if isinstance(stats, dict) and stats:
            view["statistics"][el.get("id")] = stats
    return view


def _chart_statistics_map(doc):
    out = {}
    for el in doc.get("elements") or []:
        if not isinstance(el, dict) or el.get("type") != "chart":
            continue
        stats = (el.get("chart") or {}).get("statistics")
        if isinstance(stats, dict) and stats:
            out[el.get("id")] = stats
    return out


def tool_figure_scientific_contract(a):
    doc = _require_doc(a)
    contract = a.get("contract")
    if not isinstance(contract, dict) or not contract:
        # 只读查询：不写历史、不修改 doc
        return {
            "ok": True,
            "contract": _derive_contract_view(doc),
            "statistics": _chart_statistics_map(doc),
            "doc": doc,
        }
    source = a.get("source") if a.get("source") in ("user", "ai") else "user"
    # 应用经桥 FigOps.set_scientific_contract（校验 + 撤销语义在内核内）；
    # 变更前文档先留底，供 _record_history 建立可重放的初始版本
    pre_doc = json.loads(json.dumps(doc, ensure_ascii=False))
    res = bcall("science.apply_contract", doc=doc, input=contract)
    doc2, extra = _as_doc_result(res, "science.apply_contract")
    warnings = extra.get("warnings") or []
    # server 记一条 set_scientific_contract 历史，保证任何修改可 trace
    op = {"op": "set_scientific_contract", "contract": contract}
    doc2 = _record_history(doc2, [op], "更新科学论证合同", source, pre_doc=pre_doc)
    return {
        "ok": True,
        "doc": doc2,
        "contract": _derive_contract_view(doc2),
        "warnings": warnings,
    }


def tool_figure_scientific_audit(a):
    doc = _require_doc(a)
    res = bcall("science.audit", doc=doc)
    if not isinstance(res, dict):
        raise ToolError("桥调用 science.audit 返回结果格式异常")
    review = _review_rendered_document(doc)
    ok = bool(res.get("ok")) and review["ok"]
    payload = {
        **review,
        "ok": ok,
        "scientific_ready": (ok and bool(res.get("scientific_ready"))
                             and review.get("annotations", {}).get("status") != "needs_review"),
        "coverage": res.get("coverage") or {},
        "warnings": (res.get("warnings") or []) + review["warnings"],
    }
    if res.get("checks") is not None:
        payload["checks"] = res.get("checks")
    return payload


def tool_figure_schematic(a):
    contract = a.get("contract")
    if not isinstance(contract, dict):
        raise ToolError("contract 必须是包含显式 nodes/relations/sources 的对象；不会从名称臆造科学内容")
    preview = a.get("preview", False)
    if not isinstance(preview, bool):
        raise ToolError("preview 必须是布尔值")
    if a.get("doc") is not None:
        doc = _require_doc(a)
    else:
        doc, _ = _as_doc_result(bcall("doc.create"), "doc.create")
    built = bcall("diagram.build", doc=doc, spec=contract)
    if not isinstance(built, dict) or not isinstance(built.get("doc"), dict):
        raise ToolError("实体关系构建器返回格式异常，未提交修改")
    contract_id = built["doc"].get("meta", {}).get("diagrams", {})
    contract_id = next(iter(contract_id), contract.get("id") or "schematic")
    op = {"op": "apply_schematic", "contract": contract}
    committed, applied = _apply_ops_with_history(
        doc, [op], "实体—关系示意图（用户显式合同）", a.get("source") or "user")
    if not applied:
        committed = built["doc"]
    diagram_meta = committed.get("meta", {}).get("diagrams", {}).get(contract_id) or {}
    review_meta = diagram_meta.get("scientific_review") or {}
    result = {
        "ok": True, "doc": committed, "applied": applied,
        "warnings": built.get("warnings") or [],
        "diagram": diagram_meta or None,
        "status": "ready_for_structural_export",
        "scientific_validation": "not_performed",
        "human_review": review_meta.get("user_review_record"),
    }
    if preview:
        result["svg"] = _render_svg(committed)
    return result


def _diagram_lineage(doc):
    diagrams = []
    metadata = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    raw = metadata.get("diagrams") if isinstance(metadata.get("diagrams"), dict) else {}
    by_id = {key: [] for key in raw}
    for element in doc.get("elements") or []:
        if not isinstance(element, dict):
            continue
        diagram_id = element.get("diagram_id") or element.get("diagramId")
        if diagram_id not in by_id:
            continue
        by_id[diagram_id].append({
            "element_id": element.get("id"), "type": element.get("type"),
            "parent_id": element.get("parent_id"),
            "node_id": element.get("diagramNodeId"),
            "semantic_relation": element.get("semantic_relation"),
            "connector_relation": element.get("relation"),
            "evidence": element.get("evidence") or element.get("source_refs") or [],
            "source_claim": element.get("source_claim") or "user_provided_unverified",
        })
    for diagram_id, meta in raw.items():
        diagrams.append({
            "id": diagram_id,
            "metadata": meta,
            "element_lookup": by_id.get(diagram_id) or [],
            "sources": meta.get("sources") or [],
            "warnings": meta.get("warnings") or [],
            "status": "provided_unverified" if meta.get("sources") else "partial_missing_sources",
            "human_review": None,
        })
    return diagrams


def _compare_imported_chart_values(doc, report):
    for record in report.get("charts") or []:
        if not isinstance(record, dict):
            continue
        element = next((item for item in doc.get("elements") or []
                        if isinstance(item, dict) and item.get("type") == "chart"
                        and item.get("id") == record.get("element_id")), None)
        data = ((element or {}).get("chart") or {}).get("data") or {}
        inline = data.get("inline") if isinstance(data.get("inline"), dict) else None
        source_info = data.get("source_info") if isinstance(data.get("source_info"), dict) else {}
        expected = source_info.get("value_fingerprint")
        comparison = {"status": "not_recorded", "value_matches_import": None,
                      "current_value_sha256": None, "imported_value_sha256": None,
                      "basis": "canonical columns/rows values, not source location"}
        if inline is not None:
            comparison["current_value_sha256"] = _table_value_sha256(inline)
        if isinstance(expected, dict) and isinstance(expected.get("sha256"), str) \
                and re.fullmatch(r"[0-9a-fA-F]{64}", expected["sha256"]) and inline is not None:
            imported_hash = expected["sha256"].lower()
            comparison["imported_value_sha256"] = imported_hash
            if comparison["current_value_sha256"] != imported_hash and _legacy_table_sha256(inline) == imported_hash:
                # Prior Python exports used json.dumps (e.g. 1e-05 instead of 0.00001).
                # Only accept an exact digest of the current values, never a tolerance.
                comparison.update(current_value_sha256=imported_hash, basis="legacy Python columns/rows JSON")
            matches = comparison["current_value_sha256"] == imported_hash \
                and _json_deep_equal(inline.get("columns"), expected.get("columns")) \
                and len(inline.get("rows") or []) == expected.get("row_count")
            comparison.update({
                "status": "match" if matches else "mismatch",
                "value_matches_import": matches,
            })
            if not matches:
                issue = {
                    "code": "IMPORTED_VALUES_CHANGED",
                    "message": "chart 当前 columns/rows 与导入时值指纹不符；source locator 相同也不能替代值比较",
                    "element_id": record.get("element_id"), "severity": "error",
                    "current_value_sha256": comparison["current_value_sha256"],
                    "imported_value_sha256": imported_hash,
                }
                record.setdefault("issues", []).append(dict(issue))
                report.setdefault("issues", []).append(issue)
        if record.get("element_id") in ("plot-a", "plot-b"):
            from pair_review import pair_source_issue
            issue = pair_source_issue(doc.get("meta"), record["element_id"], data)
            if issue:
                record.setdefault("issues", []).append(dict(issue))
                report.setdefault("issues", []).append(issue)
        record["value_comparison"] = comparison
        if isinstance(record.get("source"), dict):
            record["source"]["value_comparison"] = dict(comparison)
    issues = report.get("issues") or []
    report["issue_count"] = len(issues)
    report["error_count"] = sum(1 for issue in issues
                                if isinstance(issue, dict) and issue.get("severity") == "error")
    report["warning_count"] = report["issue_count"] - report["error_count"]


def _annotate_workbook_matches(data, info, matches):
    header, sheet, gaps = info.get("header_row"), info.get("sheet_name"), info.get("row_gaps")
    if (type(header) is not int or header < 1 or not isinstance(sheet, str) or not sheet
            or not isinstance(gaps, list) or info.get("selected_worksheet", sheet) != sheet):
        return
    n = len(data["inline"]["rows"])
    cells = None
    if "source_cells" in data or "transform" in info:
        # Pair charts have one inline row per group and X, and may reorder
        # groups. Their explicit source_cells refer to 1-based input records.
        cells, original = data.get("source_cells"), info.get("original_fingerprint")
        if (info.get("transform") not in ("wide to long", "group mean and sample SD")
                or not isinstance(cells, list) or len(cells) != n or not isinstance(original, dict)):
            return
        n = original.get("row_count")
        if type(n) is not int or n < 1:
            return
    # Validate once per chart, never interpolate across an inconsistent gap.
    prev, offset = -1, header + 1
    for gap in gaps:
        if (not isinstance(gap, list) or len(gap) != 2 or any(type(v) is not int for v in gap)
                or not prev < gap[0] < n or gap[1] - gap[0] <= offset):
            return
        prev, offset = gap[0], gap[1] - gap[0]
    if n - 1 + offset > (65536 if info.get("format") == "xls" else 1048576):
        return
    for match in matches:
        i = match.get("source_row")
        if type(i) is not int or i < 0:
            continue
        if cells is not None:
            cell = cells[i] if i < len(cells) else None
            if not isinstance(cell, dict) or type(cell.get("row")) is not int:
                continue
            i = cell["row"] - 1
        if 0 <= i < n:
            pos = bisect_right(gaps, [i + 1])
            base, row = gaps[pos - 1] if pos else (0, header + 1)
            match.update(sheet_name=sheet, sheet_row=row + i - base)


def _add_sheet_rows(doc, report, lookup):
    """Only project saved workbook addresses when the inline values still match."""
    matches = (lookup or {}).get("matches") or []
    if not matches:
        return
    grouped = collections.defaultdict(list)
    for match in matches:
        grouped[match.get("element_id")].append(match)
    verified = {c.get("element_id") for c in report["charts"]
                if c.get("value_comparison", {}).get("value_matches_import") is True
                and not any(issue.get("code") == "PAIR_SOURCE_CHANGED" for issue in c.get("issues", []))}
    elements = [el for el in doc["elements"] if el.get("type") == "chart"]
    counts = collections.Counter(el.get("id") for el in elements)
    for element in elements:
        key = element.get("id")
        if not key or key not in grouped or key not in verified or counts[key] != 1:
            continue
        data = (element.get("chart") or {}).get("data") or {}
        info = data.get("source_info")
        if isinstance(info, dict) and info.get("kind") == "workbook":
            _annotate_workbook_matches(data, info, grouped[key])


def tool_figure_lineage(a):
    doc = _require_doc(a)
    query = a.get("lookup")
    if query is not None and not isinstance(query, dict):
        raise ToolError("lookup 必须是 {element_id?,source_row?} 对象；source_row 从 0 开始")
    mode = a.get("reply_mode", "full")
    if mode not in ("compact", "full"):
        raise ToolError("figure_lineage 的 reply_mode 只能是 compact 或 full")
    options = {"query": query} if query is not None else {}
    if mode == "compact":
        options["reply_mode"] = mode
    report = bcall("lineage.audit", doc=doc, **options)
    if not isinstance(report, dict):
        raise ToolError("lineage.audit 返回结构异常")
    report = dict(report)
    lookup = report.pop("lookup", None)
    if query is not None and not isinstance(lookup, dict):
        raise ToolError("lineage.audit 未返回请求的 lookup")
    _compare_imported_chart_values(doc, report)
    _add_sheet_rows(doc, report, lookup)
    diagrams = _diagram_lineage(doc)
    report["schema_version"] = "figure-lineage/1.0"
    report["scope"] = "structured_figure"
    report["diagrams"] = diagrams
    history = [item for item in doc.get("history") or [] if isinstance(item, dict)]
    if mode == "compact":
        report["history_count"] = len(history)
        report["detail_hint"] = "单行用 lookup={element_id,source_row}（0 起始），完整明细用 reply_mode=full"
    else:
        report["history"] = [
            {key: item.get(key) for key in ("rev", "ts", "label", "source", "base_rev", "doc_sha256")}
            for item in history
        ]
    report["status"] = "issues_found" if report.get("error_count") else (
        "partial_missing_sources" if any(d["status"].startswith("partial") for d in diagrams)
        or report.get("issues") else "provided_unverified")
    report["complete"] = False
    report["scientific_validation"] = "not_performed"
    report["human_visual_review"] = None
    report["limitations"] = list(report.get("limitations") or []) + [
        "实体的 locator、字段映射、行号和版本仅支持复核，不证明来源真实性或科学结论。",
        "本地 audit、SVG 文本和导出解码结果不是逐面板真实人类科学/视觉复核。",
    ]
    report["lookup"] = lookup if query is not None else {"status": "not_requested"}
    return {"ok": True, **report}


_SECRET_KEY = re.compile(r"(?:api[_-]?key|authorization|access[_-]?token|secret)", re.I)
_BUNDLE_EXTENSIONS = {"svg": "svg", "png": "png", "pdf": "pdf", "tiff": "tiff", "tif": "tiff", "project": "figureproj.json"}


def _redact_secrets(value):
    if isinstance(value, list):
        return [_redact_secrets(item) for item in value]
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _SECRET_KEY.search(str(key)) else _redact_secrets(item)
            for key, item in value.items()
        }
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise ToolError("output_contract 必须是可以 JSON 编码的公开字段；不支持二进制、函数或对象")


def _bundle_directory(value):
    if not isinstance(value, str) or not value.strip():
        raise ToolError("output_directory 必须是非空的真实输出目录，不能省略或自动写到工程目录")
    if "\x00" in value:
        raise ToolError("output_directory 含非法 NUL")
    path = Path(value).expanduser().resolve()
    if path.exists() and not path.is_dir():
        raise ToolError("actual output_directory 已存在但不是目录：%s" % path)
    try:
        path.mkdir(parents=True, exist_ok=True)
        if any(path.iterdir()):
            raise ToolError("交付目录已有文件，请指定新目录或空目录，保留原工程和上次交付。")
    except OSError as exc:
        raise ToolError("无法创建 actual output_directory：%s" % exc) from exc
    return str(path)


def _bundle_sources(raw):
    records, warnings, hashed_paths = [], [], {}
    if raw is None or raw == []:
        warnings.append("SOURCE_MISSING: 未给出论文或原始数据 input_source；不声称读过原文或验证内容。")
        return records, [{"code": "SOURCE_MISSING", "message": warnings[-1]}]
    items = raw if isinstance(raw, list) else [raw]
    for index, item in enumerate(items):
        if isinstance(item, str):
            item = {"path": item}
        if not isinstance(item, dict):
            raise ToolError("input_source[%d] 必须是路径或对象" % index)
        record = _redact_secrets(item)
        path = item.get("path")
        record.update({"input_index": index, "status": "missing", "actual_sha256": None,
                       "content_copied": False, "fetch_status": "not_attempted_local_only",
                       "hash_match": None})
        if not isinstance(path, str) or not path.strip():
            record["status"] = "locator_only_unverified"
            record["error"] = "未见本地 source 文件，未执行 fetch"
            records.append(record)
            continue
        candidate = Path(path).expanduser()
        record["path"] = str(candidate)
        try:
            resolved = str(candidate.resolve())
            if resolved in hashed_paths:
                actual_hash, size = hashed_paths[resolved]
            else:
                with candidate.open("rb") as stream:
                    digest = hashlib.sha256()
                    size = 0
                    while True:
                        chunk = stream.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        digest.update(chunk)
                actual_hash = digest.hexdigest()
                hashed_paths[resolved] = (actual_hash, size)
            record.update({"path": resolved, "status": "available_unverified",
                           "actual_sha256": actual_hash, "bytes": size})
            declared = item.get("sha256")
            if declared is not None:
                normalized = declared.strip().lower() if isinstance(declared, str) else ""
                normalized = normalized[7:] if normalized.startswith("sha256:") else normalized
                record["declared_sha256"] = normalized or None
                record["hash_match"] = bool(normalized) and normalized == actual_hash
                if not record["hash_match"]:
                    record["status"] = "hash_mismatch"
                    record["uncertainty"] = "调用方声明 hash 缺失、格式非法或与实际文件不一致；不标成 verified"
        except FileNotFoundError:
            record["error"] = "文件不存在，未执行 fetch"
        except OSError as exc:
            record["error"] = "文件不可读：%s" % exc
        records.append(record)
    for record in records:
        if record["status"] != "available_unverified":
            warnings.append("来源 %s 状态为 %s；保留缺口不补造材料。" %
                            (record.get("path") or record.get("locator") or record["input_index"], record["status"]))
    return records, [{"code": "SOURCE_INCOMPLETE", "message": message} for message in warnings]


def _bundle_export_requests(contract):
    raw = contract.get("export_formats")
    if raw is None:
        raw = contract.get("formats", contract.get("exports", contract.get("artifacts")))
    if raw is None:
        raw = contract.get("previews", contract.get("deliverables", ["svg", "png", "pdf", "tiff"]))
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, list):
        raise ToolError("output_contract 的 formats/export_formats/exports/artifacts 必须是字符串、对象或数组")
    requests, disabled = [], []
    names = set()
    for item in raw:
        if isinstance(item, str):
            item = {"format": item}
        if not isinstance(item, dict):
            raise ToolError("导出请求必须是格式字符串或对象")
        entry = dict(item)
        extension = entry.get("format", entry.get("ext", entry.get("extension")))
        supplied_name = entry.get("filename", entry.get("file_name", entry.get("name")))
        if extension is None:
            if not isinstance(supplied_name, str):
                raise ToolError("导出请求需要 format/extension/ext，或带扩展名的 filename")
            extension = Path(supplied_name).suffix
        extension = str(extension).lower().lstrip(".")
        canonical = _BUNDLE_EXTENSIONS.get(extension, extension)
        if canonical == "jpg":
            canonical = "jpeg"
        if canonical in ("figureproj.json", "lineage", "result", "manifest", "unknown"):
            continue
        filename = supplied_name if supplied_name is not None else "figure." + canonical
        request_error = None
        if not isinstance(filename, str) or not filename.strip() or filename in (".", "..") \
                or filename != Path(filename).name or Path(filename).is_absolute() \
                or filename.endswith((".", " ")) \
                or any(char in filename for char in ("/", "\\", ":", "\x00")) \
                or any(ord(char) < 32 for char in filename):
            request_error = "导出 filename 必须是目标目录内的单个文件名，不得含路径或控制字符"
            filename = "blocked." + (canonical if re.fullmatch(r"[a-z0-9]+", canonical) else "unknown")
        elif filename.lower() in ("result.json", "manifest.json", "lineage.json",
                                  "figure.figureproj.json"):
            request_error = "导出 filename 与交付包保留文件冲突：%s" % filename
        elif Path(filename).suffix and _BUNDLE_EXTENSIONS.get(
                Path(filename).suffix.lower().lstrip("."), Path(filename).suffix.lower().lstrip(".")) != canonical \
                and not (canonical == "jpeg" and Path(filename).suffix.lower() == ".jpg"):
            request_error = "导出 filename 扩展名与实际请求格式 %s 不符" % canonical
        base, suffix = Path(filename).stem, Path(filename).suffix
        unique = filename
        sequence = 2
        # Different spellings can refer to one file on a case-insensitive volume.
        while unique.casefold() in names:
            unique = "%s-%d%s" % (base, sequence, suffix)
            sequence += 1
        names.add(unique.casefold())
        requests.append({"format": canonical, "dpi": entry.get("dpi"), "filename": unique,
                         "request_error": request_error, "contract": entry})
    if not requests and not disabled:
        requests.append({"format": "svg", "dpi": None, "filename": "figure.svg", "contract": {}})
    return requests


def _bundle_output_path(output_dir, filename):
    output_root = Path(output_dir).resolve()
    candidate = (output_root / filename).resolve()
    try:
        contained = candidate.parent == output_root and os.path.commonpath(
            [str(output_root), str(candidate)]) == str(output_root)
    except ValueError:
        contained = False
    if not contained:
        raise ToolError("导出路径越出 actual output_directory，已拒绝")
    return candidate


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _bundle_json_bytes(result):
    return (json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf8")


def _write_bundle_json(path, result):
    _atomic_output(Path(path), _bundle_json_bytes(result))
    return str(path)


def _verify_bundle_artifact(path, format_name, dpi, size_mm):
    if format_name == "svg":
        import xml.etree.ElementTree as ET
        root = ET.parse(path).getroot()
        if root.tag.rsplit("}", 1)[-1].lower() != "svg":
            raise ToolError("SVG 实际解码失败")
        from svg_export import _root_geometry
        width, height, view = _root_geometry(root)
        if (not view or any(abs(a - b) > 0.001 for a, b in
                            zip((width, height, *view), (*size_mm, 0, 0, *size_mm)))):
            raise ToolError("SVG 物理尺寸或 viewBox 与整图画布不符")
        return {"decoded": True, "format": "svg", "mime_type": "image/svg+xml",
                "text_elements": len(root.findall(".//{http://www.w3.org/2000/svg}text"))}
    if format_name in ("png", "jpeg", "tiff"):
        from PIL import Image
        from svg_export import _pixel_size
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            actual_format = str(image.format or "").lower()
            if actual_format != format_name:
                raise ToolError("扩展名 %s 与实际解码格式 %s 不符" % (format_name, image.format))
            if image.width <= 0 or image.height <= 0:
                raise ToolError("位图实际尺寸无效")
            actual_dpi = image.info.get("dpi")
            if actual_dpi is None and format_name == "tiff":
                # XResolution / YResolution, in inches or centimetres.
                scale = {2: 1.0, 3: 2.54}.get(image.tag_v2.get(296))
                if scale and all(key in image.tag_v2 for key in (282, 283)):
                    actual_dpi = tuple(float(image.tag_v2[key]) * scale for key in (282, 283))
            if not actual_dpi or len(actual_dpi) < 2:
                raise ToolError("位图缺少实际 DPI 元数据")
            decoded_dpi = [float(value) for value in actual_dpi[:2]]
            if not all(math.isfinite(value) and value > 0 for value in decoded_dpi):
                raise ToolError("位图实际 DPI 必须是有限正数")
            if dpi is not None and any(abs(value - float(dpi)) > 0.05 for value in decoded_dpi):
                raise ToolError("位图实际 DPI %r 与请求 %r 不符" % (decoded_dpi, dpi))
            expected_size = _pixel_size(*size_mm, dpi)
            if image.size != expected_size:
                raise ToolError("位图实际尺寸 %r 与画布和 DPI 要求的 %r 像素不符" %
                                (image.size, expected_size))
            mime_type = {"png": "image/png", "jpeg": "image/jpeg",
                         "tiff": "image/tiff"}[actual_format]
            return {"decoded": True, "format": actual_format, "mime_type": mime_type,
                    "px": [image.width, image.height], "dpi": decoded_dpi, "mode": image.mode}
    import pypdfium2
    if format_name != "pdf":
        raise ToolError("没有 %s 格式的真实解码器，不能标记导出成功" % format_name)
    pdf = pypdfium2.PdfDocument(os.fspath(path))
    try:
        if len(pdf) < 1:
            raise ToolError("PDF 没有页面")
        boxes = [list(pdf[index].get_mediabox()) for index in range(len(pdf))]
        texts = [pdf[index].get_textpage().get_text_range().strip()
                 for index in range(len(pdf))]
        if not any(texts):
            raise ToolError("PDF 没有可独立提取的文本")
        expected = [round(size_mm[0] * 72 / 25.4, 1), round(size_mm[1] * 72 / 25.4, 1)]
        actual_page = [round(boxes[0][2] - boxes[0][0], 1), round(boxes[0][3] - boxes[0][1], 1)]
        if any(abs(a - b) > 0.2 for a, b in zip(actual_page, expected)):
            raise ToolError("PDF 实际 MediaBox %r 与 SVG 尺寸 %r 不符" % (actual_page, expected))
        return {"decoded": True, "format": "pdf", "mime_type": "application/pdf",
                "pages": len(pdf), "media_box": boxes[0], "text_available": True}
    finally:
        pdf.close()


def _verify_bundle_json_artifact(path, kind):
    def invalid_constant(value):
        raise ValueError("非法 JSON 数字：" + value)
    with open(path, "r", encoding="utf-8") as stream:
        decoded = json.load(stream, parse_constant=invalid_constant)
    if not isinstance(decoded, dict):
        raise ToolError("%s 实际 JSON root 不是对象" % kind)
    if kind == "figureproj.json":
        if decoded.get("format") != "figure-project" \
                or not isinstance(decoded.get("doc"), dict) \
                or not isinstance(decoded.get("assets"), dict):
            raise ToolError("可编辑工程实际 JSON 结构不符")
    elif decoded.get("schema_version") != "figure-lineage/1.0" \
            or not isinstance(decoded.get("charts"), list):
        raise ToolError("lineage 实际 JSON 结构不符")
    return {"decoded": True, "format": kind, "mime_type": "application/json"}


def _bundle_stamp(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _recheck_bundle_files(result):
    """Compare the final files with what was read or decoded earlier in the run."""
    seen, stamps = {}, {}
    # Sources are the files most likely to be saved concurrently. Check them
    # after the potentially large output files, immediately before commit.
    for entry in result["artifacts"] + result["sources"]:
        is_source = "input_index" in entry
        expected = entry.get("actual_sha256" if is_source else "sha256")
        if not expected and is_source:
            continue  # Missing sources already prevent ready_for_review.
        path = Path(entry["path"])
        role = "来源" if is_source else "产物"
        if path not in seen:
            try:
                stamps[path] = _bundle_stamp(path)
                seen[path] = _sha256_file(path)
            except OSError as exc:
                raise ToolError(f"交付前复核失败，{role}文件 {path.name} 无法读取，请核对后重新导出。") from exc
        if seen[path] != expected:
            raise ToolError(f"交付前复核失败，{role}文件 {path.name} 已变化，请核对后重新导出。")
    return stamps


def _confirm_bundle_json(path, record):
    try:
        if _sha256_file(path) != hashlib.sha256(_bundle_json_bytes(record)).hexdigest():
            raise ToolError(f"交付复核失败，{path.name} 内容已变化，请重新导出。")
    except OSError as exc:
        raise ToolError(f"交付复核失败，{path.name} 无法读取，请重新导出。") from exc


def _commit_bundle_marker(marker, record, manifest_path, manifest):
    """Pin the manifest too, without listing it as its own artifact."""
    expected = dict(path=str(manifest_path), sha256=hashlib.sha256(_bundle_json_bytes(manifest)).hexdigest())
    stamps = _recheck_bundle_files(dict(sources=record["sources"],
                                        artifacts=[*record["artifacts"], expected]))
    _write_bundle_json(marker, record)
    # Catch loss/replacement during the last atomic write. Do not hash large
    # exports a second time on the successful path.
    _confirm_bundle_json(marker, record)
    try:
        for path, stamp in stamps.items():
            if _bundle_stamp(path) != stamp:
                raise ToolError(f"交付复核失败，{path.name} 已变化，请重新导出。")
    except OSError as exc:
        raise ToolError(f"交付复核失败，{path.name} 无法读取，请重新导出。") from exc
    return [item["name"] for item in record["artifacts"]] + [manifest_path.name, marker.name]


def _surviving_artifacts(artifacts):
    """Only list intact recovery files after a failed commit."""
    valid = []
    for entry in artifacts:
        try:
            if _sha256_file(Path(entry["path"])) == entry["sha256"]:
                valid.append(entry)
        except OSError:
            continue
    return valid


def _declares_bundle_file(key, value):
    # Caller-defined metadata is normally echoed. A requested output (including
    # nested filenames) must never be promoted into the actual inventory.
    name = re.sub(r"([a-z])([A-Z])", r"\1_\2", str(key)).lower().replace("-", "_")
    if re.search(r"(?:^|_)(?:paths?|files?|file_?names?|scripts?|outputs?|deliverables?|dir|directory)$", name):
        return True
    if isinstance(value, str) and re.search(r"(?:[/\\][^/\\]+\.\w+|\.py)$", value, re.I):
        return True
    if isinstance(value, dict):
        return any(_declares_bundle_file(k, v) for k, v in value.items())
    if isinstance(value, list):
        return any(_declares_bundle_file("", item) for item in value)
    return False


def tool_figure_export_bundle(a, *, preflight_pair=False, defer_ready=False):
    doc = _require_doc(a)
    annotations = _check_pair_measurements(doc)
    # A pair with no room for its legend must fail before creating any files.
    # Render the final document here once. Never accept SVG from tool arguments.
    svg = None
    if preflight_pair:
        from pair_data import render_pair_svg
        svg = render_pair_svg(sys.modules[__name__], doc)
    output_dir = Path(_bundle_directory(a.get("output_directory")))
    contract = a.get("output_contract", {})
    if not isinstance(contract, dict):
        raise ToolError("output_contract 必须是对象；所有原始字段会在公开字段范围内保留")
    if not isinstance(a.get("input_source", []), (str, dict, list)):
        raise ToolError("input_source 必须是路径、对象或数组")
    requests = _bundle_export_requests(contract)
    sources, source_warnings = _bundle_sources(a.get("input_source"))
    result = _redact_secrets(contract)
    declared = {k: v for k, v in result.items()
                if k in ("ok", "output_contract", "exports", "previews", "artifacts")
                or (k not in ("case_id", "uncertainty") and _declares_bundle_file(k, v))}
    if declared:
        for key in declared:
            del result[key]
        result["output_contract"] = declared
    native_uncertainty = result.get("uncertainty")
    if native_uncertainty is not None and not isinstance(native_uncertainty, (list, str, dict)):
        raise ToolError("output_contract.uncertainty 必须是列表、字符串、对象或 null")
    if native_uncertainty is not None and not isinstance(native_uncertainty, list):
        result["audit_uncertainty"] = []
    elif isinstance(native_uncertainty, list):
        result["audit_uncertainty"] = native_uncertainty
    else:
        result["uncertainty"] = []
        result["audit_uncertainty"] = result["uncertainty"]

    def add_uncertainty(message):
        result["audit_uncertainty"].append(message)

    result.update({
        "case_id": _redact_secrets(a.get("case_id", result.get("case_id"))),
        "version": "1.0", "bundle_schema_version": "1.0",
        **BUILD,
        "status": "partial", "source": sources, "sources": sources,
        "changes": [], "checks": [], "artifacts": [], "errors": [],
        "output_directory": str(output_dir),
        "human_review": _redact_secrets(a.get("human_review")) if a.get("human_review") is not None else None,
        "ui_native_result_status": _redact_secrets(
            a.get("ui_native_result_status", "not_observed")),
        "model": {"id": a.get("model_id") if isinstance(a.get("model_id"), str) and a.get("model_id") else None,
                  "config": _redact_secrets(a.get("model_config")) if isinstance(a.get("model_config"), dict) else None},
        "limitations": ["不读取论文正文或执行来源中的代码；input_source 只核对文件存在性和 SHA-256，不默认复制原文。",
                        "可编辑 SVG 与导出解码检查不证明科学正确性或真实人类视觉复核。"],
    })
    if annotations["status"] != "not_applicable":
        result["checks"].append({"name": "pair_annotations", "status": annotations["status"],
                                 "issues": annotations["issues"]})
        for item in annotations["issues"]:
            add_uncertainty(item["element_id"] + " " + item["message"])
    if not result["human_review"]:
        add_uncertainty("未提供真实人类科学/视觉复核记录；不得将自动检查视为验收。")
    for source_warning in source_warnings:
        add_uncertainty(source_warning["message"])
    result["checks"].append({"name": "source_file_presence_and_hash", "status": "partial" if source_warnings else "files_available_unverified"})
    result_path = _bundle_output_path(output_dir, "result.json")
    manifest_path = _bundle_output_path(output_dir, "manifest.json")
    lineage_path = _bundle_output_path(output_dir, "lineage.json")
    project_path = _bundle_output_path(output_dir, "figure.figureproj.json")

    def persist(*, final=False, repair=False):
        # result.json is the commit marker. Never mark it ready before its
        # manifest or while the paired recipe still has checks to perform.
        snapshot = {**result, "status": "partial"} if defer_ready else result
        manifest = {k: v for k, v in snapshot.items() if k != "output_contract"}
        _write_bundle_json(manifest_path, manifest)
        if final and not defer_ready:
            return _commit_bundle_marker(result_path, snapshot, manifest_path, manifest)
        _write_bundle_json(result_path, snapshot)
        if repair:
            _confirm_bundle_json(manifest_path, manifest)
            _confirm_bundle_json(result_path, snapshot)

    for warning in source_warnings:
        result["checks"].append(warning | {"status": "partial"})
    # Reject a missing source that would be created by this run too. Existing
    # inputs (including hard links) already fail the empty-directory check.
    outputs = {project_path, lineage_path, result_path, manifest_path}
    outputs.update(_bundle_output_path(output_dir, req["filename"]) for req in requests
                   if not req.get("request_error"))
    for source in sources:
        if isinstance(source.get("path"), str) and Path(source["path"]).expanduser().resolve() in outputs:
            raise ToolError("输入来源与输出文件重叠，请为交付包使用独立目录。")
    # Preflight before reserving files so a corrected request can reuse the empty directory.
    errors = _validate_doc(doc)
    if errors:
        raise ToolError("文档结构校验失败：" + "；".join(errors))
    if svg is None:
        svg = _render_svg(doc)
    size_mm, bounds = _export_page(svg, doc)
    font_failure = None
    try:
        layout = _rendered_layout(svg, doc, bounds, fresh=True)
    except FigureInputError as exc:
        if exc.response["error_code"] != "FONT_GLYPH_MISSING":
            raise
        # Preserve the editable project and recovery manifest, but do not write
        # any figure (even an SVG) that could not pass the font check.
        font_failure = exc
        layout = {"status": "needs_review", "issues": [str(exc)]}
    else:
        _require_layout(layout, a)
    result["checks"].append(dict(name="rendered_layout", **layout,
                                 svg_sha256=hashlib.sha256(svg.encode("utf-8")).hexdigest()))
    if bounds:
        result["checks"].append(bounds)
    for message in layout["issues"]:
        add_uncertainty(message)
    # Two writers may have observed the same empty directory. Only one may
    # reserve its initial partial result. Never remove another writer's files.
    try:
        with result_path.open("x", encoding="utf8") as marker:
            marker.write('{"status":"partial"}\n')
    except FileExistsError as exc:
        raise ToolError("此目录已有交付任务，请另选空目录。") from exc
    persist()
    fatal = None
    try:
        _save_project_file(doc, str(project_path), {})
        result["artifacts"].append({"name": project_path.name, "role": "editable_project",
                                     "format": "figureproj.json", "path": str(project_path),
                                     "decoded": _verify_bundle_json_artifact(project_path, "figureproj.json"),
                                     "sha256": _sha256_file(project_path),
                                     "status": "decoded_not_visually_reviewed"})
        # The full record takes about 2 KB per point. The project beside it keeps every row, so a long recording gets the summary.
        charts = [el.get("chart") or {} for el in doc["elements"] if el.get("type") == "chart"]
        rows = sum(len(((chart.get("data") or {}).get("inline") or {}).get("rows") or []) for chart in charts)
        lineage = tool_figure_lineage({"doc": doc, **({"reply_mode": "compact"} if rows > 5000 else {})})
        _write_bundle_json(lineage_path, lineage)
        result["artifacts"].append({"name": lineage_path.name, "role": "lineage",
                                     "format": "json", "path": str(lineage_path),
                                     "decoded": _verify_bundle_json_artifact(lineage_path, "lineage.json"),
                                     "sha256": _sha256_file(lineage_path), "status": lineage["status"]})
        result["changes"] = [{
            "rev": record.get("rev"), "ts": record.get("ts"), "label": record.get("label"),
            "source": record.get("source"), "base_rev": record.get("base_rev"),
            "ops": record.get("ops") or [], "doc_sha256": record.get("doc_sha256"),
        } for record in doc.get("history") or [] if isinstance(record, dict)]
        result["checks"].append({"name": "editable_project_and_lineage", "status": "written_not_scientific_validation"})
        if any(abs(actual - float(doc["canvas"][key])) > 0.001
               for actual, key in zip(size_mm, ("width_mm", "height_mm"))):
            raise ToolError("整图渲染尺寸与工程画布不符，请核对画布后重新导出。")
        # Internal, local to this bundle. Never read cached data from a tool argument.
        bundle_pdf = {} if sum(r["format"] != "svg" for r in requests) > 1 else None
        for request in requests:
            fmt = request["format"]
            dpi = request.get("dpi")
            try:
                if request.get("request_error"):
                    raise ToolError(request["request_error"])
                if font_failure is not None:
                    raise font_failure.with_traceback(None)
                if fmt not in ("svg", "png", "jpeg", "tiff", "pdf"):
                    raise ToolError("扩展名 .%s 不在真实 svg/png/jpeg/tiff/pdf 导出链内" % fmt)
                if dpi is not None and (isinstance(dpi, bool) or not isinstance(dpi, (int, float))
                                        or not math.isfinite(dpi) or dpi <= 0):
                    raise ToolError("dpi 必须是有限正数，不能是 NaN/Infinity")
                if fmt == "svg" and dpi not in (None, ""):
                    raise ToolError("SVG 无位图 DPI；请删除 dpi 或请求位图格式")
                out_path = _bundle_output_path(output_dir, request["filename"])
                # Every artifact in this bundle must encode the same full-canvas render.
                exported = _write_rendered_export(doc, svg, fmt, _export_dpi(doc, dpi),
                                                  str(out_path), size_mm, annotations,
                                                  bundle_pdf=bundle_pdf)
                actual_path = Path(exported.get("path")).resolve()
                if actual_path != out_path:
                    raise ToolError("导出器返回了与批准目标不同的路径，已拒绝列入交付包")
                checked = _verify_bundle_artifact(
                    actual_path, fmt, dpi if dpi is not None else doc["canvas"]["dpi"], size_mm)
                actual_hash = _sha256_file(actual_path)
                declared_hash = request["contract"].get(
                    "expected_sha256", request["contract"].get("sha256"))
                if declared_hash is not None:
                    normalized = declared_hash.strip().lower() if isinstance(declared_hash, str) else ""
                    normalized = normalized[7:] if normalized.startswith("sha256:") else normalized
                    if normalized != actual_hash:
                        raise ToolError("导出 artifact 的实际 SHA-256 与声明值不符；不标成 verified")
                result["artifacts"].append({"name": actual_path.name, "role": "export",
                                             "format": fmt, "path": str(actual_path),
                                             "sha256": actual_hash, "bytes": actual_path.stat().st_size,
                                             "requested_dpi": dpi, "decoded": checked,
                                             "hash_match": True if declared_hash is not None else None,
                                             "status": "decoded_not_visually_reviewed"})
            except Exception as exc:
                safe_error = re.sub(
                    r"(?i)(api[_-]?key|authorization|access[_-]?token|secret)[=: ]+\S+",
                    r"\1=[REDACTED]", str(exc))
                failure = {"format": fmt, "error": safe_error}
                if isinstance(exc, FigureInputError):
                    for field in ("error_code", "field", "next_action", "retry_unchanged"):
                        failure[field] = exc.response[field]
                result["errors"].append(failure)
                add_uncertainty("格式 %s 未完成：%s" % (fmt, safe_error))
            persist()
    except Exception as exc:
        fatal = re.sub(r"(?i)(api[_-]?key|authorization|access[_-]?token|secret)[=: ]+\S+",
                       r"\1=[REDACTED]", str(exc))
        result["errors"].append({"fatal": fatal})
        add_uncertainty("真实渲染或保存未完成：" + fatal)
    lineage_incomplete = isinstance(locals().get("lineage"), dict) \
        and bool(lineage.get("error_count"))
    result["checks"].append({
        "name": "canonical_render_and_export_decoder",
        "status": "failed" if fatal or result["errors"] else "decoded_not_human_review"})
    result["status"] = "partial" if fatal or result["errors"] or source_warnings \
        or lineage_incomplete or a.get("layout_draft") or layout["status"] != "pass" else "ready_for_review"
    try:
        files = persist(final=True)
    except ToolError as exc:
        result["status"] = "partial"
        result["artifacts"] = _surviving_artifacts(result["artifacts"])
        result["errors"].append({"fatal": str(exc)})
        result["checks"].append({"name": "delivery_files", "status": "failed"})
        add_uncertainty(str(exc))
        persist(repair=True)
        files = None
    response = {**result, "ok": True, "result_path": str(result_path), "manifest_path": str(manifest_path)}
    if files and result["status"] == "ready_for_review":
        response["delivery_files"] = files
    return response


def tool_figure_data_pair(a):
    # Every pair includes a PDF. Overlap the Windows platform lookup with
    # importing the recipe, without moving validation or PDFium off-thread.
    probe = _start_pdf_platform_probe() if "pair_data" not in sys.modules else None
    try:
        from pair_data import build_pair
    finally:
        if probe is not None:
            probe.join()
    try:
        return build_pair(sys.modules[__name__], a)
    except FigureInputError as exc:
        return exc.response
    except (OSError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


HANDLERS = {
    "figure_data_pair": tool_figure_data_pair,
    "figure_xrd_analyze": tool_figure_xrd_analyze,
    "figure_battery_analyze": tool_figure_battery_analyze,
    "figure_ms_analyze": tool_figure_ms_analyze,
    "figure_ms_figure": tool_figure_ms_figure,
    "figure_schematic": tool_figure_schematic,
    "figure_lineage": tool_figure_lineage,
    "figure_export_bundle": tool_figure_export_bundle,
    "figure_create": tool_figure_create,
    "figure_templates": tool_figure_templates,
    "figure_journals": tool_figure_journals,
    "figure_open_data": tool_figure_open_data,
    "figure_detect_instrument": tool_figure_detect_instrument,
    "figure_open_instrument": tool_figure_open_instrument,
    "figure_fit_peaks": tool_figure_fit_peaks,
    "figure_analyze_bet": tool_figure_analyze_bet,
    "figure_fit_eis": tool_figure_fit_eis,
    "figure_create_chart": tool_figure_create_chart,
    "figure_apply_edits": tool_figure_apply_edits,
    "figure_apply_journal": tool_figure_apply_journal,
    "figure_recolor": tool_figure_recolor,
    "figure_add_anchor": tool_figure_add_anchor,
    "figure_anchors": tool_figure_anchors,
    "figure_place": tool_figure_place,
    "figure_panel_layout": tool_figure_panel_layout,
    "figure_check": tool_figure_check,
    "figure_render": tool_figure_render,
    "figure_export": tool_figure_export,
    "figure_review": tool_figure_review,
    "figure_history": tool_figure_history,
    "figure_revert": tool_figure_revert,
    "figure_save_project": tool_figure_save_project,
    "figure_load_project": tool_figure_load_project,
    "figure_open_viewer": tool_figure_open_viewer,
    "figure_scientific_contract": tool_figure_scientific_contract,
    "figure_scientific_audit": tool_figure_scientific_audit,
}


# ---------------------------------------------------------------------------
# 查看器（--viewer 同进程起 HTTP；figure_open_viewer 复用/拉起）
# ---------------------------------------------------------------------------

_VIEWER_PORT = {"value": _VIEWER_PORT_DEFAULT}

_VIEWER_IMPORT_ERROR = {"msg": None}


def _start_viewer_server(port):
    """启动 viewer.py 查看器服务（viewer.py 随插件发布，为唯一查看器实现）。

    导入失败时记录明确错误（含异常）且不启动任何服务——不再回退到内置
    备用查看器（其 /api/doc 无任何防护，已随本轮安全加固移除）。"""
    def worker():
        try:
            import viewer  # noqa: F401 — 查看器实现随包发布
        except Exception as e:
            _VIEWER_IMPORT_ERROR["msg"] = "%s: %s" % (type(e).__name__, e)
            applog.log("viewer.import.failed", proc="viewer", port=port,
                       error=_VIEWER_IMPORT_ERROR["msg"])
            _log("viewer.py 导入失败，未启动查看器服务（端口 %d）：%s"
                 % (port, _VIEWER_IMPORT_ERROR["msg"]))
            return
        for name in ("serve", "run", "main"):
            fn = getattr(viewer, name, None)
            if callable(fn):
                _VIEWER_IMPORT_ERROR["msg"] = None
                try:
                    fn(port)
                except Exception as e:
                    _VIEWER_IMPORT_ERROR["msg"] = "%s: %s" % (type(e).__name__, e)
                    applog.log("viewer.start.failed", proc="viewer", port=port,
                               error=_VIEWER_IMPORT_ERROR["msg"])
                    _log("viewer.py %s(%d) 运行失败：%s" % (name, port, e))
                return
        _VIEWER_IMPORT_ERROR["msg"] = "viewer.py 未暴露 serve/run/main 入口"
        _log("viewer.py 未暴露 serve/run/main 入口，未启动查看器服务")
    threading.Thread(target=worker, daemon=True).start()


def _probe_viewer(port, *, verify_build=False):
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % port, timeout=0.6) as resp:
            if not verify_build or resp.status != 200:
                return resp.status == 200
            try:
                info = json.loads(resp.read(8192))
            except (ValueError, TypeError):
                info = None
    except OSError:
        return False
    if not isinstance(info, dict):
        info = {}
    if (info.get("viewer") is not True or info.get("ok") is not True
            or info.get("version") != VERSION or not _matches_build(info)):
        raise ToolError("工作台构建无法确认一致，未推送文档。插件 %s / %s / 协议 %s，"
                        "运行中 %s / %s / 协议 %s。请先备份工程，再重启工作台或另选端口。" %
                        (VERSION, BUILD["build_id"] or "未知", BUILD["build_protocol"],
                         info.get("version") or "未知", info.get("build_id") or "未知",
                         info.get("build_protocol") or "未知"))
    return True


def _push_doc_to_viewer(port, doc):
    """Also check the recipient at write time in case it changed after probing."""
    import urllib.request
    try:
        body = json.dumps({"doc": doc, "expected_build": BUILD}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request("http://127.0.0.1:%d/api/doc" % port, data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=3) as resp:
            if resp.status != 200:
                raise ValueError("HTTP %s" % resp.status)
    except Exception as e:
        raise FigureInputError(
            "VIEWER_WRITE_UNCONFIRMED",
            "未确认工作台是否保存了文档，请核对当前版本和工程后再决定是否重试。",
            "doc", "verify_viewer") from e


# ---------------------------------------------------------------------------
# MCP JSON-RPC 2.0 协议层
# ---------------------------------------------------------------------------

class JsonRpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _write_line(obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.write(b"\n")
    sys.stdout.buffer.flush()


def _result(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _run_tool(name, arguments):
    """工具分发：任何异常 -> ok:false + 中文 error，绝不外抛。"""
    try:
        payload = HANDLERS[name](arguments)
        if not isinstance(payload, dict):
            payload = {"ok": True, "result": payload}
        payload.setdefault("ok", True)
        return payload
    except FigureInputError as e:
        return e.response
    except ToolError as e:
        if isinstance(e.__cause__, FigureInputError):
            return e.__cause__.response
        return {"ok": False, "error": str(e)}
    except BridgeCallError as e:
        return {"ok": False, "error": "桥调用失败：%s" % e}
    except BridgeError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": "工具 %s 执行异常：%s: %s" % (name, e.__class__.__name__, e)}


def _handle_tools_call(params):
    if not isinstance(params, dict):
        raise JsonRpcError(-32602, "tools/call 的 params 必须是对象")
    name = params.get("name")
    if not isinstance(name, str) or not name:
        raise JsonRpcError(-32602, "tools/call 缺少工具名 name")
    if name not in MCP_INPUTS:
        raise JsonRpcError(-32602, "未知工具：%s（可用工具见 tools/list）" % name)
    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise JsonRpcError(-32602, "tools/call 的 arguments 必须是对象")
    required = MCP_INPUTS[name].get("required") or []
    missing = [k for k in required if k not in arguments]
    if missing:
        raise JsonRpcError(-32602, "工具 %s 缺少必填参数：%s" % (name, "、".join(missing)))
    started = time.perf_counter()
    payload = _run_tool(name, arguments)
    duration_ms = round((time.perf_counter() - started) * 1000, 3)
    ok = payload.get("ok") is not False
    applog.log("tool.call", proc="server", tool=name, duration_ms=duration_ms,
               ok=ok, error=None if ok else payload.get("error"))
    if name == "figure_export":
        applog.log("export.success" if ok else "export.failure", proc="server",
                   format=arguments.get("format"), duration_ms=duration_ms,
                   error=None if ok else payload.get("error"))
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}],
        "isError": payload.get("ok") is False,
    }


def _handle(req):
    if not isinstance(req, dict):
        return _error(None, -32602, "请求必须是 JSON 对象")
    mid = req.get("id")
    method = req.get("method")
    if method is None:
        if mid is not None:
            return _error(mid, -32602, "请求缺少 method 字段")
        return None  # 无法识别的通知，忽略
    if mid is None:
        return None  # 通知（如 notifications/initialized）：不回包
    params = req.get("params")
    try:
        if method == "initialize":
            p = params if isinstance(params, dict) else {}
            result = {
                "protocolVersion": p.get("protocolVersion") or PROTOCOL_VERSION_DEFAULT,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            }
            applog.log("mcp.initialize", proc="server",
                       protocol_version=result["protocolVersion"],
                       client=(p.get("clientInfo") or {}).get("name")
                       if isinstance(p.get("clientInfo"), dict) else None)
        elif method == "tools/list":
            result = {"tools": MCP_TOOLS}
        elif method == "tools/call":
            result = _handle_tools_call(params)
        elif method == "ping":
            result = {}
        elif method == "shutdown":
            result = {}
        else:
            return _error(mid, -32601, "未知方法：%s" % method)
    except JsonRpcError as e:
        return _error(mid, e.code, e.message)
    except Exception as e:  # 协议层兜底
        return _error(mid, -32603, "内部错误：%s: %s" % (e.__class__.__name__, e))
    return _result(mid, result)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def _load_key_file(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            key = f.read().strip()
        if key:
            _KEY_FROM_FILE["value"] = key
            _log("已从 %s 加载 API key（长度 %d，内容不记录）" % (path, len(key)))
    except Exception as e:
        _log("读取 --key-file 失败：%s" % e)


def _startup_options(argv):
    if not argv:
        return False, _VIEWER_PORT_DEFAULT, None
    # The headless host supplies just a decimal port. Avoid argparse and
    # its compression dependencies for this exact invocation only.
    if (len(argv) == 2 and argv[0] == "--port" and re.fullmatch(r"[0-9]{1,5}", argv[1])):
        return False, int(argv[1]), None
    import argparse
    parser = argparse.ArgumentParser(description="科研绘图 MCP 插件（v3）— stdio JSON-RPC 2.0")
    parser.add_argument("--viewer", action="store_true", help="同进程启动人工复核查看器 HTTP 服务")
    parser.add_argument("--port", type=int, default=_VIEWER_PORT_DEFAULT, help="查看器端口（默认 8770）")
    parser.add_argument("--key-file", dest="key_file", default=None,
                        help="DeepSeek API key 文件路径（优先于环境变量 DEEPSEEK_API_KEY）")
    args = parser.parse_args(argv)
    return args.viewer, args.port, args.key_file


def main(argv=None):
    viewer, port, key_file = _startup_options(sys.argv[1:] if argv is None else list(argv))

    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    _VIEWER_PORT["value"] = port
    if key_file:
        _load_key_file(key_file)

    applog.cleanup()
    applog.log("server.start", proc="server", port=port, viewer=viewer)

    if viewer:
        _start_viewer_server(port)
        _log("查看器已随服务启动：http://127.0.0.1:%d/" % port)

    _log("MCP stdio 服务就绪（protocolVersion=%s，工具 %d 个）"
         % (PROTOCOL_VERSION_DEFAULT, len(MCP_TOOLS)))

    for raw in sys.stdin.buffer:
        if raw.isspace():
            continue
        try:
            req = json.loads(raw.decode("utf-8"))
        except Exception as e:
            _write_line(_error(None, -32700, "请求不是合法 JSON：%s" % e))
            continue
        # Avoid holding two full projects across the next iteration.
        del raw
        resp = _handle(req)
        del req
        if resp is not None:
            _write_line(resp)
        del resp
    _log("stdin 已关闭，服务退出")


if __name__ == "__main__":
    main()
