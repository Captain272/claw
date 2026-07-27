"""
Browser control via the Chrome DevTools Protocol (CDP).

Drives the user's REAL browser — their profile, logins, cookies, tabs — by attaching
over CDP, NOT by launching a clean Playwright browser. So "click compose" clicks the
actual DOM element, "type" goes into the real field, and "open a tab" is a genuine
browser command. Exact: no screenshots, no pixel guessing, no Screen Recording.

WHY NOT PLAYWRIGHT: connect-mode Playwright would work, but it drags a node driver
that's painful to bundle in the PyInstaller core. Raw CDP over a pure-Python
websocket is small and bundles cleanly, and we only need a handful of methods.

THE ONE REQUIREMENT: the browser must be running with --remote-debugging-port. A
normally-launched browser doesn't expose it, so ensure_browser() (re)launches the
user's browser with the port AND their real profile dir, so the session persists —
they stay logged into everything. Chrome/Brave allow one instance per profile, so
this means quitting the running one first; the profile keeps cookies/logins/history,
and "continue where you left off" restores the tabs.
"""
import json
import os
import pathlib
import subprocess
import time
import urllib.parse
import urllib.request

from .log import get_logger

log = get_logger(__name__)

CDP_PORT = int(os.environ.get("CLAW_CDP_PORT", "9222"))

# app name -> (bundle app path, profile user-data-dir). The profile is what carries
# the session; launching with it keeps every login.
_BROWSERS = {
    "Brave Browser": "~/Library/Application Support/BraveSoftware/Brave-Browser",
    "Google Chrome": "~/Library/Application Support/Google/Chrome",
    "Chromium": "~/Library/Application Support/Chromium",
    "Microsoft Edge": "~/Library/Application Support/Microsoft Edge",
}


class BrowserUnavailable(RuntimeError):
    """CDP isn't reachable — with a sentence saying how to fix it."""


# ── CDP transport ─────────────────────────────────────────────────────────────

