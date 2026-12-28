"""
app_window.py -- the app in a window of its own (2026-12-22).

The maintainer: "What would it take to have this app not use a web browser and open
as a full self contained app?"

The pages are the same and Flask still serves them, to this machine only.
What changes is what shows them: WebView2, the Edge engine that comes with
Windows, inside a window this program owns (pywebview). No address bar, no
tab to lose, and no doubt about when he is finished: the window closes and
the program ends.

IF THE WINDOW CAN'T BE USED THE BROWSER IS, exactly as before. Everything
in here that touches Windows was written against pywebview's source and
could not be run where it was written, so nothing here is allowed to be the
reason the app won't open:

  * why_not() looks before trying: no WebView2, no pywebview, not Windows,
    or Settings says to use the browser.
  * run() gives a window that never shows a page LOAD_TIMEOUT_SECONDS and
    then closes it and says so, and the caller opens the browser.
  * A crash inside .NET ends the process with no chance to do any of that.
    OPENING_KEY is set while the window opens and cleared by its first
    page; finding it still set means the last try died, so this one uses
    the browser. The one after tries the window again.

Two pywebview events run on the window's own thread and are waited for,
before_show and closing. The rest run on threads of their own.
"""

import ctypes
import json
import sys
import threading
import time
import traceback
import webbrowser
from urllib.parse import urlsplit

import db

TITLE = "EVE Trader"
SIZE = (1440, 900)          # what the pages were laid out at
SMALLEST = (960, 600)

OPEN_IN_KEY = "open_in"     # "window" unless Settings says "browser"
OPENING_KEY = "window_is_opening"
PLACE_KEY = "window_place"  # [x, y, width, height, maximized], in screen pixels

LOAD_TIMEOUT_SECONDS = 45

# How long a closed window waits, out of sight, for a data refresh to
# finish: see app_lifecycle.REFRESH_WAIT_SECONDS for what is at stake.
REFRESH_WAIT_SECONDS = 120

_WEBVIEW2 = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

# A message in the corner of the screen: _AppWindow.notify.
MESSAGE_SECONDS = 20
MESSAGE_WIDTH = 340
MESSAGE_COLORS = {              # base.html's
    "dark": {"panel": "#101b2d", "line": "#274469", "accent": "#54d0ff", "text": "#e8eef9", "muted": "#9eb2d1"},
    "light": {"panel": "#ffffff", "line": "#d7deea", "accent": "#0969da", "text": "#16202e", "muted": "#57647a"}}
GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = -20, 0x80, 0x08000000
SW_SHOWNOACTIVATE, HWND_TOPMOST = 4, -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10

_OPEN = None                # the _AppWindow while there is one


