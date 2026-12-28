"""Headless DSH entry for a first drawing request. No tool runs before initialize."""
import os


def spawn_bridge(directory, node):
    import subprocess
    return subprocess.Popen(
        [node, "bridge.js"], cwd=directory, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )


def main(argv=None):
    # DSH supplies its Node executable. Other callers keep normal resolution.
    node = os.environ.get("FIGURE_NODE")
    proc = None
    if node:
        try:
            proc = spawn_bridge(os.path.dirname(os.path.realpath(__file__)), node)
        except OSError:
            pass  # The regular bridge handles retry and the tool-level error.
    server = None
    try:
        import server
        if proc is not None:
            server._get_bridge().attach(proc)
        return server.main(argv)
    finally:
        # The live child may have replaced a failed prefetch or crashed renderer.
        if server is not None and server._BRIDGE is not None:
            server._BRIDGE.close()
        # Also cover an interrupted import before the bridge took ownership.
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


if __name__ == "__main__":
    main()
