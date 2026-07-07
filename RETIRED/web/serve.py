#!/usr/bin/env python3
"""
Job Radar dashboard — dependency-free local web UI (stdlib http.server).

Run:  python3 web/serve.py   (then open http://localhost:8765)

Endpoints:
  GET  /                  -> dashboard (index.html)
  GET  /api/matches       -> runs/matches.json
  GET  /api/file?name=... -> raw markdown (contacts/templates/profile/resumes)
  POST /api/scan          -> runs radar.py, returns {new, total}
"""
import json, subprocess, sys, urllib.parse, pathlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).parent.parent           # job-radar/
WEB = pathlib.Path(__file__).parent
PORT = 8765

# whitelist of markdown files the UI may read
FILES = {
    "contacts": ROOT / "outreach" / "contacts.md",
    "templates": ROOT / "outreach" / "templates.md",
    "profile": ROOT / "CANDIDATE_PROFILE.md",
    "resume_web3": ROOT / "resumes" / "resume_web3.md",
    "resume_ai": ROOT / "resumes" / "resume_ai.md",
    "resume_fullstack": ROOT / "resumes" / "resume_fullstack.md",
}


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass  # quiet

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/" or u.path == "/index.html":
            return self._send(200, (WEB / "index.html").read_text(), "text/html; charset=utf-8")
        if u.path == "/api/matches":
            f = ROOT / "runs" / "matches.json"
            if f.exists():
                return self._send(200, f.read_text())
            return self._send(200, json.dumps({"count": 0, "new_count": 0, "roles": [],
                                               "generated": "never — run a scan"}))
        if u.path == "/api/file":
            q = urllib.parse.parse_qs(u.query)
            name = (q.get("name") or [""])[0]
            f = FILES.get(name)
            if f and f.exists():
                return self._send(200, f.read_text(), "text/plain; charset=utf-8")
            return self._send(404, "not found", "text/plain")
        return self._send(404, "not found", "text/plain")

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path == "/api/scan":
            try:
                r = subprocess.run([sys.executable, str(ROOT / "radar.py")],
                                   cwd=str(ROOT), capture_output=True, text=True, timeout=300)
                tail = (r.stderr or "").strip().splitlines()[-1:] or [""]
                data = json.loads((ROOT / "runs" / "matches.json").read_text())
                return self._send(200, json.dumps({
                    "ok": True, "new": data.get("new_count", 0),
                    "total": data.get("count", 0), "log": tail[0]}))
            except Exception as e:
                return self._send(200, json.dumps({"ok": False, "error": str(e)}))
        return self._send(404, "not found", "text/plain")


if __name__ == "__main__":
    print(f"Job Radar dashboard → http://localhost:{PORT}  (Ctrl-C to stop)")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
