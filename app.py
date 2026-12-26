# -*- coding: utf-8 -*-
"""MediaIndex launcher.

    pythonw app.py --open        # normal use: start service (if needed) + open app window
    python  app.py               # same, foreground for debugging (Ctrl+C to stop)
    python  app.py --no-open     # start service only
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from mediaindex import config, db, server

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
]


def setup_logging() -> None:
    config.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        config.LOGS_DIR / "app.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def is_running(port: int, timeout: float = 1.5) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open("http://127.0.0.1:%d/api/health" % port, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
            return bool(data.get("ok")) and data.get("app") == config.APP_NAME
    except Exception:
        return False


def _ollama_responding(timeout: float = 1.2) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(config.OLLAMA_URL + "/api/version", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_ollama() -> None:
    """Start the local Ollama server if it is not already listening.

    Inference happens through 127.0.0.1 only. If Ollama is already running
    (e.g. started by the desktop app at login) this is a no-op.
    """
    if _ollama_responding():
        return
    candidates = [
        os.environ.get("OLLAMA_EXE", ""),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe"),
        r"C:\Program Files\Ollama\ollama.exe",
    ]
    exe = next((c for c in candidates if c and os.path.isfile(c)), None)
    if not exe:
        logging.warning("Ollama executable not found; start Ollama manually before recognition")
        return
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            [exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags, close_fds=True,
        )
        for _ in range(24):
            time.sleep(0.5)
            if _ollama_responding():
                logging.info("started local Ollama server (%s)", exe)
                return
        logging.warning("Ollama server did not respond after launch")
    except Exception:
        logging.exception("could not start Ollama")


def open_window(url: str) -> None:
    """Open as a compact app-style window when Edge/Chrome is available."""
    for exe in EDGE_CANDIDATES:
        if os.path.isfile(exe):
            try:
                subprocess.Popen(
                    [exe, "--app=" + url, "--window-size=1480,960", "--window-position=120,60"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                return
            except Exception:
                pass
    webbrowser.open(url)


def main() -> int:
    parser = argparse.ArgumentParser(description="MediaIndex local asset index")
    parser.add_argument("--host", default=config.HOST)
    parser.add_argument("--port", type=int, default=config.PORT)
    parser.add_argument("--open", action="store_true", help="open the dashboard window/browser")
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    config.PORT = args.port
    setup_logging()
    url = "http://%s:%d/" % (args.host, args.port)

    # If the service is already up, only open a window.
    if is_running(args.port):
        if args.open and not args.no_open:
            open_window(url)
        return 0

    db.init_storage()
    ensure_ollama()
    server.start_services()
    try:
        httpd = server.make_server(args.host, args.port)
    except OSError as exc:
        logging.error("port %d unavailable: %s", args.port, exc)
        if is_running(args.port) and args.open and not args.no_open:
            open_window(url)
            return 0
        return 1

    logging.info("MediaIndex listening on %s", url)
    if args.open and not args.no_open:
        threading.Timer(0.6, lambda: open_window(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
