# coding: utf-8

import html
import json
import logging
import re
import tempfile
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Callable, Concatenate, Dict, List, Optional, ParamSpec, Tuple, cast
from xml.etree import ElementTree as ETree
from xml.etree.ElementTree import Element

import magic
from curl_cffi import requests as curl
from PIL import Image
from PIL.GifImagePlugin import GifImageFile

from ehforwarderbot import Message, MsgType, Chat, coordinator
from ehforwarderbot.__main__ import exit_event
from ehforwarderbot.chat import ChatMember, SystemChatMember
from ehforwarderbot.message import LocationAttribute, LinkAttribute, MessageCommands, MessageCommand, \
    Substitutions
from ehforwarderbot.status import MessageRemoval, ChatUpdates
from ehforwarderbot.types import ChatID, MessageID
from . import constants
from . import utils as ews_utils
from .vendor import wxpy
from .vendor.itchat import browser
from .vendor.itchat import config as itchat_config
from .vendor.wxpy.api import consts

if TYPE_CHECKING:
    from . import WeChatChannel

_P = ParamSpec('_P')


class SlaveMessageManager:
    UNSUPPORTED_MSG_PROMPT = (
        'This type of message is not supported on Web WeChat. View it on your phone.',
        'このタイプのメッセージはWeChatではサポートされていません。あなたの電話で見る。',
        '该类型暂不支持，请在手机上查看',
        '該類型暫不支持，請在手機上查看。',
        '暫時不支援該類型，請在手機上查看。',
        'ဤစာအမ်ိဳးအစားသည္ ဝက္ဘ္ WeChat တြင္ မေထာက္ပံ့ပါ။ ၄င္းကို သင့္ဖုန္းတြင္ ၾကည့္ပါ။',
    )
    # WeChat writes the links in the text of an official account's post as HTML, and the post's title is that text.
    HTML_LINK = re.compile(r'<a(\s[^<>]*)>(.*?)</a>', re.DOTALL)
    LINK_ADDRESS = re.compile(r'\s(?:data-miniprogram-applink|href)="((?:https?|#小程序):[^"]*)"')

    def __init__(self, channel: 'WeChatChannel') -> None:
        self.channel: 'WeChatChannel' = channel
        # noinspection PyProtectedMember
        self._ = self.channel._
        self.bot: wxpy.Bot = channel.bot
        self.logger: logging.Logger = logging.getLogger(__name__)
        self.wechat_msg_register()
        self.file_download_mutex_lock = threading.Lock()
        # Message ID: [JSON ID, remaining count]
        self.recall_msg_id_conversion: Dict[str, Tuple[str, int]] = dict()

    def get_chat_and_author(self, msg: wxpy.Message) -> Tuple[Chat, ChatMember]:
        chat = self.channel.chats.wxpy_chat_to_efb_chat(msg.chat)
        author: ChatMember
        if msg.author.user_name == self.bot.self.user_name and chat.self:
            author = chat.self
        else:
            author_id = ChatID(cast(str, msg.author.puid))
            try:
                author = chat.get_member(author_id)
            except KeyError:
                # Enrol the new member to cache on the spot.
                name, alias = self.channel.chats.get_name_alias(msg.author)
                author = chat.add_member(uid=author_id, name=name, alias=alias, vendor_specific={'is_mp': False})
        return chat, author

    class Decorators:
        @classmethod
        def wechat_msg_meta(cls,
                            func: Callable[Concatenate['SlaveMessageManager', wxpy.Message, _P], Optional[Message]]) -> Callable[Concatenate['SlaveMessageManager', wxpy.Message, _P], None]:
            def wrap_func(self: 'SlaveMessageManager', msg: wxpy.Message, *args: _P.args, **kwargs: _P.kwargs) -> None:
                logger = logging.getLogger(__name__)

                # Check if channel is shutting down - drop message early
                if self.channel._stop_polling_event.is_set():
                    logger.debug("[%s] Dropping message as channel is shutting down.", msg.id)
                    return

                logger.debug("[%s] Raw message: %r", msg.id, msg.raw)

                efb_msg: Optional[Message] = func(self, msg, *args, **kwargs)

                if efb_msg is None:
                    return

                # Check again after processing in case shutdown started
                if self.channel._stop_polling_event.is_set():
                    logger.debug("[%s] Dropping message as channel is shutting down.", efb_msg.uid)
                    return

                if getattr(coordinator, 'master', None) is None:
                    logger.debug("[%s] Dropping message as master channel is not ready yet.", efb_msg.uid)
                    return

                efb_msg.deliver_to = coordinator.master

                # Format message IDs as JSON of List[List[str]].
                efb_msg.uid = MessageID(json.dumps(
                    [[str(getattr(msg, "id", constants.INVALID_MESSAGE_ID + str(uuid.uuid4())))]]
                ))

                if not efb_msg.chat or not efb_msg.author:
                    chat, author = self.get_chat_and_author(msg)

                    # Do not override what's defined in the wrapped methods
                    efb_msg.chat = efb_msg.chat or chat
                    efb_msg.author = efb_msg.author or author

                logger.debug("[%s] Chat: %s, Author: %s", efb_msg.uid, efb_msg.chat, efb_msg.author)

                # Check again before sending in case shutdown started
                if self.channel._stop_polling_event.is_set():
                    logger.debug("[%s] Dropping message as channel is shutting down.", efb_msg.uid)
                    return

                try:
                    coordinator.send_message(efb_msg)
                except Exception:
                    if self.channel._stop_polling_event.is_set():
                        logger.debug("[%s] Dropping message due to shutdown during send.", efb_msg.uid)
                        return
                    raise

                if efb_msg.file:
                    efb_msg.file.close()

            return wrap_func

    def wechat_msg_register(self) -> None:
        self.bot.register(except_self=False, msg_types=consts.TEXT)(self.wechat_text_msg)
        self.bot.register(except_self=False, msg_types=consts.SHARING)(self.wechat_sharing_msg)
        self.bot.register(except_self=False, msg_types=consts.PICTURE)(self.wechat_picture_msg)
        self.bot.register(except_self=False, msg_types=consts.STICKER)(self.wechat_sticker_msg)
        self.bot.register(except_self=False, msg_types=consts.ATTACHMENT)(self.wechat_file_msg)
        self.bot.register(except_self=False, msg_types=consts.RECORDING)(self.wechat_voice_msg)
        self.bot.register(except_self=False, msg_types=consts.MAP)(self.wechat_location_msg)
        self.bot.register(except_self=False, msg_types=consts.VIDEO)(self.wechat_video_msg)
        self.bot.register(except_self=False, msg_types=consts.CARD)(self.wechat_card_msg)
        self.bot.register(except_self=False, msg_types=consts.FRIENDS)(self.wechat_friend_msg)
        self.bot.register(except_self=False, msg_types=consts.NOTE)(self.wechat_system_msg)
        self.bot.register(except_self=False, msg_types=consts.UNSUPPORTED)(self.wechat_system_unsupported_msg)

        @self.bot.register(msg_types=consts.SYSTEM)
        def wc_msg_system_log(msg: wxpy.Message) -> None:
            self.logger.debug("WeChat System Message:\n%s", repr(msg))

    @Decorators.wechat_msg_meta
    def wechat_text_msg(self, msg: wxpy.Message) -> Optional[Message]:
        msg_text = cast(str, msg.text)  # a message of this type has one
        if msg.chat.user_name == "newsapp" and msg_text.startswith("<mmreader>"):
            return self.wechat_newsapp_msg(msg)
        if msg_text.startswith("http://weixin.qq.com/cgi-bin/redirectforward?args="):
            return self.wechat_location_msg(msg)
        chat, author = self.get_chat_and_author(msg)
        if self.channel.flag("text_post_processing"):
            text = ews_utils.wechat_string_unescape(msg_text, self.channel.flag("replace_emoticon"))
        else:
            text = msg_text or ""
        efb_msg = Message(
            chat=chat, author=author,
            text=text,
            type=MsgType.Text
        )
        if msg.is_at and chat.self:
            found = False
            for i in re.finditer(r"@([^@\s]*)(?=\u2005|$|\s)", msg_text):
                if i.groups()[0] in (self.bot.self.name, cast(wxpy.Group, msg.chat).self.display_name):
                    found = True
                    efb_msg.substitutions = Substitutions({
                        i.span(): chat.self
                    })
            if not found:
                append = "@" + cast(str, self.bot.self.name)
                efb_msg.substitutions = Substitutions({
                    (len(msg_text) + 1, len(msg_text) + 1 + len(append)): chat.self
                })
                efb_msg.text += " " + append
        return efb_msg

    @Decorators.wechat_msg_meta
    def wechat_system_unsupported_msg(self, msg: wxpy.Message) -> Optional[Message]:
        if msg.raw['MsgType'] in (50, 52, 53):
            text = self._("[Incoming audio/video call, please check your phone.]")
        else:
            return None
        efb_msg = Message(
            text=text,
            type=MsgType.Unsupported,
        )
        return efb_msg

    NEW_CHAT_PATTERNS = {
        "invited you to a group", "グループチャットに参加しました",
        "现在可以开始聊天了。", "Start chatting!", "チャットを始めましょう!",
        "You've joined this group chat.",
        "邀请你加入了群聊", "邀请你和", "invited you and",
        "invited you to a group chat with"
    }
    CHAT_UPDATE_PATTERNS = {
        "修改群名为", "changed the group name to"
    }
    NEW_CHAT_MEMBER_PATTERNS = {
        "グループチャットに招待しました", "to the group chat"
    }
    CHAT_MEMBER_UPDATE_PATTERNS = {
        "グループマネージャーになりました",
    }
    REMOVE_CHAT_MEMBER_PATTERNS = {
        "移出了群聊"
    }
    CHAT_AND_MEMBER_UPDATE_PATTERNS = (
            CHAT_UPDATE_PATTERNS | NEW_CHAT_MEMBER_PATTERNS |
            CHAT_MEMBER_UPDATE_PATTERNS | REMOVE_CHAT_MEMBER_PATTERNS
    )

    @Decorators.wechat_msg_meta
    def wechat_system_msg(self, msg: wxpy.Message) -> Optional[Message]:
        content = msg.raw.get('Content', '')
        if 'weixinhongbao' in content:
            urls = self._extract_hongbao_image_urls(content)
            if urls:
                for url in urls:
                    self.wechat_image_from_url_msg(msg, url)
                return None
        if msg.recalled_message_id:
            recall_id = str(msg.recalled_message_id)
            # check conversion table first
            if recall_id in self.recall_msg_id_conversion:
                # prevent feedback of messages deleted by master channel.
                del self.recall_msg_id_conversion[recall_id]
                return None
                # val = self.recall_msg_id_conversion.pop(recall_id)
                # val[1] -= 1
                # if val[1] > 0:  # not all associated messages are recalled.
                #     return None
                # else:
                #     efb_msg.uid = val[0]
            else:
                # Format message IDs as JSON of List[List[str]].
                chat, author = self.get_chat_and_author(msg)
                efb_msg = Message(
                    chat=chat, author=author,
                    uid=MessageID(json.dumps([[recall_id]]))
                )
            coordinator.send_status(MessageRemoval(source_channel=self.channel,
                                                   destination_channel=coordinator.master,
                                                   message=efb_msg))
            return None
        chat, _ = self.get_chat_and_author(msg)
        try:
            author = chat.get_member(SystemChatMember.SYSTEM_ID)
        except KeyError:
            author = chat.add_system_member()
        msg_text = cast(str, msg.text)  # a message of this type has one
        if any(i in msg_text for i in self.NEW_CHAT_PATTERNS):
            coordinator.send_status(ChatUpdates(
                channel=self.channel,
                new_chats=(chat.uid,)
            ))
        elif any(i in msg_text for i in self.CHAT_AND_MEMBER_UPDATE_PATTERNS):
            # TODO: detect actual member changes from message text
            coordinator.send_status(ChatUpdates(
                channel=self.channel,
                modified_chats=(chat.uid,)
            ))
        return Message(
            text=msg_text,
            type=MsgType.Text,
            chat=chat,
            author=author,
        )

    @Decorators.wechat_msg_meta
    def wechat_location_msg(self, msg: wxpy.Message) -> Message:
        efb_msg = Message()
        efb_msg.text = cast(str, msg.text).split('\n')[0][:-1]
        location = cast(Dict[str, Any], msg.location)
        efb_msg.attributes = LocationAttribute(latitude=float(location['x']),
                                               longitude=float(location['y']))
        efb_msg.type = MsgType.Location
        return efb_msg

    def wechat_sharing_msg(self, msg: wxpy.Message) -> None:
        # This method is not wrapped by wechat_msg_meta decorator, thus no need to return Message object.
        self.logger.debug("[%s] Raw message: %s", msg.id, msg.raw)
        links = msg.articles
        if links is None:
            # If unsupported
            if msg.raw.get('Content', '') in self.UNSUPPORTED_MSG_PROMPT:
                return self.wechat_unsupported_msg(msg)
            else:
                try:
                    xml = ETree.fromstring(cast(str, msg.raw.get('Content')))
                    appmsg_type = self.get_node_text(xml, './appmsg/type', "")
                    source = self.get_node_text(xml, './appinfo/appname', "")
                    if appmsg_type == '2':  # Image
                        return self.wechat_shared_image_msg(msg, source)
                    elif appmsg_type in ('3', '4', '5'):
                        title = self.get_node_text(xml, './appmsg/title', "")
                        des = self.get_node_text(xml, './appmsg/des', "")
                        url = self.get_node_text(xml, './appmsg/url', "")
                        return self.wechat_shared_link_msg(msg, source, title, des, url)
                    elif appmsg_type == '40' and self.get_node_text(xml, './appmsg/realinnertype', '') == '19':
                        title = self.get_node_text(xml, './appmsg/title', "")
                        des = self.get_node_text(xml, './appmsg/des', "")
                        notice = self._("[Chat record preview. Open WeChat to view the full record.]")
                        msg.raw['Text'] = '\n\n'.join(part for part in (title, des, notice) if part)
                        return self.wechat_text_msg(msg)
                    elif appmsg_type == '6':  # File
                        title = self.get_node_text(xml, './appmsg/title', "")
                        return self.wechat_shared_file_msg(msg, source, title)
                    elif appmsg_type == '51':  # WeChat Channels
                        return self.wechat_channels_msg(msg)
                    elif appmsg_type in ('33', '36'):  # Mini programs (wxapp)
                        title = self.get_node_text(xml, './appmsg/sourcedisplayname', "") or \
                                self.get_node_text(xml, './appmsg/appinfo/appname', "") or \
                                self.get_node_text(xml, './appmsg/title', "")
                        des = self.get_node_text(xml, './appmsg/title', "")
                        url = self.get_node_text(xml, './appmsg/url', "")
                        return self.wechat_shared_link_msg(msg, source, title, des, url)
                    elif appmsg_type == '1':  # Strange “app message” that looks like a text link
                        msg.raw['Text'] = self.get_node_text(xml, './appmsg/title', "")
                        return self.wechat_text_msg(msg)
                    else:
                        # Unidentified message type
                        self.logger.error("[%s] Identified unsupported sharing message type. Raw message: %s",
                                          msg.id, msg.raw)
                        raise KeyError()
                except (TypeError, KeyError, ValueError, ETree.ParseError):
                    return self.wechat_unsupported_msg(msg)
        if self.channel.flag("first_link_only"):
            links = links[:1]

        for i in links:
            self.wechat_raw_link_msg(msg, cast(str, i.title), i.summary, i.cover, i.url)

    @Decorators.wechat_msg_meta
    def wechat_channels_msg(self, msg: wxpy.Message) -> Optional[Message]:
        xml = ETree.fromstring(cast(str, msg.raw.get('Content')))
        title = self.get_node_text(xml, './appmsg/finderFeed/nickname', "")
        description = self.get_node_text(xml, './appmsg/finderFeed/desc', "")
        image = self.get_node_text(xml, './appmsg/finderFeed/mediaList/media/thumbUrl', "")
        url = self.get_node_text(xml, './appmsg/finderFeed/mediaList/media/url', "")
        source = self._("WeChat Channels")
        return self.wechat_raw_link_msg(msg, title, description, image, url=url, suffix=self._("Via {source}").format(source=source))

    @Decorators.wechat_msg_meta
    def wechat_unsupported_msg(self, msg: wxpy.Message) -> Message:
        efb_msg = Message()
        efb_msg.type = MsgType.Unsupported
        efb_msg.text += self._("[Unsupported message, please check your phone.]")
        return efb_msg

    @Decorators.wechat_msg_meta
    def wechat_shared_image_msg(self, msg: wxpy.Message, source: str, text: str = "", mode: str = "image") -> Message:
        efb_msg = Message()
        efb_msg.type = MsgType.Image
        efb_msg.text = self._("Via {source}").format(source=source)
        if text:
            efb_msg.text = "%s\n%s" % (text, efb_msg.text)
        try:
            efb_msg.path, efb_msg.mime, efb_msg.file = self.save_file(msg, app_message=mode)
        except EOFError:
            efb_msg.text += "\n" + self._("[Failed to download the picture, please check your phone.]")
            efb_msg.type = MsgType.Unsupported
        return efb_msg

    @Decorators.wechat_msg_meta
    def wechat_shared_link_msg(self, msg: wxpy.Message, source: str, title: str, des: str,
                               url: str) -> Optional[Message]:
        share_mode = self.channel.flag('app_shared_link_mode')
        xml = ETree.fromstring(cast(str, msg.raw.get('Content')))
        thumb_url = self.get_node_text(xml, ".//thumburl", "")
        via = self._("Via {source}").format(source=source) if source else ""
        if thumb_url:
            return self.wechat_raw_link_msg(msg, title, des, thumb_url, url)
        if share_mode == "image":
            # Share as image
            text = f"{title}\n{des}\n{url}"
            return self.wechat_shared_image_msg(msg, source, text=text, mode="thumbnail")
        else:
            if share_mode != "ignore":
                self.logger.error('Not identified value for flag "app_shared_link_mode". Defaulted to ignore.')
            return self.wechat_raw_link_msg(msg, title, des, None, url, suffix=via)

    def without_link_tags(self, text: str) -> Tuple[str, List[str]]:
        """The text with each HTML link cut to its label, and "label: address" for each link that has an address."""
        links: List[str] = []

        def label(link: re.Match[str]) -> str:
            address = self.LINK_ADDRESS.search(link[1])
            if address:
                links.append(f"{link[2]}: {html.unescape(address[1])}")
            return link[2]

        return self.HTML_LINK.sub(label, text), links

    @Decorators.wechat_msg_meta
    def wechat_raw_link_msg(self, msg: wxpy.Message, title: str, description: Optional[str], image: Optional[str],
                            url: Optional[str], suffix: str = "") -> Message:

        # A title is shown as one link, so the addresses inside it are listed below it.
        title, links = self.without_link_tags(title or "")  # None for an empty <title/>
        if links:
            description = "\n".join([description, *links] if description else links)
        if url:
            efb_msg = Message(
                type=MsgType.Link,
                text=suffix,
                attributes=LinkAttribute(
                    title=title,
                    description=description,
                    image=image,
                    url=url
                )
            )
        else:
            efb_msg = Message(
                type=MsgType.Text,
                text=f"{title}\n{description}",
            )
            if suffix:
                efb_msg.text += f"\n{suffix}"
            if image:
                efb_msg.text += f"\n\n{image}"
        return efb_msg

    def wechat_newsapp_msg(self, msg: wxpy.Message) -> Optional[Message]:
        xml = ETree.fromstring(cast(str, msg.raw.get('Content')))
        news = xml.findall('.//category/item')
        e_msg = None
        if news:
            e_msg = self.wechat_raw_link_msg(msg,
                                             self.get_node_text(news[0], 'title', ""),
                                             self.get_node_text(news[0], 'digest', ""),
                                             self.get_node_text(news[0], 'cover', ""),
                                             self.get_node_text(news[0], 'shorturl', ""))
            for i in news[1:]:
                self.wechat_raw_link_msg(msg,
                                         self.get_node_text(i, 'title', ""),
                                         self.get_node_text(i, 'digest', ""),
                                         self.get_node_text(i, 'cover', ""),
                                         self.get_node_text(i, 'shorturl', ""))
        return e_msg

    @Decorators.wechat_msg_meta
    def wechat_picture_msg(self, msg: wxpy.Message) -> Message:
        efb_msg = Message(type=MsgType.Image)
        try:
            if msg.raw['MsgType'] == 47 and not msg.raw['Content']:
                raise EOFError
            if msg.file_size == 0:
                raise EOFError
            efb_msg.path, efb_msg.mime, efb_msg.file = self.save_file(msg)
            efb_msg.filename = msg.file_name
            # ^ Also throws EOFError
            efb_msg.text = ""
        except EOFError:
            efb_msg.text += self._("[Failed to download the picture, please check your phone.]")
            efb_msg.type = MsgType.Unsupported

        return efb_msg

    # Fields itchat adds to a message or overwrites, so they do not tell what WeChat sent.
    ITCHAT_FIELDS = ('User', 'Type', 'Text', 'FileName', 'ActualUserName', 'ActualNickName', 'IsAt')
    # Ids and flags of a sticker. Only these are logged with their values, as others can be private.
    STICKER_IDS = ('MsgId', 'NewMsgId', 'MsgType', 'AppMsgType', 'HasProductId', 'MediaId', 'ImgStatus',
                   'Content.md5', 'Content.productid', 'Content.type', 'Content.len')

    def describe_sticker(self, raw: Dict[str, Any]) -> str:
        """Names of the fields WeChat filled in and of the sticker's XML attributes, with the values of STICKER_IDS."""
        fields: Dict[str, object] = {}
        for name, value in raw.items():
            if name in self.ITCHAT_FIELDS:
                continue
            if isinstance(value, dict):
                fields.update({f'{name}.{key}': nested for key, nested in value.items() if nested})
            elif value:
                fields[name] = value
        try:
            for sticker in ETree.fromstring(raw['Content']).iter('emoji'):
                # A namespace is part of the name, as "{address}name", and the address can be private.
                fields.update({'Content.' + name.split('}')[-1]: value for name, value in sticker.items()})
        except (ETree.ParseError, ValueError):
            pass  # Empty or broken: the sticker is still reported, without its attributes.
        return ', '.join(f'{name}={value!r}' if name in self.STICKER_IDS else name for name, value in fields.items())

    @Decorators.wechat_msg_meta
    def wechat_sticker_msg(self, msg: wxpy.Message) -> Message:
        efb_msg = Message(type=MsgType.Sticker)
        answer = "not requested"
        try:
            if msg.raw['MsgType'] == 47 and not msg.raw['Content']:
                raise EOFError
            if msg.file_size == 0:
                raise EOFError
            answer = "0 bytes"
            path, mime, file = self.download_file(msg)
            # ^ Also throws EOFError
            if not mime.startswith('image/'):
                answer = f"{path.stat().st_size} bytes, {mime}"
                file.close()
                raise EOFError
            if 'gif' in mime and cast(GifImageFile, Image.open(path)).is_animated:
                efb_msg.type = MsgType.Animation
            efb_msg.path, efb_msg.mime, efb_msg.file = path, mime, file
            efb_msg.filename = msg.file_name
            efb_msg.text = ""
        except Exception as e:
            if not isinstance(e, EOFError):
                # Only the kind of error: its text can hold the address, and with it the session key.
                answer = type(e).__name__
            from_shop = msg.raw.get('HasProductId')
            self.logger.error("[%s] Sticker not received. HasProductId: %s, length of Content: %d, answer: %s, "
                              "fields: %s", msg.id, from_shop, len(msg.raw['Content']), answer,
                              self.describe_sticker(msg.raw))
            if from_shop:
                efb_msg.text += self._("[WeChat does not pass stickers from its sticker shop to web logins, "
                                       "please check your phone.]")
            else:
                efb_msg.text += self._("[Failed to download the sticker, please check your phone.]")
            efb_msg.type = MsgType.Unsupported

        return efb_msg

    @Decorators.wechat_msg_meta
    def wechat_file_msg(self, msg: wxpy.Message) -> Message:
        efb_msg = Message(type=MsgType.File)
        try:
            file_name = msg.file_name
            efb_msg.text = file_name or ""
            app_name = msg.app_name
            if app_name:
                efb_msg.text = self._("{file_name} sent via {app_name}").format(file_name=file_name, app_name=app_name)
            efb_msg.filename = file_name or ""
            efb_msg.path, efb_msg.mime, efb_msg.file = self.save_file(msg)
        except EOFError:
            efb_msg.type = MsgType.Text
            efb_msg.text += self._("[Failed to download the file, please check your phone.]")
        return efb_msg

    @Decorators.wechat_msg_meta
    def wechat_shared_file_msg(self, msg: wxpy.Message, source: str, title: str) -> Message:
        efb_msg = Message(type=MsgType.File)
        try:
            efb_msg.text = title or ""
            if source:
                efb_msg.text = self._("{file_name} sent via {app_name}").format(file_name=title, app_name=source)
            efb_msg.filename = title or ""
            efb_msg.path, efb_msg.mime, efb_msg.file = self.save_file(msg, app_message="file")
        except (EOFError, ValueError):
            efb_msg.type = MsgType.Text
            efb_msg.text += self._("[Failed to download the file, please check your phone.]")
        return efb_msg

    @Decorators.wechat_msg_meta
    def wechat_voice_msg(self, msg: wxpy.Message) -> Message:
        efb_msg = Message(type=MsgType.Voice)
        try:
            efb_msg.path, efb_msg.mime, efb_msg.file = self.save_file(msg)
            efb_msg.text = ""
        except EOFError:
            efb_msg.type = MsgType.Text
            efb_msg.text += self._("[Failed to download the voice message, please check your phone.]")
        return efb_msg

    @Decorators.wechat_msg_meta
    def wechat_video_msg(self, msg: wxpy.Message) -> Message:
        efb_msg = Message(type=MsgType.Video)
        try:
            if msg.file_size == 0:
                raise EOFError
            efb_msg.path, efb_msg.mime, efb_msg.file = self.save_file(msg)
            efb_msg.filename = msg.file_name
            efb_msg.text = ""
        except EOFError:
            efb_msg.type = MsgType.Text
            efb_msg.text += self._("[Failed to download the video message, please check your phone.]")
        return efb_msg

    def generate_card_info(self, msg: wxpy.Message) -> str:
        card = cast(wxpy.User, msg.card)
        gender = {1: self._("M"), 2: self._("F")}.get(cast(int, card.sex), card.sex)
        txt = (self._("Card: {user.nick_name}\n"
                      "From: {user.province}, {user.city}\n"
                      "Bio: {user.signature}\n"
                      "Gender: {gender}"))
        txt = txt.format(user=card, gender=gender)
        return txt

    @Decorators.wechat_msg_meta
    def wechat_card_msg(self, msg: wxpy.Message) -> Message:
        # TRANSLATORS: Gender of contact
        txt = self.generate_card_info(msg)
        return Message(
            text=txt,
            type=MsgType.Text,
            commands=MessageCommands([
                MessageCommand(
                    name=self._("Send friend request"),
                    callable_name="add_friend",
                    kwargs={"username": cast(wxpy.User, msg.card).user_name}
                )
            ])
        )

    @Decorators.wechat_msg_meta
    def wechat_friend_msg(self, msg: wxpy.Message) -> Message:
        # TRANSLATORS: Gender of contact
        txt = self.generate_card_info(msg)
        return Message(
            text=txt,
            type=MsgType.Text,
            commands=MessageCommands([
                MessageCommand(
                    name=self._("Accept friend request"),
                    callable_name="accept_friend",
                    kwargs={"username": cast(wxpy.User, msg.card).user_name}
                )
            ])
        )

    @staticmethod
    def _extract_hongbao_image_urls(content: str) -> List[str]:
        """Extract image URLs from hongbao message content via showsourcemac field."""
        import base64
        content_unescaped = html.unescape(content)
        mac_match = re.search(r'showsourcemac=([A-Za-z0-9+/=]+)', content_unescaped)
        if not mac_match:
            return []
        try:
            mac_data = base64.b64decode(mac_match.group(1) + '==')
        except Exception:
            return []
        urls = re.findall(rb'https://[^\x00-\x1f\x80-\xff\s"\'<>]+', mac_data)
        return [u.decode('utf-8', errors='replace') for u in urls]

    @Decorators.wechat_msg_meta
    def wechat_image_from_url_msg(self, msg: wxpy.Message, url: str = "") -> Optional[Message]:
        """Download an image from an external URL and return as an Image message."""
        try:
            # Not through the login's session: its restored cookies would go to any server.
            response = curl.get(url, impersonate=browser.PROFILE, headers={'Accept-Language': browser.LANGUAGE},
                                timeout=30)
            response.raise_for_status()
            file = cast(BinaryIO, tempfile.NamedTemporaryFile())
            file.write(response.content)
            if file.seek(0, 2) <= 0:
                raise EOFError('Downloaded file is empty')
            file.seek(0)
            mime = magic.from_file(file.name, mime=True)
            if isinstance(mime, bytes):
                mime = mime.decode()
            return Message(
                type=MsgType.Image,
                text="",
                path=Path(file.name),
                mime=mime,
                file=file,
            )
        except Exception as e:
            self.logger.error("Failed to download hongbao image from %s: %s", url, e)
            return Message(
                type=MsgType.Unsupported,
                text=self._("[Hongbao image, please check your phone.]"),
            )

    def save_file(self, msg: wxpy.Message, app_message: Optional[str] = None) -> Tuple[Path, str, BinaryIO]:
        """
        ``download_file`` for messages that are sent with a text if the file cannot be downloaded: any failure
        is raised as an EOFError. During a stop of EFB the error is raised as it is, so that nothing is sent.
        """
        try:
            return self.download_file(msg, app_message)
        except Exception as e:
            if isinstance(e, EOFError) or exit_event.is_set():
                raise
            # Only the kind of error: its text can hold the address, and with it the session key.
            self.logger.error("[%s] File not received: %s", msg.id, type(e).__name__)
            raise EOFError('File cannot be downloaded') from e

    def download_file(self, msg: wxpy.Message, app_message: Optional[str] = None) -> Tuple[Path, str, BinaryIO]:
        """
        Args:
            msg: the WXPY message object
            app_message:
                Default: None
                * "image": Download from message as image
                * "thumbnail": Download from message as thumbnail
        Returns:
            File path, MIME, File
        """
        file = cast(BinaryIO, tempfile.NamedTemporaryFile())
        try:
            if msg.type in [consts.ATTACHMENT, consts.VIDEO]:
                with self.file_download_mutex_lock:
                    msg.get_file(file.name)
            else:
                msg.get_file(file.name)
        except ValueError as e:
            # Non-standard file message
            if app_message in ('image', 'thumbnail'):
                url = '%s/webwxgetmsgimg' % msg.bot.core.loginInfo['url']
                params = {
                    'msgid': msg.id,
                    'skey': msg.bot.core.loginInfo['skey']
                }
                headers = {'User-Agent': self.bot.user_agent}
                if app_message == 'thumbnail':
                    params['type'] = 'slave'
                r = msg.bot.core.s.get(url, params=params, stream=True, headers=headers,
                                       timeout=itchat_config.TIMEOUT)
                for block in r.iter_content(1024):
                    file.write(block)
            elif app_message == 'file':
                cookies_list = {name: data for name, data in self.bot.core.s.cookies.items()}
                url = msg.bot.core.loginInfo['fileUrl'] + '/webwxgetmedia'
                params = {
                    'sender': msg.raw['FromUserName'],
                    'mediaid': msg.media_id,
                    'filename': msg.file_name,
                    'fromuser': msg.bot.core.loginInfo['wxuin'],
                    'pass_ticket': 'undefined',
                    'webwx_data_ticket': cookies_list['webwx_data_ticket'],
                }
                headers = {'User-Agent': self.bot.user_agent}
                r = msg.bot.core.s.get(url, params=params, stream=True, headers=headers,
                                       timeout=itchat_config.TIMEOUT)
                for block in r.iter_content(1024):
                    file.write(block)
            else:
                raise e
        if file.seek(0, 2) <= 0:
            raise EOFError('File downloaded is Empty')
        else:
            self.logger.debug("[%s] File size: %s", msg.id, file.seek(0, 2))
        file.seek(0)
        mime = magic.from_file(file.name, mime=True)
        if isinstance(mime, bytes):
            mime = mime.decode()
        self.logger.debug("[%s] File downloaded: %s (%s)", msg.id, file.name, mime)
        return Path(file.name), mime, file

    @staticmethod
    def get_node_text(root: Element, path: str, fallback: str) -> str:
        node = root.find(path)
        return getattr(node, 'text', fallback) or fallback
