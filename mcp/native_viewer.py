# -*- coding: utf-8 -*-
"""native_viewer.py — 把可视化工作台用「原生窗口」打开（不再依赖浏览器网页）。

对应需求：插件启动后内置一个工作台窗口，而不是让用户自己开浏览器访问 localhost。
参考 Tavotto 的做法：编辑器是一个原生桌面窗口，插件/agent 只负责起服务和 handoff。

用法：
  python native_viewer.py                        # 只开窗口，指向已运行的 http://127.0.0.1:8770/
  python native_viewer.py --port 8780            # 只开窗口，指向 8780
  python native_viewer.py --serve                # 先起 HTTP 服务，再开原生窗口（独立使用）
  python native_viewer.py --serve --no-window    # 只起服务不开窗口（headless 自测/CI）
  python native_viewer.py --url http://127.0.0.1:9999/   # 开窗口指向任意已运行 URL

窗口优先级（能出原生窗口就绝不落到浏览器网页）：
  1) pywebview —— 真原生窗口（Windows 用系统自带 WebView2 运行时，无地址栏/标签）
  2) Chrome / Edge 的 --app 模式 —— 无地址栏、无标签的独立应用窗口
  3) 默认浏览器（最后兜底，并明确打印提示）
"""

from __future__ import annotations

import argparse
import atexit
import html
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.parse
import webbrowser
from pathlib import Path

DEFAULT_PORT = 8770
WINDOW_TITLE = "科研绘图工作台"
PLUGIN_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PLUGIN_DIR / "py"))
import applog
import figpaths


