import io
import logging
import queue
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree as ETree

import pytest
import requests
from ehforwarderbot import MsgType, coordinator
from PIL import Image

from efb_wechat_slave.slave_message import SlaveMessageManager
from efb_wechat_slave.vendor.wxpy import MP, Bot, Message
from efb_wechat_slave.vendor.wxpy.api.consts import SHARING, STICKER, TEXT
from efb_wechat_slave.vendor.wxpy.api.messages import Registered


def test_slave_message_get_node_text():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <root>
        <item>
            <child>Text</child>
        </item>
        <emptyItem/>
    </root>
    """

    root = ETree.fromstring(xml)

    assert SlaveMessageManager.get_node_text(root, "./item/child", "") == "Text"
    assert SlaveMessageManager.get_node_text(root, "./item/non_existing", "fallback") == "fallback"
    assert SlaveMessageManager.get_node_text(root, "./emptyItem", "fallback") == "fallback"


def test_sharing_chat_record_preview():
    manager = SlaveMessageManager.__new__(SlaveMessageManager)
    manager.logger = Mock()
    manager._ = lambda text: text
    manager.wechat_text_msg = lambda msg: msg.text
    msg = Message.__new__(Message)
    msg.bot = SimpleNamespace(friends=list, mps=list)
    msg.raw = {'Type': SHARING, 'Text': '群聊的聊天记录', 'FromUserName': '@friend', 'Content': """<msg><appmsg>
        <type>40</type><realinnertype>19</realinnertype>
        <title>群聊的聊天记录</title><des>甲: hello
