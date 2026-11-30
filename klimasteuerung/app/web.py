"""Oberfläche über Home-Assistant-Ingress."""
import json
import os
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("web")
STATIC = os.path.join(os.path.dirname(__file__), "static")
ALLOWED = {"172.30.32.2", "127.0.0.1"}  # Ingress-Proxy des Supervisors


def start(ctl, port):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _ok_client(self):
            if os.environ.get("KLIMA_DEV") or self.client_address[0] in ALLOWED:
                return True
            self.send_error(403)
            return False

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            t0 = time.time()
            try:
                self._get()
            finally:
                log.info("GET %s %.0f ms", self.path.split("?")[0], (time.time() - t0) * 1000)

        def _get(self):
            if not self._ok_client():
                return
            path = self.path.split("?")[0].rstrip("/")
            if path in ("", "/index.html"):
                with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
                    html = f.read()
                # aktuellen Stand direkt mitschicken, damit die Seite ohne zweite Anfrage etwas zeigt
                data = json.dumps(ctl.status, ensure_ascii=False).replace("</", "<\\/")
                html = html.replace("/*__STATUS__*/null", data)
                self._send(200, html.encode(), "text/html")
            elif path == "/api/settings":
                self._send(200, ctl.get_settings())
            elif path == "/api/status":
                self._send(200, ctl.status)  # Zuweisung ist atomar, kein Lock nötig
            else:
                self.send_error(404)

        def do_POST(self):
            if not self._ok_client():
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                body = {}
            path = self.path.split("?")[0].rstrip("/")
            if path == "/api/auto":
                ctl.set_auto(body.get("on"))
            elif path == "/api/settings":
                try:
                    self._send(200, ctl.set_settings(body))
                except (ValueError, TypeError):
                    self._send(400, {"error": "Ungültiger Wert"})
                return
            elif path == "/api/ruhe":
                ctl.set_ruhe(str(body.get("room")), int(body.get("minutes") or 0))
            else:
                self.send_error(404)
                return
            self._send(200, {"ok": True})

    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
