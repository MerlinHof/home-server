#!/usr/bin/env python3
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOST = os.environ.get("SERVER_HOST", "0.0.0.0")
PORT = int(os.environ["SERVER_PORT"])

if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), lambda *args, **kwargs: SimpleHTTPRequestHandler(*args, directory=str(ROOT), **kwargs)).serve_forever()
