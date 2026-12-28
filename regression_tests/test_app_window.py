"""
The app in a window of its own (app_window.py, 2026-12-22).

WHAT THIS CAN AND CAN'T SHOW. The window is Windows' own; there is none
here. What stands in for it below does what pywebview 6.2.1 does, in the
order it does it, copied from reading its winforms.py: before_show and
closing are called on the window's thread and waited for, False from
closing keeps it open, the rest come on threads of their own. So this
covers what the app decides, and not that Windows likes what it is asked.
Where pywebview is installed the names it is called with are checked too.
"""
import ctypes
import importlib.util
import inspect
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
db.run_schema_migrations()
db.DATA_DIR = Path(tempfile.mkdtemp())

# Before the stand-in takes its name.
REAL = importlib.util.find_spec("webview") is not None

print("1. A stand-in for Windows")


class Rectangle:
    def __init__(self, x, y, width, height):
        self.X, self.Y, self.Width, self.Height = x, y, width, height

    def __eq__(self, other):
        return self.box() == other.box()

    def __repr__(self):
        return str(self.box())

    def box(self):
        return self.X, self.Y, self.Width, self.Height

    def IntersectsWith(self, o):
        return (self.X < o.X + o.Width and o.X < self.X + self.Width
                and self.Y < o.Y + o.Height and o.Y < self.Y + self.Height)


class Event:
    def __init__(self, waited_for=False):
        self.handlers, self.waited_for, self.happened = [], waited_for, threading.Event()

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def set(self):
        answers = []

        def call():
            for handler in self.handlers:
                try:
                    answers.append(handler())
                except Exception:
                    traceback.print_exc()
        if self.waited_for:
            call()
        else:
            threading.Thread(target=call).start()
        self.happened.set()
        return any(a is False for a in answers)


class NetEvent(list):
    def __iadd__(self, handler):
        self.append(handler)
        return self


def thing(**what):
    return types.SimpleNamespace(**what)


def screen(*box):
    return thing(WorkingArea=Rectangle(*box))


drawing = types.ModuleType("System.Drawing")
drawing.Rectangle = Rectangle
forms = types.ModuleType("System.Windows.Forms")
forms.FormStartPosition = thing(Manual="manual")
forms.FormWindowState = thing(Normal="normal", Minimized="minimized", Maximized="maximized")
forms.Screen = thing(PrimaryScreen=screen(0, 0, 1920, 1040), AllScreens=[screen(0, 0, 1920, 1040)])
system = types.ModuleType("System")
system.Func = {object: lambda fn: fn}
system.Type = object
sys.modules.update({"System": system, "System.Drawing": drawing, "System.Windows": types.ModuleType("System.Windows"),
                    "System.Windows.Forms": forms})


class Window:
    def __init__(self, title, url, **how):
        self.url, self.how, self.log = url, how, []
        waited = {"before_show", "closing"}
        self.events = thing(**{name: Event(name in waited) for name in ("before_show", "shown", "loaded", "closing")})
        self.closed = threading.Event()
        self.web = thing(CoreWebView2InitializationCompleted=NetEvent(), NavigationStarting=NetEvent(),
                         CoreWebView2=thing(Settings=thing()))
        width, height = how["width"], how["height"]
        self.native = thing(Handle=thing(ToInt64=lambda: 4242), browser=thing(webview=self.web), Invoke=lambda fn: fn(),
                            Width=width, Height=height, Bounds=Rectangle(0, 0, width, height),
                            RestoreBounds=Rectangle(5, 6, 700, 500), WindowState="normal", StartPosition="centre")

    def show(self):
        self.log.append("show")

    def hide(self):
        self.log.append("hide")

    def destroy(self):
        """Also what clicking X does, from here."""
        if self.events.closing.set():
            self.log.append("stayed")
        else:
            self.closed.set()