def _probe(url: str, timeout: float = 0.6) -> bool:
    try:
        health_url = url.split("?", 1)[0].rstrip("/") + "/api/health"
        with urllib.request.urlopen(health_url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _wait_health(url: str, timeout: float = 30) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _probe(url, timeout=0.6):
            return True
        time.sleep(0.2)
    return False


def _health_version(url: str):
    try:
        health_url = url.split("?", 1)[0].rstrip("/") + "/api/health"
        with urllib.request.urlopen(health_url, timeout=0.6) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return body.get("version") if isinstance(body, dict) else None
    except Exception:
        return None


def _version_wrapper(url, version, expected):
    message = ("旧版绘图服务 %s 正在运行；请关闭此窗口并重启 DSH。"
               % (version or "未知版本"))
    return ("<!doctype html><meta charset=utf-8><style>"
            "body{margin:0;font:14px sans-serif;background:#111827;color:#fff}"
            "header{padding:10px 16px;background:#92400e}"
            "iframe{border:0;width:100%;height:calc(100vh - 44px)}"
            "</style><header>%s（当前版本 %s）</header><iframe src=\"%s\"></iframe>"
            % (html.escape(message), html.escape(expected), html.escape(url, quote=True)))


def _window_url(url):
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    expected = (query.get("expect") or [""])[0]
    version = _health_version(url)
    if not expected or version == expected:
        return url
    return "data:text/html;charset=utf-8," + urllib.parse.quote(
        _version_wrapper(url, version, expected))


def _pid_alive(pid):
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x00100000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel32.CloseHandle.restype = wintypes.BOOL
            return kernel32.WaitForSingleObject(handle, 0) == 0x102
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def _claim_window_lock():
    path = figpaths.data_dir() / "window.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            with path.open("x", encoding="ascii") as stream:
                stream.write(str(os.getpid()))
            break
        except FileExistsError:
            try:
                pid = int(path.read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                try:
                    if time.time() - path.stat().st_mtime < 1:
                        return None
                except OSError:
                    continue
            else:
                if _pid_alive(pid):
                    return None
            try:
                path.unlink(missing_ok=True)
            except OSError:
                return None
    else:
        return None

    def release():
        try:
            if path.read_text(encoding="ascii").strip() == str(os.getpid()):
                path.unlink(missing_ok=True)
        except OSError:
            pass

    atexit.register(release)
    return path


def _loading_page(phase):
    return ("<!doctype html><meta charset=utf-8><title>%s</title>"
            "<body style='font:18px sans-serif;background:#111827;color:#e5e7eb;"
            "display:grid;place-items:center;height:90vh'><main><h2>%s</h2>"
            "<p>正在检测工作台服务健康状态…</p></main></body>"
            % (WINDOW_TITLE, phase))


def _start_server(port: int) -> str:
    """复用 viewer.py 的 serve(port)，在后台线程起 HTTP 服务，返回就绪后的 URL。"""
    try:
        import viewer  # noqa: F401 —— 与 viewer.py 同目录
    except Exception as e:
        raise RuntimeError("无法导入 viewer.py：%s" % e)
    threading.Thread(target=viewer.serve, args=(port,), daemon=True).start()
    url = "http://127.0.0.1:%d/" % port
    for _ in range(40):
        if _probe(url):
            return url
        time.sleep(0.25)
    raise RuntimeError("工作台服务未能在 10 秒内就绪（端口 %d）" % port)


def _find_browser_exes():
    """Windows 常见 Chrome / Edge 路径。"""
    bases = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    names = [
        r"Microsoft\Edge\Application\msedge.exe",
        r"Google\Chrome\Application\chrome.exe",
        r"Google\Chrome SxS\Application\chrome.exe",
        r"Chromium\Application\chrome.exe",
    ]
    out = []
    for base in bases:
        for name in names:
            p = os.path.join(base, name)
            if p not in out and os.path.isfile(p):
                out.append(p)
    return out


def open_native_window(url: str, title: str = WINDOW_TITLE,
                       width: int = 1280, height: int = 860,
                       wait_health: bool = False,
                       phase: str = "正在启动绘图服务…") -> str:
    """打开原生窗口；返回实际采用的方式名。"""
    started = time.perf_counter()
    # 1) pywebview（真原生窗口，WebView2）
    try:
        import webview
        if wait_health:
            window = webview.create_window(
                title, html=_loading_page(phase), width=width, height=height,
                min_size=(960, 600), text_select=True)

            def navigate_when_ready():
                if _wait_health(url):
                    version = _health_version(url)
                    expected = (urllib.parse.parse_qs(
                        urllib.parse.urlparse(url).query).get("expect") or [""])[0]
                    if expected and version != expected:
                        window.load_html(_version_wrapper(url, version, expected))
                        applog.log("viewer.version_mismatch", proc="native",
                                   running_version=version, expected_version=expected)
                    else:
                        window.load_url(url)
                    applog.log("window.backend", proc="native", backend="pywebview",
                               duration_ms=round((time.perf_counter() - started) * 1000, 3))
                else:
                    window.load_html(
                        "<meta charset=utf-8><h2>绘图服务启动失败</h2>"
                        "<p>请检查服务后运行 python scripts/doctor.py</p>")
                    applog.log("window.failure", proc="native", backend="pywebview",
                               error="health timeout", hint="python scripts/doctor.py")

            webview.start(navigate_when_ready)
        else:
            webview.create_window(title, url, width=width, height=height,
                                  min_size=(960, 600), text_select=True)
            webview.start()
            applog.log("window.backend", proc="native", backend="pywebview",
                       duration_ms=round((time.perf_counter() - started) * 1000, 3))
        return "pywebview"
    except Exception as e:
        applog.log("window.backend.failed", proc="native", backend="pywebview",
                   duration_ms=round((time.perf_counter() - started) * 1000, 3),
                   error=str(e))
        print("[native_viewer] pywebview 不可用（%s），改用 app 模式窗口" % e, file=sys.stderr)

    if wait_health and not _wait_health(url):
        applog.log("window.failure", proc="native", error="health timeout",
                   hint="python scripts/doctor.py")
        print("[native_viewer] 工作台服务启动超时；请运行 python scripts/doctor.py",
              file=sys.stderr)
        return "health-timeout"

    # 2) Chrome / Edge --app（无地址栏、无标签的独立窗口）
    launch_url = _window_url(url) if wait_health else url
    for exe in _find_browser_exes():
        try:
            proc = subprocess.Popen([exe, "--app=%s" % launch_url, "--new-window"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            applog.log("window.backend", proc="native", backend=os.path.basename(exe),
                       pid=proc.pid, duration_ms=round((time.perf_counter() - started) * 1000, 3))
            proc.wait()
            return "app-mode(%s)" % os.path.basename(exe)
        except Exception as e:
            applog.log("window.backend.failed", proc="native",
                       backend=os.path.basename(exe), error=str(e))
            continue

    # 3) 默认浏览器（兜底，明确提示这不是原生窗口）
    print("[native_viewer] 未找到 pywebview / Chrome / Edge，回退默认浏览器（网页）", file=sys.stderr)
    webbrowser.open(launch_url)
    applog.log("window.backend", proc="native", backend="default-browser",
               duration_ms=round((time.perf_counter() - started) * 1000, 3))
    return "default-browser"


def main(argv=None):
    ap = argparse.ArgumentParser(description="原生窗口版科研绘图工作台")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="端口（默认 8770）")
    ap.add_argument("--url", default=None, help="已运行工作台 URL（缺省按 --port 拼）")
    ap.add_argument("--serve", action="store_true", help="先起 HTTP 服务再开窗口")
    ap.add_argument("--no-window", action="store_true", help="只起服务、不开窗口（headless 自测）")
    ap.add_argument("--wait-health", action="store_true", help="立即打开加载页，服务健康后导航")
    ap.add_argument("--phase", default="正在启动绘图服务…", help="加载页的启动阶段")
    args = ap.parse_args(argv)

    url = args.url or ("http://127.0.0.1:%d/" % args.port)
    applog.cleanup()

    if args.serve:
        url = _start_server(args.port)
        print("[native_viewer] 服务已启动：%s" % url, file=sys.stderr)

    if args.no_window:
        print("[native_viewer] headless：工作台地址 %s" % url, file=sys.stderr)
        if args.serve:
            # 服务跑在 daemon 线程里，主线程保持存活即可持续对外服务。
            while True:
                time.sleep(3600)
        return 0

    if _claim_window_lock() is None:
        applog.log("window.already_open", proc="native", url=url)
        return 0
    how = open_native_window(
        url, wait_health=args.wait_health, phase=args.phase)
    print("[native_viewer] 已用「%s」打开 %s" % (how, url), file=sys.stderr)
    return 0


if __name__ == "__main__":
    main()
