import socket
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import StreamRequestHandler
from unittest.mock import Mock

import pytest
import requests
from curl_cffi import CurlECode
from curl_cffi import requests as curl
from ehforwarderbot import MsgType, coordinator
from test_cleanup_dump import make_bot

from efb_wechat_slave import WeChatChannel, slave_message
from efb_wechat_slave.chats import ChatManager
from efb_wechat_slave.slave_message import SlaveMessageManager
from efb_wechat_slave.vendor import itchat, wxpy
from efb_wechat_slave.vendor.itchat import browser, config
from efb_wechat_slave.vendor.itchat.components import login
from efb_wechat_slave.vendor.itchat.components.messages import (
    get_download_fn,
    produce_msg,
)
from efb_wechat_slave.vendor.wxpy.api.messages import Registered
from efb_wechat_slave.vendor.wxpy.utils import PuidMap

SILENCE, DROP = "accept the request and never answer", "close the connection instead of answering"
CUT, STALL = "close the connection within the answer", "send a part of the answer and nothing more"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # Connections stay open after an answer.
    timeout = 20  # Longer than any client here waits.

    def do_GET(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.received += 1
        answer = next(self.server.answers, SILENCE)
        if isinstance(answer, bytes):
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)
            return
        if answer in (CUT, STALL):
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\npart")
        if answer in (SILENCE, STALL):
            self.connection.recv(1)  # Until the client gives up.
        self.close_connection = True

    do_POST = do_GET

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    """Treats the requests as listed in ``answers``, and leaves any further ones without an answer."""
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.received = 0
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def bot(server, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TIMEOUT", (5, 0.5))
    bot = make_bot(tmp_path / "wxpy.pkl")
    bot.user_agent = "test"
    bot.self = wxpy.User(bot.core.loginInfo["User"], bot)
    url = f"http://127.0.0.1:{server.server_port}"
    bot.core.loginInfo.update(url=url, fileUrl=url)
    bot.core.s.cookies.set("webwx_data_ticket", "ticket")
    yield bot
    bot.core.s.close()


@pytest.fixture
def sent(monkeypatch):
    """The messages sent to the master channel, each with the content of its file."""
    sent = []
    monkeypatch.setattr(coordinator, "master", object(), raising=False)
    monkeypatch.setattr(coordinator, "send_message", lambda msg: sent.append((msg, msg.file and msg.file.read())))
    return sent


@pytest.fixture
def receive(bot, tmp_path):
    """Receive a message of Alice in the group Family."""
    me, alice = {"UserName": "@me", "NickName": "me"}, {"UserName": "@a", "NickName": "Alice"}
    bot.core.chatroomList.append(
        {"UserName": "@@1", "NickName": "Family", "MemberList": [me, alice], "Self": {"DisplayName": "me"}})
    bot.puid_map = PuidMap(str(tmp_path / "wxpy_puid.pkl"))
    bot.registered = Registered(bot)
    channel = WeChatChannel.__new__(WeChatChannel)
    channel._ = str
    channel.bot = bot
    channel.flag = {"system_chats_to_include": [], "app_shared_link_mode": "image"}.get
    channel._stop_polling_event = threading.Event()
    channel.chats = ChatManager(channel)
    SlaveMessageManager(channel)

    def receive(content="", **fields):
        [raw] = produce_msg(bot.core, [{
            "MsgId": "42", "NewMsgId": 42, "FromUserName": "@@1", "ToUserName": "@me", "MediaId": "media", "Url": "",
            "FileName": "report.pdf", "Content": "@a:<br/>" + content, **fields}])
        msg = wxpy.Message(raw, bot)
        bot.registered.get_config(msg).func(msg)

    yield receive
    bot.puid_map.close()


def shared(kind):
    return {"MsgType": 49, "AppMsgType": 5, "content": f"<msg><appmsg><title>report.pdf</title><type>{kind}</type>"
            "<url>https://a.example</url></appmsg><appinfo><appname>App</appname></appinfo></msg>"}


NO_PICTURE = "[Failed to download the picture, please check your phone.]"
NO_FILE = "[Failed to download the file, please check your phone.]"
# What is received, the type and text it is sent with, and what the text ends with if the download fails.
MESSAGES = {
    "picture": ({"MsgType": 3}, MsgType.Image, "", NO_PICTURE),
    "video": ({"MsgType": 43}, MsgType.Video, "", "[Failed to download the video message, please check your phone.]"),
    "voice": ({"MsgType": 34}, MsgType.Voice, "", "[Failed to download the voice message, please check your phone.]"),
    "file": ({"MsgType": 49, "AppMsgType": 6}, MsgType.File, "report.pdf", NO_FILE),
    "shared picture": (shared(2), MsgType.Image, "Via App", "\n" + NO_PICTURE),
    "shared link as a picture": (
        shared(5), MsgType.Image, "report.pdf\n\nhttps://a.example\nVia App", "\n" + NO_PICTURE),
    "shared file": (shared(6), MsgType.File, "report.pdf sent via App", NO_FILE),
}


@pytest.mark.parametrize("server_does, requests_made", [("answer", 1), ("not answer", 2), ("refuse", 0)])
@pytest.mark.parametrize("kind", MESSAGES)
def test_message_is_sent_once_with_its_file_or_a_text(
        server, receive, sent, caplog, kind, server_does, requests_made):
    fields, msg_type, text, failed = MESSAGES[kind]
    server.answers = iter([b"content"] if server_does == "answer" else [])
    if server_does == "refuse":
        server.shutdown()
        server.server_close()

    receive(**fields)

    [(msg, content)] = sent
    logged = [record.getMessage() for record in caplog.records if record.name == SlaveMessageManager.__module__]
    assert (msg.chat.name, msg.author.name) == ("Family", "Alice")
    if server_does == "answer":
        assert (msg.type, msg.text, content, logged) == (msg_type, text, b"content", [])
    else:
        assert msg.type in (MsgType.Text, MsgType.Unsupported)
        assert (msg.text, content) == (text + failed, None)
        assert logged == ["[42] File not received: ConnectionError"]
    assert server.received == requests_made


@pytest.mark.parametrize("kind", MESSAGES)
def test_download_broken_off_by_a_stop_is_not_sent_as_failed(server, bot, receive, sent, monkeypatch, kind):
    efb_stops = threading.Event()
    monkeypatch.setattr(slave_message, "exit_event", efb_stops)

    def stop():
        efb_stops.set()
        bot.cleanup()  # The stop event of the channel is set only after this.
        yield DROP

    server.answers = stop()

    with pytest.raises(requests.ConnectionError):
        receive(**MESSAGES[kind][0])

    assert not sent


def test_request_on_a_connection_the_server_has_dropped_is_repeated(server, bot):
    server.answers = iter([b"first", DROP, b"second", DROP, b'{"Seq": 0, "MemberList": []}'])
    download = get_download_fn(bot.core, bot.core.loginInfo["url"], "42")

    assert [download(), download()] == [b"first", b"second"]
    assert bot.core.get_contact(update=True, timeout=config.TIMEOUT) == []
    assert server.received == 5


@pytest.mark.parametrize("method, server_does, error, dropped", [
    ("GET", CUT, requests.exceptions.ChunkedEncodingError, False),
    # The channel sends a message again only if the connection was dropped before an answer.
    ("POST", SILENCE, requests.ReadTimeout, False),
    ("POST", DROP, requests.ConnectionError, True),
    ("POST", CUT, requests.exceptions.ChunkedEncodingError, False),
    ("POST", STALL, requests.ConnectionError, False),
])
def test_request_that_may_have_arrived_is_not_repeated(server, method, server_does, error, dropped):
    server.answers = iter([server_does])

    with pytest.raises(requests.RequestException) as raised:
        itchat.Core().s.request(method, f"http://127.0.0.1:{server.server_port}", data=b"{}", timeout=1)

    assert type(raised.value) is error
    assert WeChatChannel._is_dropped_connection(raised.value) == dropped
    assert server.received == 1


def test_connection_that_cannot_be_made_does_not_count_as_dropped():
    with pytest.raises(requests.ConnectionError) as raised:
        itchat.Core().s.post("http://127.0.0.1:9", data=b"{}", timeout=1)

    assert not WeChatChannel._is_dropped_connection(raised.value)


def test_get_is_repeated_once_without_an_answer_even_if_it_could_not_connect_at_first(server, monkeypatch):
    server.answers = iter([DROP, b"content"])
    request, failures = curl.Session.request, [curl.RequestsError("", CurlECode.COULDNT_CONNECT)]

    def connect_later(*args, **kwargs):
        if failures:
            raise failures.pop()
        return request(*args, **kwargs)

    monkeypatch.setattr(curl.Session, "request", connect_later)

    assert itchat.Core().s.get(f"http://127.0.0.1:{server.server_port}").content == b"content"
    assert server.received == 2


ANSWER, STREAM_ERROR = "answer", "end the stream with an error instead of answering"
ANSWER_AND_END = "answer, then end the connection"


class Http2Handler(StreamRequestHandler):
    timeout = Handler.timeout

    def send(self, kind, flags, stream, payload=b""):
        self.wfile.write(len(payload).to_bytes(3, "big") + bytes([kind, flags]) + stream + payload)

    def handle(self):
        self.rfile.read(24)  # The greeting of the client.
        self.send(4, 0, bytes(4))  # The settings.
        while head := self.rfile.read(9):
            self.rfile.read(int.from_bytes(head[:3], "big"))
            if head[3] > 1 or not head[4] & 1:  # Only headers or data with the end flag complete a request.
                continue
            self.server.received += 1
            does = next(self.server.answers)
            if does in (ANSWER, ANSWER_AND_END):
                self.send(1, 5, head[5:], b"\x88")  # Status 200 without a body.
            elif does == STREAM_ERROR:
                self.send(3, 0, head[5:], (2).to_bytes(4, "big"))
            if does in (DROP, ANSWER_AND_END):
                self.connection.shutdown(socket.SHUT_WR)
                self.server.ended.set()
                self.rfile.read()  # A request that is still sent here is lost.
                break


@pytest.fixture
def http2(server, monkeypatch):
    """The server and the client speak HTTP/2, without encryption."""
    server.RequestHandlerClass, server.ended = Http2Handler, threading.Event()
    monkeypatch.setattr(browser.curl, "Session", partial(curl.Session, http_version="v2_prior_knowledge"))


def test_message_is_sent_once_after_the_server_has_ended_the_idle_connection(server, http2):
    server.answers = iter([ANSWER_AND_END, ANSWER])
    session, url = itchat.Core().s, f"http://127.0.0.1:{server.server_port}"
    session.post(url, data=b"{}")
    assert server.ended.wait(5)

    assert session.post(url, data=b"{}").status_code == 200
    assert server.received == 2


@pytest.mark.parametrize("server_does", [DROP, STREAM_ERROR])
def test_check_counts_as_dropped_over_http2_but_a_message_is_not_sent_again(server, http2, bot, server_does):
    server.answers = iter([server_does] * 3)

    assert bot.core.sync_check() == "2"
    with pytest.raises(requests.ConnectionError) as raised:
        bot.core.s.post(bot.core.loginInfo["url"], data=b"{}")

    assert not WeChatChannel._is_dropped_connection(raised.value)
    assert server.received == 3


NO_NEWS = (b'{"BaseResponse": {"Ret": 0}, "SyncKey": {}, "SyncCheckKey": {"List": []}, '
           b'"AddMsgList": [], "ModContactList": []}')


# After a check that was dropped twice, the messages are fetched without a further check.
@pytest.mark.parametrize("failures", [[SILENCE, SILENCE], [DROP, DROP, NO_NEWS], [STALL]])
def test_polling_goes_on_logged_in_after_a_check_without_an_answer(server, bot, monkeypatch, failures):
    efb_stops = threading.Event()
    monkeypatch.setattr(login, "exit_event", efb_stops)

    def answers():
        yield from failures
        efb_stops.set()
        yield b'window.synccheck={retcode:"0",selector:"0"}'

    server.answers = answers()
    bot.core.receivingRetryCount = 0  # The first error that counts would end the session.
    exit_callback = Mock()

    bot.core.start_receiving(exit_callback, getReceivingFnOnly=True)()

    assert server.received == len(failures) + 1
    exit_callback.assert_not_called()
    assert bot.core.s.cookies
