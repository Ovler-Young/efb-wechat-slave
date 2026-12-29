"""Chats and names that are looked up in what WeChat sent."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from efb_wechat_slave import WeChatChannel
from efb_wechat_slave.vendor import wxpy
from efb_wechat_slave.vendor.wxpy.api.consts import ATTACHMENT, NOTE, PICTURE
from efb_wechat_slave.vendor.wxpy.utils import PuidMap


@pytest.fixture
def channel():
    """A channel that knows a friend and an official account."""
    core = Mock(set_alias=Mock(return_value={"BaseResponse": {"Ret": 0, "ErrMsg": ""}}))
    bot = SimpleNamespace(core=core, puid_map=SimpleNamespace(get_puid=lambda chat: chat.user_name.lstrip("@")))
    channel = WeChatChannel.__new__(WeChatChannel)
    channel._ = lambda text: text
    channel._logged_in = threading.Event()
    channel._logged_in.set()
    channel.bot = SimpleNamespace(core=core, search=wxpy.Chats([
        wxpy.Friend({"UserName": "@1a2b", "NickName": "Alice"}, bot),
        wxpy.MP({"UserName": "@3c4d", "NickName": "News"}, bot),
    ]).search)
    return channel


@pytest.mark.parametrize("param, alias, answer", [
    ("1a2b her name", "her name", '"Alice" now has remark name "her name".'),
    ("1a2b", "", 'Remark name of "Alice" has been removed.'),
])
def test_alias_is_set_for_the_friend_with_the_id(channel, param, alias, answer):
    assert channel.set_alias(param) == answer
    channel.bot.core.set_alias.assert_called_once_with(userName="@1a2b", alias=alias)


@pytest.mark.parametrize("param, answer", [
    ("3c4d x", "Remark name is only applicable to friends."),
    ("Alice x", "Chat Alice is not found."),
])
def test_alias_is_refused_for_anything_but_the_id_of_a_friend(channel, param, answer):
    assert channel.set_alias(param) == answer
    channel.bot.core.set_alias.assert_not_called()


def test_alias_is_refused_when_two_friends_share_the_id(channel, tmp_path):
    puid_map = PuidMap(str(tmp_path / "puid.pkl"))
    bot = SimpleNamespace(core=channel.bot.core, puid_map=puid_map)
    friends = wxpy.Chats([wxpy.Friend({"UserName": name, "NickName": "Bob"}, bot) for name in ("@5e6f", "@7a8b")])
    channel.bot.search = friends.search
    puid = friends[0].puid
    assert friends[1].puid == puid
    assert channel.set_alias(f"{puid} boss").startswith("Nothing was changed: 2 chats share the ID")
    channel.bot.core.set_alias.assert_not_called()


def test_refusal_by_wechat_is_answered(channel):
    channel.bot.core.set_alias.return_value = {"BaseResponse": {"Ret": 1205, "ErrMsg": "too fast"}}
    assert channel.set_alias("1a2b x") == "Error occurred while processing (SA01).\n\n1205: 'too fast'"


def message(**raw):
    msg = wxpy.Message.__new__(wxpy.Message)
    msg.raw = raw
    return msg


XML = "<msg><appmsg><title>a&amp;b.pdf</title></appmsg><appinfo><appname>{}</appname></appinfo></msg>"


def test_file_is_named_as_in_the_xml_with_the_app_it_came_from():
    msg = message(Type=ATTACHMENT, FileName="a&amp;b.pdf", Content=XML.format("Notes"))
    assert (msg.file_name, msg.app_name) == ("a&b.pdf", "Notes")
    msg = message(Type=ATTACHMENT, FileName="a.pdf", Content="not XML")
    assert (msg.file_name, msg.app_name) == ("a.pdf", None)
    # The name of a picture is made up by itchat, with the extension it needs.
    msg = message(Type=PICTURE, FileName="1.gif", Content=XML.format(""))
    assert (msg.file_name, msg.app_name) == ("1.gif", None)


def test_recall_without_an_id_is_an_ordinary_note():
    assert message(Type=NOTE, Content="<sysmsg type='revokemsg'><msgid>7</msgid></sysmsg>").recalled_message_id == 7
    assert message(Type=NOTE, Content="<sysmsg type='revokemsg'/>").recalled_message_id is None