webview = types.ModuleType("webview")
webview.renderer = "edgechromium"
webview.settings = {"ALLOW_FILE_URLS": True}
made, starts, engine = [], [], thing(ok=True, page=True, breaks=None)
webview.create_window = lambda title, url, **how: made.append(Window(title, url, **how)) or made[-1]


def start(**how):
    starts.append(how)
    window = made[-1]
    if engine.breaks == "start":
        raise RuntimeError("no .NET")
    window.events.before_show.set()
    if engine.breaks == "rescaled":
        window.native.Bounds = Rectangle(1, 1, 9, 9)
    window.events.shown.set()
    for handler in window.web.CoreWebView2InitializationCompleted:
        handler(window.web, thing(IsSuccess=engine.ok, InitializationException="boom"))
    if engine.ok and engine.page:
        window.events.loaded.set()
    assert window.closed.wait(20), "nothing ever closed the window"
    if engine.breaks == "end":
        raise RuntimeError("untidy")

webview.start = start
sys.modules["webview"] = webview

import app_window

# This runs on Windows too, when the maintainer publishes. There the real user32 would
# be asked about a window numbered 4242, which could be anyone's.
NOT_WINDOWS = thing(windll=thing(), c_void_p=ctypes.c_void_p)
app_window.ctypes = NOT_WINDOWS

URL = "http://127.0.0.1:5000"
lock = threading.Lock()


def opened(user=lambda window: window.destroy()):
    """One run of the app's window, with `user` doing something once a page is up."""
    result = []
    before = len(made)
    runner = threading.Thread(target=lambda: result.append(app_window.run(URL, lock)))
    runner.start()
    deadline = time.time() + 10
    while (len(made) == before or not app_window.is_open()) and runner.is_alive() and time.time() < deadline:
        time.sleep(0.01)
    if runner.is_alive() and engine.ok and engine.page and not engine.breaks:
        assert made[-1].events.loaded.happened.wait(5)
        time.sleep(0.05)
        user(made[-1])
    elif runner.is_alive() and engine.breaks in ("end", "rescaled"):
        time.sleep(0.2)
        user(made[-1])
    runner.join(20)
    assert not runner.is_alive() and not app_window.is_open()
    if lock.locked():
        lock.release()          # the process would have ended here
    return result[0], made[-1]

print("   made")

print("2. Whether to try")
app_window._webview2_installed = lambda: True
app_window.sys = thing(platform="linux")
assert "Windows" in app_window.why_not()
app_window.sys = thing(platform="win32")
assert app_window.why_not() is None
db.set_setting(app_window.OPEN_IN_KEY, "browser")
assert "Settings" in app_window.why_not()
db.set_setting(app_window.OPEN_IN_KEY, "window")
app_window._webview2_installed = lambda: False
assert "WebView2" in app_window.why_not()
app_window._webview2_installed = lambda: True
del sys.modules["webview"]
sys.modules["webview"] = None               # what a missing or broken one looks like
assert "couldn't be loaded" in app_window.why_not()
sys.modules["webview"] = webview
print("   Settings, Windows, WebView2 and pywebview are all asked about")

registry = {}
app_window._registry = lambda root, path, name: registry.get((root, "WOW6432Node" in path, name))
spec = importlib.util.spec_from_file_location("fresh_app_window", app_window.__file__)
fresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fresh)
fresh._registry = app_window._registry
assert not fresh._webview2_installed()
registry[("HKEY_LOCAL_MACHINE", True, "pv")] = "0.0.0.0"
assert not fresh._webview2_installed(), "what uninstalling it leaves behind"
registry[("HKEY_LOCAL_MACHINE", True, "pv")] = "143.0.1.2"
assert fresh._webview2_installed()
registry.clear()
registry[("HKEY_CURRENT_USER", False, "pv")] = "143.0.1.2"
assert fresh._webview2_installed(), "it can be installed for one user only"
print("   and WebView2 is looked for everywhere it registers itself")

