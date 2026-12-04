import io
import json
from http.client import RemoteDisconnected
from types import SimpleNamespace

import pytest
import requests
from ehforwarderbot import MsgType
from ehforwarderbot.exceptions import EFBMessageError
from test_reauth import make_channel, text_message
from urllib3.exceptions import ProtocolError

from efb_wechat_slave import wxpy

CONTENT = b"original content"
SEND_METHODS = {MsgType.Text: "send_msg", MsgType.File: "send_file",
                MsgType.Image: "send_image", MsgType.Video: "send_video"}


def connection_aborted(reason):
    return requests.ConnectionError(ProtocolError("Connection aborted.", reason))


def dropped():
    return connection_aborted(
        RemoteDisconnected("Remote end closed connection without response"))


def outgoing_message(msg_type):
    if msg_type == MsgType.Text:
        return text_message()
    return SimpleNamespace(chat=SimpleNamespace(uid="puid"), uid="outgoing",
                           type=msg_type, text="", edit=False, target=None,
                           file=io.BytesIO(CONTENT), filename="name", path=None,
                           mime="image/png")


def script_attempts(chat, msg_type, *errors):
    """
    Make each attempt to send fail with the next of ``errors``, then succeed.
    Returns what each attempt read: the text, or the content of the file.
    """
    attempts = []
    remaining = list(errors)
    sent = chat.send_msg.return_value

    def send(*args, file=None):
        attempts.append(file.read() if file else args[0])
        if remaining:
            raise remaining.pop(0)
        return sent

    getattr(chat, SEND_METHODS[msg_type]).side_effect = send
    return attempts


@pytest.mark.parametrize("msg_type", SEND_METHODS)
def test_send_is_retried_once_when_the_connection_is_dropped(monkeypatch, tmp_path, msg_type):
    channel = make_channel(monkeypatch, tmp_path, bot_factory=None)
    attempts = script_attempts(channel.bot.chat, msg_type, dropped())

    result = channel.send_message(outgoing_message(msg_type))

    assert attempts == ["hello" if msg_type == MsgType.Text else CONTENT] * 2
    assert json.loads(result.uid) == [["puid", "old id", "old local id"]]


def test_send_fails_when_the_connection_is_dropped_twice(monkeypatch, tmp_path):
    channel = make_channel(monkeypatch, tmp_path, bot_factory=None)
    second = dropped()
    attempts = script_attempts(channel.bot.chat, MsgType.Text, dropped(), second)

    with pytest.raises(requests.ConnectionError) as raised:
        channel.send_message(text_message())

    assert raised.value is second
    assert len(attempts) == 2


@pytest.mark.parametrize("error, expected", [
    (requests.ReadTimeout("read timed out"), requests.ReadTimeout),
    (requests.ConnectTimeout("connect timed out"), requests.ConnectTimeout),
    # A stall while writing the request is reported as an aborted connection.
    (connection_aborted(TimeoutError("timed out")), requests.ConnectionError),
    (wxpy.ResponseError(1205, "too fast"), EFBMessageError),
], ids=["read timeout", "connect timeout", "write timeout", "WeChat error code"])
def test_other_send_failures_are_not_retried(monkeypatch, tmp_path, error, expected):
    channel = make_channel(monkeypatch, tmp_path, bot_factory=None)
    attempts = script_attempts(channel.bot.chat, MsgType.Text, error)

    with pytest.raises(expected):
        channel.send_message(text_message())

    assert len(attempts) == 1


def test_message_is_sent_when_marking_the_chat_as_read_is_dropped(monkeypatch, tmp_path):
    channel = make_channel(monkeypatch, tmp_path, bot_factory=None)
    channel.bot.chat.mark_as_read.side_effect = dropped()

    channel.send_message(text_message())

    channel.bot.chat.send_msg.assert_called_once_with("hello")
    channel.logger.exception.assert_called_once()
