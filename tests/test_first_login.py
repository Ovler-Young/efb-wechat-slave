import threading
import time
from unittest.mock import Mock

import pytest
from ehforwarderbot import coordinator
from ehforwarderbot.exceptions import EFBChatNotFound, EFBMessageError
from test_reauth import make_bot, recall_of_sent_message, text_message

import efb_wechat_slave
from efb_wechat_slave import WeChatChannel

NOT_LOGGED_IN = "WeChat is not logged in yet, waiting for a QR code scan."


def message():
    msg = text_message()
    msg.chat = Mock(uid="puid")  # Comparable with the channel's own chats.
    return msg


@pytest.fixture
def start_channel(monkeypatch, tmp_path):
    """Start a channel whose first login gets its session from ``bot_factory``."""
    monkeypatch.setattr(WeChatChannel, "_", lambda self, text: text)
    monkeypatch.setattr(WeChatChannel, "done_reauth", threading.Event())
    monkeypatch.setattr(WeChatChannel, "_stop_polling_event", threading.Event())
    monkeypatch.setattr(efb_wechat_slave.efb_utils, "get_config_path",
                        lambda channel_id: tmp_path / "config.yaml")
    monkeypatch.setattr(efb_wechat_slave.efb_utils, "get_data_path",
                        lambda channel_id: tmp_path)
    monkeypatch.setattr(efb_wechat_slave, "SlaveMessageManager", Mock())
    monkeypatch.setattr(coordinator, "master", object(), raising=False)
    monkeypatch.setattr(coordinator, "send_message", Mock())

    def start(bot_factory):
        bot = make_bot("first")
        chats = Mock(get_wxpy_chat_by_uid=lambda uid: bot.chat)
        chats.get_chats.return_value = ["chat"]
        monkeypatch.setattr(efb_wechat_slave, "ChatManager", lambda channel: chats)
        monkeypatch.setattr(efb_wechat_slave.wxpy, "Bot",
                            lambda **kwargs: bot_factory(bot, **kwargs))
        return WeChatChannel(), bot

    return start


def test_qr_code_at_start_does_not_hold_up_efb_and_wechat_joins_once_scanned(start_channel):
    logins = []
    scanned = threading.Event()

    def bot_factory(bot, qr_callback, **kwargs):
        logins.append(qr_callback)
        qr_callback(uuid="uuid", status="0")
        assert scanned.wait(5)
        return bot

    channel, bot = start_channel(bot_factory)
    login_thread, = (t for t in threading.enumerate() if t.name == "EWS first login thread")
    assert login_thread.daemon

    # While waiting for the scan, everything fails fast without a session.
    started = time.monotonic()
    assert channel.get_chats() == []
    with pytest.raises(EFBChatNotFound):
        channel.get_chat("puid")
    with pytest.raises(EFBMessageError, match=NOT_LOGGED_IN):
        channel.send_message(message())
    with pytest.raises(EFBMessageError, match=NOT_LOGGED_IN):
        channel.send_status(recall_of_sent_message())
    assert channel.reauth(command=True) == NOT_LOGGED_IN
    assert channel.get_chat_list() == NOT_LOGGED_IN
    assert time.monotonic() - started < 1
    assert len(logins) == 1

    bot_started = threading.Event()
    bot.start.side_effect = bot_started.set
    polling = threading.Thread(target=channel.poll)
    polling.start()
    scanned.set()
    assert bot_started.wait(5)
    assert polling.is_alive()

    assert channel.get_chats() == ["chat"]
    assert channel.get_chat("puid") is channel.chats.search_chat.return_value
    channel.send_message(message())
    bot.chat.send_msg.assert_called_once_with("hello")

    channel.stop_polling()
    polling.join(5)
    assert not polling.is_alive()
    bot.cleanup.assert_called_once_with()


def test_stopping_while_waiting_for_scan_leaves_the_login_alone(start_channel):
    scanned = threading.Event()

    def bot_factory(bot, qr_callback, **kwargs):
        qr_callback(uuid="uuid", status="0")
        scanned.wait(5)
        return bot

    channel, bot = start_channel(bot_factory)
    polling = threading.Thread(target=channel.poll)
    polling.start()

    channel.stop_polling()
    polling.join(5)
    scanned.set()

    assert not polling.is_alive()
    bot.start.assert_not_called()
    bot.cleanup.assert_not_called()


def test_saved_session_is_logged_in_before_start_goes_on(start_channel):
    def bot_factory(bot, **kwargs):
        time.sleep(0.2)
        return bot

    channel, bot = start_channel(bot_factory)

    assert channel.get_chats() == ["chat"]
    assert channel.bot is bot


def test_failure_before_any_qr_code_stops_the_start(start_channel):
    def bot_factory(bot, **kwargs):
        raise ConnectionError("Failed to connect to Web WeChat server.")

    with pytest.raises(ConnectionError):
        start_channel(bot_factory)