print("3. Opening and closing")
used, window = opened()
assert used is True
assert window.how["text_select"] and window.how["zoomable"], "copying a price is half of what this is for"
assert starts[-1]["private_mode"] is False and starts[-1]["gui"] == "edgechromium"
assert Path(starts[-1]["storage_path"]).parent == db.DATA_DIR
assert window.web.CoreWebView2.Settings.AreBrowserAcceleratorKeysEnabled is True
assert window.web.CoreWebView2.Settings.AreDefaultContextMenusEnabled is True
assert db.get_setting(app_window.OPENING_KEY, "") == ""
assert window.log == [], window.log
print("   with copy, paste, find and zoom, which pywebview switches off")

tabs = []
app_window.webbrowser.open = tabs.append


def click_links(window):
    (go,) = window.web.NavigationStarting
    for address, ours in ((URL + "/orders", True), (URL + "/", True), ("https://docs.everef.net/", False),
                          ("http://127.0.0.1:50001/", False), ("about:blank", True)):
        going = thing(Uri=address, Cancel=False)
        go(None, going)
        assert going.Cancel is not ours, address
    window.destroy()

opened(click_links)
assert tabs == ["https://docs.everef.net/", "http://127.0.0.1:50001/"], tabs
print("   other people's pages go to the browser: there is no way back from them in here")

print("4. Where it was")
screens = forms.Screen


def place():
    return db.get_setting(app_window.PLACE_KEY, "")

db.set_setting(app_window.PLACE_KEY, "")
_, window = opened()
assert window.native.Bounds == Rectangle(240, 70, 1440, 900), ("the middle of the screen", window.native.Bounds)
assert window.native.StartPosition == "manual"


def move(window):
    window.native.Bounds = Rectangle(-300, 40, 1000, 700)
    window.destroy()

opened(move)
assert place() == "[-300, 40, 1000, 700, false]", place()
_, window = opened()
assert window.native.Bounds == Rectangle(-300, 40, 1000, 700), "half off the side is where he put it"


def maximize(window):
    window.native.WindowState, window.native.RestoreBounds = "maximized", Rectangle(2000, 50, 1200, 800)
    window.destroy()

opened(maximize)
assert place() == "[2000, 50, 1200, 800, true]", place()
_, window = opened(lambda w: (setattr(w.native, "WindowState", "minimized"), w.destroy()))
assert window.native.Bounds == Rectangle(240, 70, 1440, 900), (
    "that monitor isn't there any more, and a window on it could not be reached", window.native.Bounds)
assert place() == "[2000, 50, 1200, 800, true]", "minimized is not a place"
screens.AllScreens.append(screen(1920, 0, 2560, 1400))
_, window = opened(lambda w: (setattr(w.native, "RestoreBounds", w.native.Bounds), w.destroy()))
assert window.native.Bounds == Rectangle(2000, 50, 1200, 800) and window.native.WindowState == "maximized"
assert place() == "[2000, 50, 1200, 800, true]"
for junk in ("nonsense", "[1, 2]", "[0, 0, 5, 5, false]", "null", '["a", 0, 900, 900, false]'):
    db.set_setting(app_window.PLACE_KEY, junk)
    _, window = opened()
    assert window.native.Bounds == Rectangle(240, 70, 1440, 900), (junk, window.native.Bounds)
screens.PrimaryScreen = screen(0, 0, 1280, 680)
db.set_setting(app_window.PLACE_KEY, "")
_, window = opened()
assert window.native.Bounds == Rectangle(0, 0, 1280, 680), ("no bigger than the screen", window.native.Bounds)
screens.PrimaryScreen = screens.AllScreens[0]
engine.breaks = "rescaled"
db.set_setting(app_window.PLACE_KEY, "[10, 20, 1000, 700, false]")
_, window = opened()
engine.breaks = None
assert place() == "[10, 20, 1000, 700, false]", ("it must not creep each time it is opened", place())
print("   it opens there again, if that is still on a screen")

print("5. Closing it in the middle of a refresh")


def close_during_refresh(window):
    lock.acquire()
    window.destroy()
    assert window.log == ["hide", "stayed"], ("gone from the screen at once, still running", window.log)
    time.sleep(0.2)
    assert not window.closed.is_set()
    lock.release()