def _http(path, method="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{CDP_PORT}{path}", method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        body = r.read()
        return json.loads(body) if body.strip().startswith((b"{", b"[")) else {}


def available():
    """True when a browser is listening on the CDP debug port."""
    try:
        _http("/json/version")
        return True
    except Exception:
        return False


def _pages():
    return [t for t in _http("/json") if t.get("type") == "page"]


class _Session:
    """A short-lived websocket to one tab's CDP endpoint."""

    def __init__(self, ws_url):
        import websocket  # websocket-client
        self.ws = websocket.create_connection(ws_url, timeout=20,
                                               max_size=20 * 1024 * 1024)
        self._id = 0

    def call(self, method, params=None):
        self._id += 1
        self.ws.send(json.dumps({"id": self._id, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise BrowserUnavailable(f"CDP {method}: {msg['error'].get('message')}")
                return msg.get("result", {})

    def evaluate(self, expression):
        r = self.call("Runtime.evaluate",
                      {"expression": expression, "returnByValue": True, "awaitPromise": True})
        return r.get("result", {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def _active():
    """A session on the frontmost page, or raise with a fix-it message."""
    pages = _pages()
    if not pages:
        raise BrowserUnavailable("no browser tab is open to control.")
    return _Session(pages[0]["webSocketDebuggerUrl"])


# ── launching the browser in debuggable mode (keeps the user's session) ────────

def ensure_browser(app="Brave Browser", quit_running=False):
    """Make CDP reachable. If a debuggable browser is already up, reuse it. Otherwise
    (re)launch `app` with the debug port and the user's real profile so the session
    persists. quit_running=True will quit an already-running non-debuggable instance
    (required — one instance per profile); default False so we never kill a browser
    without being told to."""
    if available():
        return True
    prof = _BROWSERS.get(app)
    if not prof:
        raise BrowserUnavailable(f"don't know how to launch {app!r} in debug mode.")
    running = subprocess.run(["pgrep", "-x", app], capture_output=True).returncode == 0
    if running and not quit_running:
        raise BrowserUnavailable(
            f"{app} is running without the debug port. Quit it and let me relaunch it "
            "in connected mode (your logins and tabs are kept — they live in the profile).")
    if running:
        subprocess.run(["osascript", "-e", f'quit app "{app}"'], capture_output=True)
        for _ in range(20):
            if subprocess.run(["pgrep", "-x", app], capture_output=True).returncode != 0:
                break
            time.sleep(0.5)
    binary = f"/Applications/{app}.app/Contents/MacOS/{app}"
    data_dir = str(pathlib.Path(os.path.expanduser(prof)))
    subprocess.Popen(
        [binary, f"--remote-debugging-port={CDP_PORT}", f"--user-data-dir={data_dir}",
         # Chrome 111+ rejects CDP websockets without this — 403 on handshake otherwise.
         f"--remote-allow-origins=http://127.0.0.1:{CDP_PORT}",
         "--restore-last-session"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        if available():
            log.info("browser: %s up in debug mode on :%d", app, CDP_PORT)
            return True
        time.sleep(0.5)
    raise BrowserUnavailable(f"launched {app} but the debug port never came up.")


# ── actions (DOM-level, exact) ─────────────────────────────────────────────────

def open_tab(url="about:blank"):
    """Open a new tab — a real browser command, not a blind Cmd+T."""
    if not url.startswith(("http://", "https://", "about:")):
        url = "https://" + url
    _http(f"/json/new?{urllib.parse.quote(url, safe='')}", method="PUT")
    return True


def navigate(url):
    if not url.startswith(("http://", "https://", "about:")):
        url = "https://" + url
    s = _active()
    try:
        s.call("Page.navigate", {"url": url})
        return True
    finally:
        s.close()


def _find_and(js_action, text):
    """Run a DOM find for `text` across interactive elements, then js_action on the
    match. Returns (found, label)."""
    lit = json.dumps(text)
    s = _active()
    try:
        return s.evaluate(f"""(() => {{
          const want = {lit}.toLowerCase().trim();
          const nodes = [...document.querySelectorAll(
            'a,button,[role=button],[role=link],[role=menuitem],[role=tab],input,textarea,[contenteditable],[onclick],[tabindex]')];
          const label = e => (e.innerText||e.value||e.getAttribute('aria-label')||e.getAttribute('placeholder')||e.title||'').trim();
          let el = nodes.find(e => label(e).toLowerCase() === want)
                || nodes.find(e => label(e).toLowerCase().includes(want));
          if (!el) return {{found:false}};
          el.scrollIntoView({{block:'center', inline:'center'}});
          {js_action}
          return {{found:true, label: label(el).slice(0,80)}};
        }})()""") or {"found": False}
    finally:
        s.close()


def click(text):
    """Click the interactive element whose visible text/label matches `text`."""
    r = _find_and("el.click();", text)
    log.info("browser: click %r -> %s", text, r)
    return r


def type_text(text, into=None):
    """Type `text`. If `into` is given, focus that field first (by label); otherwise
    type into whatever's focused. Fires real input events so web apps react."""
    lit = json.dumps(text)
    if into is not None:
        r = _find_and(
            "el.focus(); if('value' in el){el.value=%s;} else {el.textContent=%s;}"
            "el.dispatchEvent(new Event('input',{bubbles:true}));"
            "el.dispatchEvent(new Event('change',{bubbles:true}));" % (lit, lit),
            into)
        log.info("browser: type into %r -> %s", into, r)
        return r
    s = _active()
    try:
        ok = s.evaluate(f"""(() => {{
          const el = document.activeElement;
          if (!el) return false;
          if ('value' in el) {{ el.value += {lit}; }} else {{ el.textContent += {lit}; }}
          el.dispatchEvent(new Event('input',{{bubbles:true}}));
          el.dispatchEvent(new Event('change',{{bubbles:true}}));
          return true;
        }})()""")
        log.info("browser: type into focused -> %s", ok)
        return {"found": bool(ok)}
    finally:
        s.close()


def read_text(limit=4000):
    """The visible text of the active page (for 'what's on this page')."""
    s = _active()
    try:
        txt = s.evaluate("document.body ? document.body.innerText : ''") or ""
        return txt[:limit]
    finally:
        s.close()


def elements(limit=40):
    """The interactive elements on the page, each with its visible label — the
    grounding a model reads to decide what to click (browser-use's DOM indexing)."""
    s = _active()
    try:
        return s.evaluate(f"""(() => {{
          const nodes = [...document.querySelectorAll(
            'a,button,[role=button],[role=link],[role=tab],[role=menuitem],input,textarea,[contenteditable]')];
          const label = e => (e.innerText||e.value||e.getAttribute('aria-label')||e.getAttribute('placeholder')||e.title||'').trim().replace(/\\s+/g,' ');
          const out = [];
          for (const e of nodes) {{
            const r = e.getBoundingClientRect();
            if (r.width < 1 || r.height < 1) continue;   // skip hidden
            const l = label(e);
            if (l) out.push({{tag: e.tagName.toLowerCase(), label: l.slice(0,80)}});
            if (out.length >= {limit}) break;
          }}
          return out;
        }})()""") or []
    finally:
        s.close()
