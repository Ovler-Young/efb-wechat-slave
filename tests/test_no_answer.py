import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock

import pytest
import requests
from test_cleanup_dump import make_bot
from urllib3.exceptions import ReadTimeoutError

from efb_wechat_slave.slave_message import SlaveMessageManager
from efb_wechat_slave.vendor import wxpy
from efb_wechat_slave.vendor.itchat import config
from efb_wechat_slave.vendor.itchat.components import login
from efb_wechat_slave.vendor.itchat.components.messages import get_download_fn
from efb_wechat_slave.vendor.wxpy.utils import enhance_connection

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
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def bot(server, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TIMEOUT", (5, 0.5))
    bot = make_bot(tmp_path / "wxpy.pkl")
    bot.user_agent = "test"
    bot.self.user_name = "@me"
    url = f"http://127.0.0.1:{server.server_port}"
    bot.core.loginInfo.update(url=url, fileUrl=url)
    bot.core.s.cookies.set("webwx_data_ticket", "ticket")
    enhance_connection(bot.core.s)
    yield bot
    bot.core.s.close()


@pytest.mark.parametrize("app_message", [None, "image", "file"])
def test_download_without_an_answer_is_given_up_after_the_second_request(server, bot, app_message):
    server.answers = iter([])
    manager = SlaveMessageManager.__new__(SlaveMessageManager)
    manager.bot = bot
    raw = {"MsgId": "42", "FromUserName": "@friend", "MediaId": "media", "FileName": "name"}
    if app_message is None:
        raw.update(Type="Sticker", Text=get_download_fn(bot.core, bot.core.loginInfo["url"], "42"))
    else:
        raw.update(Type="Sharing", Text="name")

    with pytest.raises(requests.ConnectionError) as raised:
        manager.save_file(wxpy.Message(raw, bot), app_message)

    assert isinstance(raised.value.args[0].reason, ReadTimeoutError)
    assert server.received == 2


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