used, window = opened(close_during_refresh)
assert used is True and window.log == ["hide", "stayed"]


def change_his_mind(window):
    lock.acquire()
    window.destroy()
    assert app_window.bring_forward() is True and window.log == ["hide", "stayed", "show"], window.log
    lock.release()
    time.sleep(0.3)
    assert not window.closed.is_set() and not lock.locked(), "it was wanted back"
    window.destroy()
    assert app_window.bring_forward() is False, "too late this time, and the new launch has to know"

used, window = opened(change_his_mind)
assert used is True
app_window.REFRESH_WAIT_SECONDS = 0.2


def stuck(window):
    lock.acquire()
    window.destroy()

used, window = opened(stuck)
assert used is True, "a refresh that never ends must not keep it running for ever"
app_window.ctypes = thing(windll=thing(user32=thing(GetSystemMetrics=lambda what: 1)))
used, window = opened(stuck)
assert window.log == [], "Windows shutting down is not kept waiting"
app_window.ctypes = NOT_WINDOWS
print("   it goes at once, stops when that is done, and comes back if it is started again first")

print("6. When the window can't be used")


def nothing_appears(**how):
    for name, value in how.items():
        setattr(engine, name, value)
    used, window = opened()
    engine.ok, engine.page, engine.breaks, webview.renderer = True, True, None, "edgechromium"
    assert db.get_setting(app_window.OPENING_KEY, "") == "", "it was dealt with; next time it is tried again"
    return used

app_window.LOAD_TIMEOUT_SECONDS = 0.3
assert nothing_appears(ok=False) is False
assert nothing_appears(page=False) is False
assert nothing_appears(breaks="start") is False
webview.renderer = "mshtml"
assert nothing_appears() is False, "Internet Explorer's engine does load the page. It just can't run it"
engine.breaks = "end"
used, _ = opened()
engine.breaks = None
assert used is True, "he used it and closed it. An untidy end is no reason to open a browser at him"
print("   run says so, whichever way it failed")


class Died(BaseException):
    pass


def dies(**how):
    assert db.get_setting(app_window.OPENING_KEY, ""), "nothing would be left to tell the next launch"
    raise Died

webview.start = dies
real_set = db.set_setting
try:
    app_window.db.set_setting = lambda key, value: None if value == "" else real_set(key, value)   # no "finally" in a crash
    app_window.run(URL, lock)
    raise SystemExit("it was meant to die")
except Died:
    pass
finally:
    app_window.db.set_setting = real_set
    webview.start = start
assert "last time" in app_window.why_not()
assert app_window.why_not() is None, "once in the browser, and then it is tried again"
print("   and a launch that died opening it is followed by one in the browser")

print("7. The pages in it")
import app as flaskapp
import app_lifecycle

flaskapp.get_or_refresh_character_data = lambda *a, **k: None
client = flaskapp.app.test_client()
page = client.get("/settings").get_data(as_text=True)
assert 'action="/quit"' in page and app_lifecycle.TAB_PATH in page and 'id="go-back"' not in page
assert client.get(flaskapp.INSTANCE_PING_PATH).get_json()["window"] is False
assert client.post(flaskapp.INSTANCE_SHOW_PATH).get_json() == {"shown": False}


