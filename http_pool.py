"""
http_pool.py -- keep connections to ESI open between requests (2026-12-22).

requests.get() opens a connection, asks one question and hangs up. Setting
up a secure connection takes three or four trips to the server before the
question is even sent, so most of the time spent on a small ESI call was
spent saying hello. This app makes a few hundred small calls: every page
of every character's data each refresh, one per order on My Orders.

install() makes requests.get and requests.post use one shared Session,
which keeps its connections open and reuses them.

DONE BY REPLACING THE TWO FUNCTIONS, which needs a word of defence. The
alternative is passing a session to some forty call sites, and the test
suite works by replacing requests.get itself, so every one of those tests
would quietly start using the network. Replacing them in one place, once,
when the app really starts, reaches every caller and no test.
"""

import http.cookiejar

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import ReadTimeoutError
from urllib3.util.retry import Retry

# More threads than this never ask at once: the volume lookups use 20.
CONNECTIONS = 32


class _HungUpOnMe(Retry):
    """
    Send a GET once more if the server hung up instead of answering, which
    is what happens when it closes an idle connection at the very moment
    it is used again. Not on a timeout: the callers' timeouts are how long
    a page can afford to wait, and this would double them. And nothing is
    retried because of the ANSWER; the caller knows what that means.
    """

    def increment(self, method=None, url=None, response=None, error=None,
                  _pool=None, _stacktrace=None):
        if isinstance(error, ReadTimeoutError):
            raise error
        return super().increment(method, url, response, error, _pool, _stacktrace)


def make_session():
    session = requests.Session()
    # Each caller sends exactly the headers it means to. A cookie set by
    # one reply must not go out with the next, unrelated request.
    session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
    retry = _HungUpOnMe(total=1, connect=0, read=1, status=0, other=0, redirect=None,
                        allowed_methods=frozenset({"GET"}), raise_on_status=False)
    adapter = HTTPAdapter(pool_connections=8, pool_maxsize=CONNECTIONS, max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def install():
    session = make_session()

    def get(url, params=None, **kwargs):
        return session.get(url, params=params, **kwargs)

    def post(url, data=None, json=None, **kwargs):
        return session.post(url, data=data, json=json, **kwargs)

    requests.get = get
    requests.post = post
    return session
