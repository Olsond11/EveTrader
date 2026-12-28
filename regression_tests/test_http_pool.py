"""
Connections to ESI stay open between requests (http_pool.py, 2026-12-22).

Against a real local server, because everything worth knowing here is what
happens on the wire: how many connections are opened, what is sent twice,
and what error a caller sees.
"""
import http.server
import threading
import time

import test_support
test_support.install_stubs()

import requests

import http_pool

connections = []
seen = []


class Server(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hang_up_on = set()          # paths to drop, once each, without answering

    def setup(self):
        super().setup()
        connections.append(self.client_address)

    def answer(self):
        seen.append((self.command, self.path, self.headers.get("Cookie")))
        if self.path in self.hang_up_on:
            self.hang_up_on.discard(self.path)
            self.close_connection = True
            return
        if self.path == "/slow":
            time.sleep(1.5)
        status = 503 if self.path == "/broken" else 200
        self.send_response(status)
        self.send_header("Content-Length", "2")
        self.send_header("Set-Cookie", "visited=yes")
        self.end_headers()
        self.wfile.write(b"[]")

    def do_GET(self):
        self.answer()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.answer()

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"

real_get, real_post = requests.get, requests.post
session = http_pool.install()
assert requests.get is not real_get and requests.post is not real_post

for n in range(5):
    assert requests.get(f"{base}/page/{n}", params={"page": n}, timeout=5).json() == []
assert len(connections) == 1, ("five requests should share one connection", connections)
assert [path for _, path, _ in seen] == [f"/page/{n}?page={n}" for n in range(5)], seen
print("OK: five requests, one connection")

assert not any(cookie for _, _, cookie in seen), ("a cookie was carried over", seen)
print("OK: nothing from one reply is sent with the next request")

seen.clear()
Server.hang_up_on = {"/dropped"}
assert requests.get(f"{base}/dropped", timeout=5).status_code == 200
assert [path for _, path, _ in seen] == ["/dropped", "/dropped"], seen
print("OK: a GET the server hung up on is sent once more")

seen.clear()
Server.hang_up_on = {"/order"}
try:
    requests.post(f"{base}/order", json={"a": 1}, timeout=5)
    raise SystemExit("a dropped POST must fail, not be repeated")
except requests.exceptions.ConnectionError:
    pass
assert len(seen) == 1, ("a POST may have been acted on, so it is never repeated", seen)
print("OK: a POST is not")

seen.clear()
assert requests.get(f"{base}/broken", timeout=5).status_code == 503
assert len(seen) == 1, ("a 503 is an answer; what to do about it is the caller's", seen)
print("OK: a server error is handed to the caller, not retried here")

seen.clear()
started = time.time()
try:
    requests.get(f"{base}/slow", timeout=0.4)
    raise SystemExit("expected a timeout")
except requests.exceptions.Timeout:
    pass
assert time.time() - started < 0.75, ("a timeout must not be doubled", time.time() - started)
print("OK: a timeout is still a Timeout, and takes as long as it says")

requests.get, requests.post = real_get, real_post
server.shutdown()
print("ALL CASES PASSED")
