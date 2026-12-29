"""Every lost or failed login shows a QR code in the master channel until one is scanned."""
import io
import json
import pickle
import threading
import time
from itertools import count
from unittest.mock import Mock

import pytest
from ehforwarderbot import MsgType, coordinator
from pyqrcode import QRCode
from test_browser import ok, wechat  # noqa: F401 (fixture)

import efb_wechat_slave
from efb_wechat_slave import WeChatChannel
from efb_wechat_slave.vendor.itchat import config

EXPIRED = "QR code expired, please scan the new one."
SCAN = "Scan this QR code with WeChat to log in."
LOADING = "Scanned successfully, loading contacts…"
LOGGED_OUT = "WeChat server has logged you out. Scan the QR code to log in again."
SESSION_ENDED = b'window.synccheck={retcode:"1101",selector:"0"}'


def wait_until(condition):
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def qr_png(data):
    buffer = io.BytesIO()
    QRCode(data).png(buffer, scale=10)
    return buffer.getvalue()


@pytest.fixture
def master(monkeypatch, wechat, tmp_path):  # noqa: F811
    """The messages the master channel gets, and a WeChat that gives out a new code each time."""
    sent = []

    def send_message(msg):
        if msg.type == MsgType.Image:
            msg.file.seek(0)
            msg.picture = msg.file.read()
        sent.append(msg)

    codes = count(1)
    wechat.answers["jslogin"] = lambda: (
        f'window.QRLogin.code = 200; window.QRLogin.uuid = "uuid{next(codes)}";'.encode())
    monkeypatch.setattr(coordinator, "master", object(), raising=False)
    monkeypatch.setattr(coordinator, "send_message", send_message)
    monkeypatch.setattr(WeChatChannel, "_", lambda self, text: text)
    monkeypatch.setattr(WeChatChannel, "LOGIN_RETRY_INTERVAL", 0.05)
    monkeypatch.setattr(WeChatChannel, "done_reauth", threading.Event())
    monkeypatch.setattr(efb_wechat_slave.efb_utils, "get_config_path", lambda channel_id: tmp_path / "config.yaml")
    monkeypatch.setattr(efb_wechat_slave.efb_utils, "get_data_path", lambda channel_id: tmp_path)
    monkeypatch.setattr(efb_wechat_slave, "SlaveMessageManager", Mock())
    monkeypatch.setattr(efb_wechat_slave, "ChatManager", Mock())
    return sent


@pytest.fixture
def start(monkeypatch):
    channels = []

    def start():
        # Each channel keeps its own stop flag, which its late threads still see after the test.
        stopping = threading.Event()
        monkeypatch.setattr(WeChatChannel, "_stop_polling_event", stopping)
        channels.append(WeChatChannel())
        channels[-1]._stop_polling_event = stopping
        return channels[-1]

    yield start
    for channel in channels:
        channel.stop_polling()


def texts(sent):
    return [msg.text for msg in sent]


@pytest.mark.parametrize("logout", ["by the server", "by force_log_out"])
def test_logout_brings_a_code_by_itself_and_messages_go_on_once_scanned(wechat, master, start, logout):  # noqa: F811
    channel = start()
    wait_until(lambda: "Successfully logged in." in texts(master))
    old_bot = channel.bot
    before = len(master)

    good = wechat.answers["synccheck"]
    scan = threading.Event()
    answer = wechat.answers["login"]
    wechat.answers["login"] = lambda: answer if scan.is_set() else b"window.code=408;"
    wechat.answers["synccheck"] = SESSION_ENDED  # the saved session is of no use any more
    if logout == "by force_log_out":
        channel.force_log_out()
    wait_until(lambda: texts(master[before:]).count(EXPIRED) >= 2)  # nobody scans: codes go on
    wechat.answers["synccheck"] = good
    scan.set()
    wait_until(lambda: "Switch complete, you can send and receive messages now." in texts(master))

    notice, code, *renewed, loading, done = master[before:]
    assert notice.text.startswith(LOGGED_OUT)
    assert code.type == MsgType.Image and not code.edit and code.text == SCAN
    assert all(msg.edit and msg.edit_media and msg.uid == code.uid for msg in renewed)
    assert loading.text == LOADING and not loading.edit
    assert channel.bot is not old_bot and channel.bot.alive
    wait_until(lambda: not channel._login_lock.locked())
    assert channel.bot.file_helper.send_msg("hi")