def look(window):
    page = client.get("/settings").get_data(as_text=True)
    assert 'action="/quit"' not in page and 'id="go-back"' in page, "its X does that, and it has no Back of its own"
    assert app_lifecycle.TAB_PATH not in page, "closing is noticed another way; the page needn't report on itself"
    assert client.get(flaskapp.INSTANCE_PING_PATH).get_json()["window"] is True
    assert client.post(flaskapp.INSTANCE_SHOW_PATH).get_json() == {"shown": True} and window.log == ["show"]
    assert client.post(flaskapp.INSTANCE_SHOW_PATH, headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post("/quit").status_code == 200

used, window = opened(look)
assert used is True and window.closed.is_set(), "Quit, from a browser tab opened beside it"
print("   have a Back button instead of Quit, and don't watch for tabs")

assert client.post("/settings/open_in", data={"open_in": "browser"}).status_code == 302
assert "Settings" in app_window.why_not()
page = client.get("/settings").get_data(as_text=True)
assert '<option value="browser" selected>' in page
client.post("/settings/open_in", data={"open_in": "junk"})
assert db.get_setting(app_window.OPEN_IN_KEY) == "browser"
client.post("/settings/open_in", data={"open_in": "window"})
assert app_window.why_not() is None
app_window._webview2_installed = lambda: False
assert "WebView2 isn&#39;t installed" in client.get("/settings").get_data(as_text=True), "say why it stays in the browser"
app_window._webview2_installed = lambda: True
print("   and Settings can choose the browser")

print("8. The build")
root = Path(test_support.PROJECT_ROOT)
build = (root / "eve_trader.spec").read_text(encoding="utf-8")
assert "webview.platforms.winforms" in build and "COLLECT(" in build and "exclude_binaries=True" in build
setup = (root / "installer.iss").read_text(encoding="utf-8")
assert r'Source: "dist\EveTrader\*"' in setup and "recursesubdirs" in setup, "it is a folder now"
needs = (root / "requirements.txt").read_text(encoding="utf-8")
assert "pywebview==6.2.1" in needs and "pythonnet" in needs
print("   takes the window with it")
if REAL:
    del sys.modules["webview"]
    real = importlib.import_module("webview")
    for function, asked in ((real.create_window, made[-1].how), (real.start, starts[-1])):
        missing = set(asked) - set(inspect.signature(function).parameters)
        assert not missing, (function.__name__, missing)
    assert "ALLOW_FILE_URLS" in real.settings
    sys.modules["webview"] = webview        # or the part below opens nothing, and passes
    print("   and pywebview knows everything it is asked for by name")

print("9. In a real browser")
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("   SKIPPED: playwright isn't installed")
    raise SystemExit(0)
from werkzeug.serving import make_server

server = make_server("127.0.0.1", 0, flaskapp.app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
slow = threading.Event()
endpoint = next(rule.endpoint for rule in flaskapp.app.url_map.iter_rules() if rule.rule == "/contracts")
real_view = flaskapp.app.view_functions[endpoint]
flaskapp.app.view_functions[endpoint] = lambda: slow.wait(20) and real_view()


def browse(window):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page()
        errors = []
        tab.on("pageerror", lambda e: errors.append(str(e)))
        tab.goto(base + "/settings")
        assert tab.is_disabled("#go-back"), "there is nothing to go back to yet"
        # Noted by the page itself: playwright won't look at one that is leaving.
        tab.evaluate("""() => new MutationObserver(() => sessionStorage.setItem('bar',
            getComputedStyle(document.documentElement, '::before').height)).observe(
            document.documentElement, {attributes: true})""")
        threading.Timer(0.5, slow.set).start()
        tab.click("a[href='/contracts']")
        tab.wait_for_url("**/contracts")
        assert tab.evaluate("sessionStorage.getItem('bar')") == "3px", "a slow page looks like a stuck window"
        assert tab.locator("html.waiting").count() == 0
        tab.click("#go-back")
        tab.wait_for_url("**/settings")
        tab.evaluate("document.documentElement.classList.add('waiting'); dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
        assert tab.locator("html.waiting").count() == 0, "a page kept from before must not come back still waiting"
        tab.click("a[href='/characters']")
        tab.wait_for_url("**/characters")
        tab.keyboard.press("Alt+ArrowLeft")
        tab.wait_for_url("**/settings")
        assert not errors, errors
        browser.close()
    window.destroy()

used, _ = opened(browse)
assert used is True, "the window never opened, so none of that was looked at"
server.shutdown()
print("   Back works, and a slow page shows that it is coming")
print("ALL CASES PASSED")
