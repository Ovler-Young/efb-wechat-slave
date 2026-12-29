import json
import os
import re
import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from curl_cffi import requests as curl

from efb_wechat_slave.vendor import wxpy
from efb_wechat_slave.vendor.itchat import browser, config

ME = {"UserName": "@me", "NickName": "me", "Sex": 1}
SYNC_KEY = {"Count": 1, "List": [{"Key": 1, "Val": 1}]}
DROP, RESET = "close the connection instead of answering", "reset the connection instead of answering"


def ok(**fields):
    return json.dumps({"BaseResponse": {"Ret": 0, "ErrMsg": ""}, **fields}).encode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        name = self.path.split("?")[0].rsplit("/", 1)[-1]
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.requests.append((name, self.headers, body))
        if name == "synccheck":
            self.server.stopped.wait(0.1)
        answer = self.server.answers.get(name, ok())
        if callable(answer):
            answer = answer()
        if answer in (DROP, RESET):
            if answer == RESET:
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            self.connection.close()
            self.close_connection = True
            return
        self.send_response(200)
        if name == "webwxnewloginpage" and b"<message>" not in answer:
            for cookie in "wxsid=sid", "wxuin=1", "webwx_data_ticket=ticket":
                self.send_header("Set-Cookie", cookie + "; Path=/")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    do_POST = do_GET

    def log_message(self, *args):
        pass


@pytest.fixture
def wechat(monkeypatch):
    """The servers of WeChat, where a QR code is scanned as soon as it is asked for."""
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = True
        server.requests, server.stopped = [], threading.Event()
        url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(config, "BASE_URL", url)
        server.answers = {
            "jslogin": b'window.QRLogin.code = 200; window.QRLogin.uuid = "uuid";',
            "login": f'window.code=200;\nwindow.redirect_uri="{url}/webwxnewloginpage?ticket=t";'.encode(),
            "webwxnewloginpage": b"<error><ret>0</ret></error>",
            "webwxinit": ok(User=ME, InviteStartCount=0, SyncKey=SYNC_KEY),
            "webwxgetcontact": ok(Seq=0, MemberList=[ME]),
            "webwxsync": ok(SyncKey=SYNC_KEY, SyncCheckKey=SYNC_KEY, AddMsgList=[], ModContactList=[]),
            "synccheck": b'window.synccheck={retcode:"0",selector:"0"}',
            "webwxuploadmedia": ok(MediaId="media"),
        }
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        yield server
        server.stopped.set()
        server.shutdown()


@pytest.fixture
def start(tmp_path):
    bots = []

    def start():
        bots.append(wxpy.Bot(cache_path=str(tmp_path / "wxpy.pkl"), qr_callback=lambda **kwargs: None,
                             login_callback=lambda: None, logout_callback=lambda: None, start_immediately=False))
        return bots[-1]

    yield start
    for bot in bots:
        bot.cleanup()


def test_headers_claim_the_browser_whose_connection_is_used(wechat):
    curl.get(config.BASE_URL, impersonate=browser.PROFILE)

    [(_, headers, _)] = wechat.requests
    assert (headers["User-Agent"], headers["sec-ch-ua"], headers["sec-ch-ua-platform"]) \
        == (browser.USER_AGENT, browser.BRANDS, browser.PLATFORM)


def test_session_logs_in_sends_a_file_and_goes_on_after_a_restart(wechat, start, tmp_path):
    bot = start()
    content = os.urandom(600_000)
    (tmp_path / "file.bin").write_bytes(content)

    assert bot.file_helper.send_file(str(tmp_path / "file.bin"))

    uploads = [(headers, body) for name, headers, body in wechat.requests if name == "webwxuploadmedia"]
    parts = []
    for headers, body in uploads:
        boundary = re.fullmatch("multipart/form-data; boundary=(-{4}WebKitFormBoundary[A-Za-z0-9]{16})",
                                headers["Content-Type"]).group(1).encode()
        parts.append(body.split(b"--" + boundary)[-2].split(b"\r\n\r\n", 1)[1][:-2])
    assert len(parts) == 2
    assert b"".join(parts) == content

    bot.cleanup()
    before = len(wechat.requests)
    assert start().file_helper.send_msg("hi")

    restored = wechat.requests[before:]
    assert [name for name, _, _ in restored][:2] == ["webwxsync", "synccheck"]
    after_login = [headers for name, headers, _ in wechat.requests
                   if name not in ("jslogin", "login", "webwxnewloginpage")]
    assert {frozenset(headers["Cookie"].split("; ")) for headers in after_login} \
        == {frozenset(["wxsid=sid", "wxuin=1", "webwx_data_ticket=ticket"])}
    assert {headers["User-Agent"] for _, headers, _ in wechat.requests} == {browser.USER_AGENT}


@pytest.mark.parametrize("server_does", [DROP, RESET])
def test_restart_needs_no_login_if_the_check_gets_no_answer(wechat, start, server_does):
    start().cleanup()
    before = len(wechat.requests)
    wechat.answers["synccheck"] = server_does

    assert start().file_helper.send_msg("hi")

    assert {name for name, _, _ in wechat.requests[before:]} == {"webwxsync", "synccheck", "webwxsendmsg"}


def test_start_without_a_connection_keeps_the_saved_session(wechat, start, tmp_path, monkeypatch):
    start().cleanup()
    saved = (tmp_path / "wxpy.pkl").read_bytes()
    monkeypatch.setattr(config, "BASE_URL", "http://127.0.0.1:9")

    with pytest.raises(ConnectionError):
        start()

    assert (tmp_path / "wxpy.pkl").read_bytes() == saved


@pytest.mark.parametrize("request_name, answer, reason", [
    ("webwxnewloginpage", "<error><ret>1203</ret><message>暂不支持 &amp; 限制</message></error>".encode(),
     "^暂不支持 & 限制$"),
    ("webwxinit", b'{"BaseResponse": {"Ret": 1203, "ErrMsg": ""}, "Count": 0}', "^error 1203$"),
])
def test_refused_login_gives_the_reason_and_asks_for_no_second_scan(wechat, start, request_name, answer, reason):
    wechat.answers[request_name] = answer

    with pytest.raises(RuntimeError, match=reason):
        start()

    assert [name for name, _, _ in wechat.requests].count("jslogin") == 1