def _registry(root, path, name):
    import winreg
    try:
        with winreg.OpenKey(getattr(winreg, root), path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def _webview2_installed():
    clients = r"Microsoft\EdgeUpdate\Clients" + "\\" + _WEBVIEW2
    for root, path in (("HKEY_LOCAL_MACHINE", rf"SOFTWARE\WOW6432Node\{clients}"),
                       ("HKEY_LOCAL_MACHINE", rf"SOFTWARE\{clients}"),
                       ("HKEY_CURRENT_USER", rf"SOFTWARE\{clients}")):
        # Uninstalling leaves the key behind with this version in it.
        if _registry(root, path, "pv") not in (None, "", "0.0.0.0"):
            return True
    return False


def _windows_is_dark():
    return _registry("HKEY_CURRENT_USER",
                     r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                     "AppsUseLightTheme") == 0


def unavailable():
    """What this machine is missing for the window, in words for the Settings page, or None."""
    if sys.platform != "win32":
        return "the window is only for Windows"
    if not _webview2_installed():
        return "Microsoft's WebView2 isn't installed on this computer"
    try:
        import webview  # noqa: F401
    except Exception as exc:
        return f"the window component couldn't be loaded ({type(exc).__name__}: {exc})"
    return None


def why_not():
    """Why this launch should use the browser instead, or None. Asked once per launch."""
    if db.get_setting(OPEN_IN_KEY, "window") == "browser":
        return "that is what Settings says"
    missing = unavailable()
    if missing:
        return missing
    if db.get_setting(OPENING_KEY, ""):
        db.set_setting(OPENING_KEY, "")
        return "the window didn't finish opening last time. It will be tried again next time"
    return None


def _saved_place():
    try:
        x, y, width, height, maximized = json.loads(db.get_setting(PLACE_KEY, "") or "null")
        if width >= 300 and height >= 200:
            return int(x), int(y), int(width), int(height), bool(maximized)
    except (TypeError, ValueError):
        pass
    return None


class _AppWindow:
    def __init__(self, url, refresh_lock):
        self.url = url
        self.refresh_lock = refresh_lock
        self.window = None
        self.handle = None              # Windows' number for it
        self.bounds = None              # what it was asked to be, if not maximized
        self.failed = None              # why no page ever appeared
        self.page_is_up = False
        self.settled = threading.Event()        # a page is up, or never will be
        self.lock = threading.Lock()    # for the three below
        self.hidden = False             # closed, and waiting for a refresh to finish
        self.wanted_back = False        # started again meanwhile
        self.may_close = False
        self.message = None             # (its form, its timer) while one is up

    # ---- opening. These three are separate so that one failing doesn't
    # ---- cost the others: pywebview logs it and carries on.

    def before_show_note_handle(self):
        self.handle = int(self.window.native.Handle.ToInt64())

    def before_show_watch_engine(self):
        import webview
        if webview.renderer != "edgechromium":
            # What pywebview falls back to is Internet Explorer's engine,
            # which can't run these pages.
            self.give_up(f"it would have used the wrong engine ({webview.renderer})")
            return
        browser = self.window.native.browser.webview
        browser.CoreWebView2InitializationCompleted += self.engine_ready
        browser.NavigationStarting += self.navigating

    def before_show_place(self):
        """
        Where it was last time, or the middle of the main screen. Not
        somewhere he can't reach it: a monitor may have gone since.
        """
        from System.Drawing import Rectangle
        from System.Windows.Forms import FormStartPosition, FormWindowState, Screen

        form = self.window.native
        saved = _saved_place()
        maximized = False
        bounds = None
        if saved:
            x, y, width, height, maximized = saved
            title_bar = Rectangle(x + width // 4, y, width // 2, 30)
            if any(screen.WorkingArea.IntersectsWith(title_bar) for screen in Screen.AllScreens):
                bounds = Rectangle(x, y, width, height)
        if bounds is None:
            area = Screen.PrimaryScreen.WorkingArea
            width, height = min(form.Width, area.Width), min(form.Height, area.Height)
            bounds = Rectangle(area.X + (area.Width - width) // 2,
                               area.Y + (area.Height - height) // 2, width, height)
        form.StartPosition = FormStartPosition.Manual
        form.Bounds = bounds
        if maximized:
            form.WindowState = FormWindowState.Maximized
        else:
            self.bounds = bounds

    def shown(self):
        """
        Windows may rescale a form as it appears. Left alone, a size that
        is saved on closing and used on opening would creep every time.
        """
        if self.bounds is None:
            return
        from System import Func, Type
        form = self.window.native

        def again():
            if form.Bounds != self.bounds:
                form.Bounds = self.bounds

        form.Invoke(Func[Type](again))

    def engine_ready(self, sender, args):
        try:
            if not args.IsSuccess:
                self.give_up(f"its engine didn't start: {args.InitializationException}")
                return
            # pywebview switches both off unless it is being debugged. That
            # takes Ctrl+F, printing and zoom, and the right-click menu that
            # copy and paste are on.
            settings = sender.CoreWebView2.Settings
            settings.AreBrowserAcceleratorKeysEnabled = True
            settings.AreDefaultContextMenusEnabled = True
        except Exception:
            traceback.print_exc()

    def navigating(self, _sender, args):
        """Only this app belongs in this window: there is no address bar to leave by."""
        try:
            target = str(args.Uri)
            if target.startswith("http") and urlsplit(target).netloc != urlsplit(self.url).netloc:
                args.Cancel = True
                webbrowser.open(target)
        except Exception:
            traceback.print_exc()

    def loaded(self):
        if self.page_is_up:
            return                      # every page after the first
        self.page_is_up = True
        self.settled.set()
        db.set_setting(OPENING_KEY, "")

    def give_up(self, why):
        self.failed = self.failed or why
        self.settled.set()              # see close_if_blank

    def close_if_blank(self):
        self.settled.wait(LOAD_TIMEOUT_SECONDS)
        if self.page_is_up and not self.failed:
            return
        self.give_up(f"nothing appeared in it for {LOAD_TIMEOUT_SECONDS} seconds")
        self.may_close = True
        self.window.destroy()

    # ---- closing

    def closing(self):
        """
        False keeps the window open: that is pywebview's rule.

        A refresh writes the database and the login tokens, so the program
        can't stop in the middle of one. He has closed the window, though,
        and it goes away at once; the wait happens out of sight. The lock
        is kept once taken, so that no new refresh can start.
        """
        try:
            self._remember_place()
        except Exception:
            traceback.print_exc()
        if self.may_close or _windows_is_shutting_down():
            return None
        if self.refresh_lock.acquire(blocking=False):
            self.may_close = True
            return None
        with self.lock:
            self.hidden = True
        self.window.hide()
        threading.Thread(target=self._close_after_refresh, daemon=True,
                         name="window-close").start()
        return False

    def _close_after_refresh(self):
        got = self.refresh_lock.acquire(timeout=REFRESH_WAIT_SECONDS)
        with self.lock:
            if self.wanted_back:
                self.wanted_back = False
                if got:
                    self.refresh_lock.release()
                return
            self.may_close = True
        self.window.destroy()

    def _remember_place(self):
        from System.Windows.Forms import FormWindowState
        form = self.window.native
        if form.WindowState == FormWindowState.Minimized:
            return                      # keep where it was before that
        maximized = form.WindowState == FormWindowState.Maximized
        at = form.RestoreBounds if maximized else form.Bounds
        db.set_setting(PLACE_KEY, json.dumps(
            [int(at.X), int(at.Y), int(at.Width), int(at.Height), bool(maximized)]))

    # ---- while it is open

    def notify(self, title, text, page):
        """
        A message in the corner of the screen this window is on, over whatever
        is there, for a while. Clicking it opens `page` in this window.

        A SMALL WINDOW OF ITS OWN, not one of Windows' notifications. Those
        were tried first (2026-12-24): Windows took four of them without a
        word and showed the maintainer none. It holds them back by itself while a game
        or anything else fills a screen, which is when he wants to know.

        It must never take the keyboard from the game: it is shown with
        ShowWindow and not with the form's own Show, and can't be made the
        active window by clicking it either.
        """
        from System import Func, Type
        self.window.native.Invoke(Func[Type](lambda: self._show_message(title, text, page)))

    def _show_message(self, title, text, page):
        """On the window's own thread, like anything of Windows Forms."""
        from System.Drawing import ColorTranslator, Font, FontStyle, Point, Rectangle, Size
        from System.Windows.Forms import (
            Cursors, Form, FormBorderStyle, FormStartPosition, Label, Panel, Screen, Timer)

        user32 = ctypes.windll.user32
        scale = (user32.GetDpiForWindow(ctypes.c_void_p(self.handle)) or 96) / 96
        colors = MESSAGE_COLORS["dark" if _windows_is_dark() else "light"]
        color = {name: ColorTranslator.FromHtml(code) for name, code in colors.items()}
        self._put_message_away()                # the one before, if it is still up

        def px(size):
            return int(size * scale)

        box, inside, stripe, clock = Form(), Panel(), Panel(), Timer()
        box.FormBorderStyle = getattr(FormBorderStyle, "None")
        box.StartPosition = FormStartPosition.Manual
        box.ShowInTaskbar = False
        box.Text = title
        box.BackColor = color["line"]           # what shows of it is a thin edge
        inside.BackColor, stripe.BackColor = color["panel"], color["accent"]
        inside.Controls.Add(stripe)
        box.Controls.Add(inside)

        width, down, labels = px(MESSAGE_WIDTH), px(14), []
        for words, size, style, name in ((title, 10.5, FontStyle.Bold, "text"), (text, 9.5, FontStyle.Regular, "muted")):
            label, room = Label(), Size(width - px(38), 0)
            label.Text = words
            label.UseMnemonic = False           # an & is an &
            label.Font = Font("Segoe UI", size, style)
            label.ForeColor = color[name]
            label.MaximumSize = room
            label.AutoSize = True
            label.Location = Point(px(20), down)
            down += label.GetPreferredSize(room).Height + px(5)
            inside.Controls.Add(label)
            labels.append(label)
        height = down + px(9)
        area = Screen.FromControl(self.window.native).WorkingArea
        box.Bounds = Rectangle(area.Right - width - px(16), area.Bottom - height - px(16), width, height)
        inside.Bounds = Rectangle(1, 1, width - 2, height - 2)
        stripe.Bounds = Rectangle(0, 0, px(4), height)

        def clicked(*_event):
            self._put_message_away()
            threading.Thread(target=self.open_page, args=(page,), daemon=True, name="open-page").start()

        def time_is_up(*_event):
            self._put_message_away()

        for part in (box, inside, stripe, *labels):
            part.Click += clicked
            part.Cursor = Cursors.Hand
        clock.Interval = MESSAGE_SECONDS * 1000
        clock.Tick += time_is_up
        self.message = box, clock

        handle = ctypes.c_void_p(box.Handle.ToInt64())
        kind = user32.GetWindowLongW(handle, GWL_EXSTYLE)
        user32.SetWindowLongW(handle, GWL_EXSTYLE, kind | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        user32.ShowWindow(handle, SW_SHOWNOACTIVATE)
        user32.SetWindowPos(handle, ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0,
                            SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
        clock.Start()

    def _put_message_away(self):
        message, self.message = self.message, None
        if message is not None:
            box, clock = message
            clock.Stop()
            clock.Dispose()
            box.Close()
            box.Dispose()

    def open_page(self, page):
        if self.bring_forward():
            self.window.load_url(self.url.rstrip("/") + page)

    def bring_forward(self):
        """In front of everything, from wherever it is. False if it is too late."""
        with self.lock:
            if self.may_close:
                return False
            if self.hidden:
                self.hidden, self.wanted_back = False, True
        self.window.show()
        try:
            user32 = ctypes.windll.user32
            window = ctypes.c_void_p(self.handle)
            if user32.IsIconic(window):
                user32.ShowWindow(window, 9)        # SW_RESTORE: maximized again if it was
            user32.SetForegroundWindow(window)
        except AttributeError:
            pass                        # not Windows
        return True


def _windows_is_shutting_down():
    try:
        return bool(ctypes.windll.user32.GetSystemMetrics(0x2000))      # SM_SHUTTINGDOWN
    except AttributeError:
        return False


def run(url, refresh_lock):
    """
    Show the app in its window. Returns when that has closed: True if he
    closed it, False if no page ever appeared in it and the browser should
    be used after all. Only from the program's main thread.

    Holding refresh_lock when it returns True is on purpose; see closing().
    """
    global _OPEN
    db.set_setting(OPENING_KEY, str(time.time()))
    mine = _OPEN = _AppWindow(url, refresh_lock)
    try:
        import webview
        webview.settings["ALLOW_FILE_URLS"] = False
        mine.window = webview.create_window(
            TITLE, url, width=SIZE[0], height=SIZE[1], min_size=SMALLEST,
            text_select=True, zoomable=True, draggable=True,
            background_color="#0b1220" if _windows_is_dark() else "#f4f6fb")
        events = mine.window.events
        events.before_show += mine.before_show_note_handle
        events.before_show += mine.before_show_watch_engine
        events.before_show += mine.before_show_place
        events.shown += mine.shown
        events.loaded += mine.loaded
        events.closing += mine.closing
        threading.Thread(target=mine.close_if_blank, daemon=True, name="window-check").start()
        webview.start(gui="edgechromium", private_mode=False,
                      storage_path=str(db.DATA_DIR / "window"))
    except Exception:
        traceback.print_exc()
        if not mine.page_is_up:         # after that, it is only a bad way to close
            mine.give_up("it couldn't be created")
    finally:
        _OPEN = None
        db.set_setting(OPENING_KEY, "")
    if mine.failed:
        print(f"EVE Trader's own window couldn't be used: {mine.failed}.", flush=True)
        return False
    return True


def is_open():
    return _OPEN is not None


def notify(title, text, page):
    """
    Something he would want to know without looking, and the page that has it.
    False when there is no window to show it from, or it couldn't be shown.
    """
    mine = _OPEN
    if mine is None or not mine.page_is_up or mine.may_close:
        return False
    try:
        mine.notify(title, text, page)
        print(f"Showed a message: {title}.", flush=True)
        return True
    except Exception:
        traceback.print_exc()
        return False


def bring_forward():
    return _OPEN.bring_forward() if _OPEN is not None else False


def close():
    """What the window's X does."""
    if _OPEN is not None:
        _OPEN.window.destroy()


def let_it_come_forward(pid):
    """
    Windows only lets the program in front put a window in front. This
    launch is that program for a moment, and can hand the right over.
    """
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(int(pid))
    except (AttributeError, TypeError, ValueError):
        pass
