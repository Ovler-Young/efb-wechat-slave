import json
import pickle
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ehforwarderbot.__main__ import exit_event

from efb_wechat_slave.vendor import itchat
from efb_wechat_slave.vendor.itchat.storage.templates import User
from efb_wechat_slave.vendor.wxpy.api.bot import Bot


@pytest.fixture(autouse=True)
def clear_exit_event():
    yield
    exit_event.clear()


def make_bot(cache_path):
    """A logged-in bot that has read everything up to position 1."""
    core = itchat.Core()
    core.useHotReload = True
    core.hotReloadDir = str(cache_path)
    core.alive = True
    core.s.cookies.set("wxuin", "12345")
    core.loginInfo.update(
        url="https://wx.example", skey="", wxsid="sid", wxuin="12345", deviceid="id",
        pass_ticket="ticket", logintime=0, BaseRequest={}, synckey="1_1",
        SyncKey={"List": [{"Key": 1, "Val": 1}]}, User=User({"UserName": "@me"}))

    bot = Bot.__new__(Bot)
    bot.core = core
    bot.cache_path = str(cache_path)
    bot.self = SimpleNamespace(name="me")
    bot.listening_thread = None
    bot.temp_dir = Mock()
    return bot


def serve(core, checks):
    """
    Stand in for the WeChat server, which has one message after position 1.

    Every synccheck takes its result from ``checks``; after the last one the
    session has ended. Returns the list the requests are recorded in.
    """
    requests = []

    def get(url, **kwargs):
        requests.append(url.rsplit("/", 1)[1])
        selector = next(checks, None)
        retcode = "1101" if selector is None else "0"
        return Mock(text=f'window.synccheck={{retcode:"{retcode}",selector:"{selector or 0}"}}')

    def post(url, data, **kwargs):
        position = json.loads(data)["SyncKey"]["List"][0]["Val"]
        requests.append(f"webwxsync from {position}")
        messages = [{"MsgType": 1, "FromUserName": "@friend", "ToUserName": "@me",
                     "Content": "hello", "Url": ""}] if position == 1 else []
        key = {"List": [{"Key": 1, "Val": 2}]}
        return Mock(content=json.dumps({
            "BaseResponse": {"Ret": 0 if core.s.cookies else 1101}, "SyncKey": key,
            "SyncCheckKey": key, "AddMsgList": messages, "ModContactList": []}).encode())

    core.s.get, core.s.post = get, post
    return requests


def queued_texts(core):
    return [core.msgList.get_nowait()["Text"] for _ in range(core.msgList.qsize())]


def test_cleanup_keeps_saved_login_when_polling_stops_at_once(tmp_path):
    """
    Stopping the bot must not save a session that the polling thread has
    already cleared on its way out; otherwise the next start needs a new
    QR code scan.
    """
    cache_path = tmp_path / "wxpy.pkl"
    bot = make_bot(cache_path)

    # The polling thread notices the stop and logs out (clearing cookies)
    # as soon as the session is closed.
    bot.core.s.close = lambda: bot.core.logout()

    bot.cleanup()

    with open(cache_path, "rb") as f:
        assert pickle.load(f)["cookies"] == {"wxuin": "12345"}


def test_message_arriving_while_efb_stops_is_delivered_once_after_the_next_start(tmp_path):
    def stop_during_check():
        exit_event.set()
        yield "2"

    cache_path = tmp_path / "wxpy.pkl"
    bot = make_bot(cache_path)
    requests = serve(bot.core, stop_during_check())
    exit_callback = Mock()

    bot.core.start_receiving(exit_callback, getReceivingFnOnly=True)()
    # EFB stops its channels twice: when it gets the signal, and when it exits.
    bot.cleanup()
    bot.cleanup()
    exit_event.clear()

    # Neither fetched the message nor logged out.
    assert requests == ["synccheck"]
    exit_callback.assert_not_called()

    core = itchat.Core()
    requests = serve(core, iter(["0"]))
    session_ended = threading.Event()
    assert core.load_login_status(str(cache_path), exitCallback=session_ended.set)
    assert session_ended.wait(5)

    assert requests == ["webwxsync from 1", "synccheck", "synccheck"]
    assert queued_texts(core) == ["hello"]


def test_polling_fetches_messages_and_reports_a_logout_while_efb_runs(tmp_path):
    bot = make_bot(tmp_path / "wxpy.pkl")
    requests = serve(bot.core, iter(["2"]))
    exit_callback = Mock()

    bot.core.start_receiving(exit_callback, getReceivingFnOnly=True)()

    assert requests == ["synccheck", "webwxsync from 1", "synccheck"]
    assert queued_texts(bot.core) == ["hello"]
    exit_callback.assert_called_once_with()
    assert not bot.core.s.cookies
