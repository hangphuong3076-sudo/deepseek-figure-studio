"""Session-owned SciX stdio worker. No startup window, key files or model bridge."""
from pathlib import Path
import sys
import threading
from urllib.parse import urlencode


ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / 'bohrium' / 'vendor'
if sys.version_info < (3, 11) or sys.maxsize <= 2**32:
    raise RuntimeError('需使用 Windows x64 的 CPython 3.11 或更新版本。')
sys.path[:0] = [str(ROOT / 'mcp'), str(VENDOR)]
if sys.version_info[:2] == (3, 12):
    sys.path.insert(1, str(VENDOR / 'scipy-runtime'))
import server


class LocalViewer:
    """The worker owns the listener so closing the plugin also closes its viewer."""
    httpd = None

    def open(self, args):
        import viewer

        if self.httpd is None:
            viewer._load_initial_state()
            httpd = viewer.ThreadingHTTPServer(('127.0.0.1', 0), viewer.ViewerHandler)
            port = httpd.server_port
            if port in (8770, 8771):
                httpd.server_close()
                raise server.ToolError('工作台分配到了保留端口，请重新打开。')
            viewer.SERVER_PORT['value'] = port
            try:
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
            except Exception:
                httpd.server_close()
                raise
            self.httpd = httpd
        port = self.httpd.server_port
        assistant_token = None
        assistant = args.get('assistant_import')
        if isinstance(assistant, dict):
            token = assistant.get('token')
            files = assistant.get('files')
            if isinstance(token, str) and isinstance(files, list):
                viewer.set_assistant_pending(token, files)
                assistant_token = token
        doc = args.get('doc')
        if args.get('project'):
            doc = server.tool_figure_load_project({'path': args['project']})['doc']
        if doc is not None:
            server._push_doc_to_viewer(port, doc)
        params = dict(expect=server.VERSION, expect_build=server.BUILD['build_id'],
                      expect_protocol=server.BUILD['build_protocol'])
        if assistant_token:
            params['assistant'] = assistant_token
        query = urlencode(params)
        return dict(ok=True, url=f'http://127.0.0.1:{port}/?{query}', **server.BUILD)

    def close(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()


def quick(args):
    """One-click figure of the panel and of the agent. host.js describes it, so it is not in tools.json."""
    import quick_figure
    if args.get('warm'):              # draw an example nobody sees, so that the first real figure does not wait for the start
        args = dict(kind='spectrum', variants=['journal'], paths=[str(ROOT / 'bohrium' / 'samples' / 'quick-spectrum.csv')])
    try:
        return quick_figure.build(server, args)
    except ValueError as exc:
        raise server.ToolError(str(exc)) from exc


def main():
    viewer = LocalViewer()
    server.HANDLERS['figure_open_viewer'] = viewer.open
    server.HANDLERS['figure_quick'] = quick
    server.MCP_INPUTS['figure_quick'] = {}
    try:
        server.main(['--port', '0'])
    finally:
        viewer.close()


if __name__ == '__main__':
    main()