乙: [图片]</des><url>https://weixin.qq.com/upgrade</url>
        <xmlfulllen>86732</xmlfulllen>
    </appmsg></msg>"""}

    assert manager.wechat_sharing_msg(msg) == (
        '群聊的聊天记录\n\n甲: hello\n乙: [图片]\n\n'
        '[Chat record preview. Open WeChat to view the full record.]'
    )


def test_links_in_a_text_post_of_an_official_account_are_not_shown_as_html(monkeypatch):
    manager = SlaveMessageManager.__new__(SlaveMessageManager)
    manager.channel = SimpleNamespace(_stop_polling_event=threading.Event(), flag=lambda name: False)
    manager.logger = Mock()
    manager.get_chat_and_author = lambda msg: (Mock(), Mock())
    monkeypatch.setattr(coordinator, 'master', object(), raising=False)
    send_message = Mock()
    monkeypatch.setattr(coordinator, 'send_message', send_message)
    # The tags and their attributes as WeChat writes them.
    title = (
        '团购链接\n<a class="weapp_text_link" data-miniprogram-appid="d3gy" '
        'data-miniprogram-applink="#小程序://快团团/txTSEiIY" data-miniprogram-nickname="快团团" '
        'data-miniprogram-path="cGFn" data-miniprogram-servicetype="" data-miniprogram-type="text" '
        'target="_blank" href="javascript:void(0);">限量试吃</a>【点击蓝字下单】\n'
        '<a class="normal_text_link" data-itemshowtype="0" target="_blank" '
        'href="https://mp.weixin.qq.com/s?__biz=a&amp;mid=1">上一篇</a> '
        '<a class="wx_topic_link" data-topic="1" style="color: #576B95 !important;" topic-id="x" href="">#话题</a>'
    )
    item = ETree.Element('item')
    ETree.SubElement(item, 'title').text = title
    ETree.SubElement(item, 'url').text = 'http://mp.weixin.qq.com/s?__biz=b'
    content = ETree.Element('msg')
    ETree.SubElement(ETree.SubElement(content, 'mmreader'), 'category').append(item)

    manager.wechat_sharing_msg(SimpleNamespace(
        id='42', raw={'Content': ETree.tostring(content, encoding='unicode')},
        articles=Message.articles.fget(SimpleNamespace(
            type=SHARING, sender=MP.__new__(MP), raw={'Content': ETree.tostring(content, encoding='unicode')}))))

    link = send_message.call_args[0][0].attributes
    assert link.title == '团购链接\n限量试吃【点击蓝字下单】\n上一篇 #话题'
    assert link.description == ('限量试吃: #小程序://快团团/txTSEiIY\n'
                                '上一篇: https://mp.weixin.qq.com/s?__biz=a&mid=1')


@pytest.fixture
def receive_sticker(monkeypatch):
    """Receive a sticker for which WeChat gives ``answer``. Returns what is sent to the master channel."""
    manager = SlaveMessageManager.__new__(SlaveMessageManager)
    manager.channel = SimpleNamespace(_stop_polling_event=threading.Event())
    manager.logger = logging.getLogger('efb_wechat_slave.slave_message')
    manager._ = lambda text: text
    manager.get_chat_and_author = lambda msg: (Mock(), Mock())
    monkeypatch.setattr(coordinator, 'master', object(), raising=False)
    send_message = Mock()
    monkeypatch.setattr(coordinator, 'send_message', send_message)

    def receive(content, answer, has_product_id=0, **fields):
        def get_file(path):
            assert content, 'Requested a sticker with an empty Content'
            if isinstance(answer, Exception):
                raise answer
            Path(path).write_bytes(answer)

        manager.wechat_sticker_msg(SimpleNamespace(
            id='42', type=STICKER, file_size='', file_name='sticker.gif', get_file=get_file,
            raw={'MsgType': 47, 'Content': content, 'HasProductId': has_product_id, **fields}))
        send_message.assert_called_once()
        return send_message.call_args[0][0]

    return receive


FAILED = '[Failed to download the sticker, please check your phone.]'
FROM_SHOP = '[WeChat does not pass stickers from its sticker shop to web logins, please check your phone.]'


@pytest.mark.parametrize('content, answer, has_product_id, text, reason', [
    ('', None, 1, FROM_SHOP, 'HasProductId: 1, length of Content: 0, answer: not requested'),
    ('', None, 0, FAILED, 'HasProductId: 0, length of Content: 0, answer: not requested'),
    ('<msg/>', b'', 0, FAILED, 'HasProductId: 0, length of Content: 6, answer: 0 bytes'),
    ('<msg/>', b'<!DOCTYPE html><html></html>', 0, FAILED,
     'HasProductId: 0, length of Content: 6, answer: 28 bytes, text/html'),
    ('<msg/>', requests.ReadTimeout('address of the request'), 0, FAILED,
     'HasProductId: 0, length of Content: 6, answer: ReadTimeout'),
    ('<msg/>', b'GIF89a', 0, FAILED, 'HasProductId: 0, length of Content: 6, answer: UnidentifiedImageError'),
])
def test_sticker_without_a_picture_is_named_and_logged(
        receive_sticker, caplog, content, answer, has_product_id, text, reason):
    efb_msg = receive_sticker(content, answer, has_product_id)

    assert (efb_msg.type, efb_msg.text, efb_msg.file) == (MsgType.Unsupported, text, None)
    assert [record.levelname for record in caplog.records] == ['ERROR']
    assert caplog.messages[0].startswith('[42] Sticker not received. ' + reason + ', fields: ')


@pytest.mark.parametrize('content, attributes', [
    ('<msg><emoji cdnurl="PRIVATE" type="2" md5="d41d" len="7" productid="" aeskey="PRIVATE"/></msg>',
     ", Content.cdnurl, Content.type='2', Content.md5='d41d', Content.len='7', Content.productid='', Content.aeskey"),
    ('<msg xmlns:a="http://PRIVATE"><emoji a:key="PRIVATE" md5="d41d"/></msg>', ", Content.key, Content.md5='d41d'"),
    ('<msg><emoji cdnurl="PRIVATE" md5="PRIVATE', ''),
    ('<msg><emoji md5="\ud83d"/></msg>', ''),
])
def test_failed_sticker_is_logged_with_its_ids_but_nothing_private(receive_sticker, caplog, content, attributes):
    efb_msg = receive_sticker(
        content, b'', MsgId='41', NewMsgId=42, FromUserName='PRIVATE', ImgStatus=2, MediaId='', Ticket='PRIVATE',
        AppInfo={'AppID': 'PRIVATE', 'Type': 0}, RecommendInfo={'NickName': 'PRIVATE', 'Sex': 0},
        User={'NickName': 'PRIVATE'}, Type='Sticker', Text=print, FileName='x.gif', ActualUserName='PRIVATE',
        ActualNickName='PRIVATE', IsAt=True)

    assert efb_msg.text == FAILED
    assert caplog.messages[0].split(', fields: ')[1] == (
        "MsgType=47, Content, MsgId='41', NewMsgId=42, FromUserName, ImgStatus=2, Ticket, AppInfo.AppID, "
        "RecommendInfo.NickName" + attributes)


@pytest.mark.parametrize('frames, msg_type', [(1, MsgType.Sticker), (2, MsgType.Animation)])
def test_sticker_with_a_picture_is_sent(receive_sticker, caplog, frames, msg_type):
    first, *rest = [Image.new('L', (8, 8), color) for color in (0, 255)[:frames]]
    gif = io.BytesIO()
    first.save(gif, 'GIF', save_all=True, append_images=rest)

    efb_msg = receive_sticker('<msg/>', gif.getvalue())

    assert (efb_msg.type, efb_msg.text, efb_msg.mime) == (msg_type, '', 'image/gif')
    assert efb_msg.file is not None
    assert not caplog.messages


@pytest.mark.parametrize('stopping', [False, True])
def test_failed_send_runs_once_in_its_own_thread_and_is_logged_unless_stopping(monkeypatch, caplog, stopping):
    bot = Bot.__new__(Bot)
    bot.core = SimpleNamespace(alive=True)
    bot.self = SimpleNamespace(name='me')
    bot.registered = Registered(bot)
    bot.auto_mark_as_read = False
    stop = threading.Event()
    manager = SlaveMessageManager(SimpleNamespace(_=str, bot=bot, flag=Mock(), _stop_polling_event=stop))
    manager.get_chat_and_author = lambda msg: (Mock(), Mock())
    error = ConnectionError('Connection aborted.')
    senders = queue.Queue()

    def send_message(msg):
        senders.put(threading.current_thread())
        if stopping:
            stop.set()
        raise error

    monkeypatch.setattr(coordinator, 'master', object(), raising=False)
    monkeypatch.setattr(coordinator, 'send_message', send_message)

    bot._process_message(SimpleNamespace(
        id='42', type=TEXT, text='hello', is_at=False, raw={}, sender=Mock(), chat=Mock()))
    sender = senders.get(timeout=5)
    assert sender is not threading.current_thread()
    sender.join(10)

    assert senders.empty()
    assert [(r.levelname, r.exc_info[1]) for r in caplog.records] == ([] if stopping else [('ERROR', error)])
