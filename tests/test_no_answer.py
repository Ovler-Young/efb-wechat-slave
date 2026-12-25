import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock

import pytest
import requests
from ehforwarderbot import MsgType, coordinator
from test_cleanup_dump import make_bot

from efb_wechat_slave import WeChatChannel, slave_message
from efb_wechat_slave.chats import ChatManager
from efb_wechat_slave.slave_message import SlaveMessageManager
from efb_wechat_slave.vendor import wxpy
from efb_wechat_slave.vendor.itchat import config
from efb_wechat_slave.vendor.itchat.components import login
from efb_wechat_slave.vendor.itchat.components.messages import (
    get_download_fn,
    produce_msg,
)
from efb_wechat_slave.vendor.wxpy.api.messages import Registered
from efb_wechat_slave.vendor.wxpy.utils import PuidMap, enhance_connection

SILENCE, DROP = "accept the request and never answer", "close the connection instead of answering"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # Connections stay open after an answer.
    timeout = 1

    def do_GET(self):
        self.server.received += 1
        answer = next(self.server.answers, SILENCE)
        if isinstance(answer, bytes):
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)
            return
        if answer == SILENCE:
            self.connection.recv(1)  # Until the client gives up.
        self.close_connection = True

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
    enhance_connection(bot.core.s)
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


def test_polling_goes_on_logged_in_after_a_check_without_an_answer(server, bot, monkeypatch):
    efb_stops = threading.Event()
    monkeypatch.setattr(login, "exit_event", efb_stops)

    def answers():
        yield SILENCE
        yield SILENCE
        efb_stops.set()
        yield b'window.synccheck={retcode:"0",selector:"0"}'

    server.answers = answers()
    bot.core.receivingRetryCount = 0  # The first error that counts would end the session.
    exit_callback = Mock()

    bot.core.start_receiving(exit_callback, getReceivingFnOnly=True)()

    assert server.received == 3
    exit_callback.assert_not_called()
    assert bot.core.s.cookies