def test_refusal_gives_reason_and_link_and_repeats_do_not_fill_the_chat(wechat, master, start):  # noqa: F811
    reason = "登录异常，详见 https://weixin110.qq.com/security/readtemplate?t=a&b=1。"
    link = "https://weixin110.qq.com/security/readtemplate?t=a&b=1"
    accepted = wechat.answers["webwxnewloginpage"]
    wechat.answers["webwxnewloginpage"] = f"<error><message><![CDATA[{reason}]]></message></error>".encode()

    start()  # EFB goes on starting although the login is refused
    wait_until(lambda: texts(master).count(EXPIRED) >= 3)
    wechat.answers["webwxnewloginpage"] = accepted
    wait_until(lambda: "Successfully logged in." in texts(master))

    new = [msg for msg in master if not msg.edit]
    code, failure, link_code, done = new
    assert code.text == SCAN
    assert failure.text == f"Failed to log in to WeChat: {reason}\nTrying again."
    assert (link_code.type, link_code.text, link_code.picture) == (MsgType.Image, link, qr_png(link))
    # The same refusal again changes neither of its two messages.
    assert {msg.uid for msg in master if msg.edit} == {code.uid, failure.uid}
    assert [msg.text for msg in master if msg.uid == failure.uid] == [failure.text, LOADING]


def test_start_without_a_connection_goes_on_and_shows_a_code_once_there_is_one(master, start, monkeypatch):
    url = config.BASE_URL
    monkeypatch.setattr(config, "BASE_URL", "http://127.0.0.1:9")

    channel = start()

    wait_until(lambda: master)
    time.sleep(0.3)  # several attempts
    assert texts(master) == ["Failed to log in to WeChat: Failed to connect to Web WeChat server.\nTrying again."]
    monkeypatch.setattr(config, "BASE_URL", url)
    wait_until(lambda: "Successfully logged in." in texts(master))
    assert [msg.text for msg in master if not msg.edit][1] == SCAN
    assert channel.bot.alive


def test_ended_session_at_start_asks_the_phone_once_then_shows_codes(wechat, master, start, tmp_path):  # noqa: F811
    start().stop_polling()
    wait_until(lambda: "Successfully logged in." in texts(master))
    # What WeChat leaves in a browser, which lets it ask the phone instead of showing a code.
    saved = pickle.loads((tmp_path / "wxpy.pkl").read_bytes())
    saved["cookies"].update(webwxuvid="u", webwx_auth_ticket="t", wxloadtime="1")
    (tmp_path / "wxpy.pkl").write_bytes(pickle.dumps(saved))
    master.clear()

    synced, scanned = wechat.answers["webwxsync"], wechat.answers["login"]
    refused = json.dumps({"BaseResponse": {"Ret": 1101}}).encode()
    checks, syncs = count(), count()
    wechat.answers["webwxsync"] = lambda: refused if next(syncs) == 0 else synced
    wechat.answers["webwxpushloginurl"] = ok(ret="0", uuid="push")
    wechat.answers["login"] = lambda: b"window.code=408;" if next(checks) < 2 else scanned
    start()
    wait_until(lambda: "Successfully logged in." in texts(master))

    assert texts(master) == ["Confirm on your phone.", SCAN, EXPIRED, LOADING, "Successfully logged in."]
    assert [name for name, _, _ in wechat.requests].count("webwxpushloginurl") == 1


@pytest.mark.parametrize("damaged", [b"", pickle.dumps({"version": "1"})[:-5]], ids=["empty", "cut off"])
def test_saved_session_that_cannot_be_read_brings_a_code(master, start, tmp_path, damaged):
    (tmp_path / "wxpy.pkl").write_bytes(damaged)

    start()

    wait_until(lambda: "Successfully logged in." in texts(master))
    assert texts(master) == [SCAN, LOADING, "Successfully logged in."]
    assert pickle.loads((tmp_path / "wxpy.pkl").read_bytes())["loginInfo"]
