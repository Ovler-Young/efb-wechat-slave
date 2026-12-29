# coding: utf-8
from __future__ import annotations

import inspect
import logging
import random
import re
import threading
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from functools import wraps
from types import FrameType
from typing import TYPE_CHECKING, Any, ParamSpec, Protocol, TypeVar, Union, cast, overload

import requests

from ..exceptions import ResponseError

if TYPE_CHECKING:
    from ..api.bot import Bot
    from ..api.chats import Chat, Chats, Group, Groups
    from ..api.messages import Message, SentMessage

_C = TypeVar('_C', bound='Chat')
_P = ParamSpec('_P')
_R = TypeVar('_R')
_T = TypeVar('_T')
# Anything that names a user: the UserName, a chat object, or the raw data with a UserName.
UserLike = Union[str, 'Chat', dict[str, Any]]


class _ToChats(Protocol[_C]):
    """A decorator that turns the raw data a function returns into chats."""

    @overload
    def __call__(self, func: Callable[_P, list[Any]], /) -> Callable[_P, Chats[_C]]: ...

    @overload
    def __call__(self, func: Callable[_P, object], /) -> Callable[_P, _C | Chats[_C]]: ...


def decode_text_from_webwx(text: str) -> str:
    """
    解码从 Web 微信获得到的中文乱码

    :param text: 从 Web 微信获得到的中文乱码
    """
    if isinstance(text, str):
        with suppress(UnicodeDecodeError):
            text = text.encode('raw_unicode_escape').decode()
    return text


def check_response_body(response_body: Any) -> None:
    """
    检查 response body: err_code 不为 0 时抛出 :class:`ResponseError` 异常

    :param response_body: response body
    """

    try:
        base_response = response_body['BaseResponse']
        err_code = base_response['Ret']
        err_msg = base_response['ErrMsg']
    except (KeyError, TypeError):
        pass
    else:
        if err_code != 0:
            if int(err_code) > 0:
                err_msg = decode_text_from_webwx(err_msg)
            raise ResponseError(err_code=err_code, err_msg=err_msg)


@overload
def handle_response(to_class: None = None) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]: ...


@overload
def handle_response(to_class: type[Group]) -> Callable[[Callable[_P, object]], Callable[_P, Groups]]: ...


@overload
def handle_response(to_class: type[_C]) -> _ToChats[_C]: ...


def handle_response(to_class: type[Chat] | None = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """
    装饰器：检查从 itchat 返回的字典对象，并将其转化为指定类的实例
    若返回值不为0，会抛出 ResponseError 异常

    :param to_class: 需转化成的类，若为None则不转换
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(func)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            ret = func(*args, **kwargs)

            if ret is None:
                return

            smart_map(check_response_body, ret)

            if to_class:
                if args:
                    self = args[0]
                else:
                    self = cast(FrameType, cast(FrameType, inspect.currentframe()).f_back).f_locals.get('self')

                from ..api.bot import Bot
                if isinstance(self, Bot):
                    bot = weakref.proxy(self)
                else:
                    bot = getattr(self, 'bot', None)
                    if not bot:
                        raise ValueError('bot not found:m\nmethod: {}\nself: {}\nbot: {}'.format(
                            func, self, bot
                        ))

                ret = smart_map(to_class, ret, bot)

                if isinstance(ret, list):
                    from ..api.chats import Group
                    if to_class == Group:
                        from ..api.chats import Groups
                        ret = Groups(ret)
                    else:
                        from ..api.chats import Chats
                        ret = Chats(ret, bot)

            return ret

        return wrapped

    return decorator


@overload
def ensure_list(x: None, except_false: bool = True) -> None: ...


@overload
def ensure_list(x: _T | Sequence[_T], except_false: bool = True) -> Sequence[_T]: ...


def ensure_list(x: Any, except_false: bool = True) -> Any:
    """
    若传入的对象不为列表，则转化为列表

    :param x: 输入对象
    :param except_false: None, False 等例外，会直接返回原值
    :return: 列表，或 None, False 等
    :rtype: list
    """

    if isinstance(x, (list, tuple)) or (not x and except_false):
        return x
    return [x]


def prepare_keywords(keywords: str | Iterable[str] | None) -> Iterable[str]:
    """
    准备关键词
    """

    if not keywords:
        keywords = ''
    if isinstance(keywords, str):
        # noinspection PyTypeChecker
        keywords = re.split(r'\s+', keywords)
    return map(lambda x: x.lower(), keywords)


def match_attributes(obj: Chat, **attributes: object) -> bool:
    """
    判断对象是否匹配输入的属性条件

    :param obj: 对象
    :param attributes: 属性键值对
    :return: 若匹配则为 True，否则为 False
    """

    has_raw = hasattr(obj, 'raw')

    for attr, value in attributes.items():
        if (getattr(obj, attr, None) or (obj.raw.get(attr) if has_raw else None)) != value:
            return False
    return True


def match_name(chat: Chat, keywords: str | Iterable[str] | None) -> bool:
    """
    判断一个 Chat 对象的名称是否包含了所有的关键词 (不区分大小写)

    :param chat: Chat 对象
    :param keywords: 关键词，可以是空白分割的 str，或是多个精准关键词组成的 list
    :return: 若包含了所有的关键词则为 True，否则为 False
    """
    keywords = prepare_keywords(keywords)

    for kw in keywords:
        for attr in 'remark_name', 'display_name', 'nick_name', 'wxid':
            if kw in '{0}'.format(getattr(chat, attr, '')).lower():
                break
        else:
            return False
    return True


@overload
def smart_map(func: Callable[..., _R], i: list[Any] | tuple[Any, ...] | set[Any], *args: Any,
              **kwargs: Any) -> list[_R]: ...


@overload
def smart_map(func: Callable[..., _R], i: object, *args: Any, **kwargs: Any) -> _R | list[_R]: ...


def smart_map(func: Callable[..., _R], i: Any, *args: Any, **kwargs: Any) -> _R | list[_R]:
    """
    将单个对象或列表中的每个项传入给定的函数，并返回单个结果或列表结果，类似于 map 函数

    :param func: 传入到的函数
    :param i: 列表或单个对象
    :param args: func 函数所需的 args
    :param kwargs: func 函数所需的 kwargs
    :return: 若传入的为列表，则以列表返回每个结果，反之为单个结果
    """
    if isinstance(i, (list, tuple, set)):
        return list(map(lambda x: func(x, *args, **kwargs), i))
    else:
        return func(i, *args, **kwargs)


@overload
def wrap_user_name(user_or_users: UserLike) -> dict[str, Any]: ...


@overload
def wrap_user_name(user_or_users: Sequence[UserLike]) -> list[dict[str, Any]]: ...


def wrap_user_name(user_or_users: UserLike | Sequence[UserLike]) -> dict[str, Any] | list[dict[str, Any]]:
    """
    确保将用户转化为带有 UserName 键的用户字典

    :param user_or_users: 单个用户，或列表形式的多个用户
    :return: 单个用户字典，或列表形式的多个用户字典
    """

    from ..api.chats import Chat

    def wrap_one(x: UserLike) -> dict[str, Any]:
        if isinstance(x, dict):
            return x
        elif isinstance(x, Chat):
            return x.raw
        elif isinstance(x, str):
            return {'UserName': x}
        else:
            raise TypeError('Unsupported type: {}'.format(type(x)))

    return smart_map(wrap_one, user_or_users)


@overload
def get_user_name(user_or_users: UserLike) -> str: ...


@overload
def get_user_name(user_or_users: Sequence[UserLike]) -> list[str]: ...


def get_user_name(user_or_users: UserLike | Sequence[UserLike]) -> str | list[str]:
    """
    确保将用户转化为 user_name 字串

    :param user_or_users: 单个用户，或列表形式的多个用户
    :return: 返回单个 user_name 字串，或列表形式的多个 user_name 字串
    """

    from ..api.chats import Chat

    def get_one(x: UserLike) -> str:
        if isinstance(x, Chat):
            return x.user_name
        elif isinstance(x, dict):
            return x['UserName']
        elif isinstance(x, str):
            return x
        else:
            raise TypeError('Unsupported type: {}'.format(type(x)))

    return smart_map(get_one, user_or_users)


def get_receiver(receiver: Chat | Bot | str | bool | None = None) -> Chat:
    """
    获得作为接收者的聊天对象

    :param receiver:
        * 当为 `None`, `True` 或字符串时，将以该值作为 `cache_path` 参数启动一个新的机器人，并返回该机器人的"文件传输助手"
        * 当为 :class:`机器人 <Bot>` 时，将返回该机器人的"文件传输助手"
        * 当为 :class:`聊天对象 <Chat>` 时，将返回该聊天对象
    :return: 作为接收者的聊天对象
    :rtype: :class:`wxpy.Chat`
    """

    from ..api.chats import Chat
    from ..api.bot import Bot

    if isinstance(receiver, Chat):
        return receiver
    elif isinstance(receiver, Bot):
        return receiver.file_helper
    elif receiver in (None, True) or isinstance(receiver, str):
        return Bot(cache_path=receiver).file_helper
    else:
        raise TypeError('expected Chat, Bot, str, True or None')


def enhance_webwx_request(bot: Bot, sync_check_timeout: tuple[float, float] = (10, 30),
                          webwx_sync_timeout: tuple[float, float] = (10, 20)) -> None:
    """
    针对 Web 微信增强机器人的网络请求

    :param bot: 需优化的机器人实例
    :param sync_check_timeout: 请求 "synccheck" 时的超时秒数
    :param webwx_sync_timeout: 请求 "webwxsync" 时的超时秒数
    """

    login_info = bot.core.loginInfo
    session = bot.core.s

    # get: 用于检查是否有新消息
    sync_check_url = '{}/synccheck'.format(login_info.get('syncUrl', login_info['url']))

    # post: 用于获取消息和更新联系人
    webwx_sync_url = '{li[url]}/webwxsync?sid={li[wxsid]}&skey={li[skey]}' \
                     '&pass_ticket={li[pass_ticket]}'.format(li=login_info)

    # noinspection PyProtectedMember
    def customized_request(method: str, url: str, **kwargs: Any) -> requests.Response:
        """
        根据 请求方法 和 url 灵活调整各种参数
        """

        if method.upper() == 'GET':
            if url == sync_check_url:
                # 设置一个超时，避免无尽等待而停止发送心跳，导致出现 1101 错误
                kwargs['timeout'] = sync_check_timeout

                # deviceid 应每次都变化，否则会导致该连接断开不及时，接收消息变慢
                kwargs['params']['deviceid'] = 'e{}'.format(str(random.random())[2:17])

                bot._sync_check_iterations += 1
                kwargs['params']['_'] = bot._sync_check_iterations

        elif method.upper() == 'POST':
            if url == webwx_sync_url:
                # 同上方设置超时
                kwargs['timeout'] = webwx_sync_timeout

        return requests.Session.request(session, method, url, **kwargs)

    # pyrefly: ignore[method-assign, bad-assignment]  # requests calls it with method and url, and names for the rest
    session.request = customized_request


def repr_message(msg: Message | SentMessage) -> str:
    """
    用于 Message 和 SentMessage 对象的 __repr__ 和 __unicode__
    """

    from ..api.chats import Group

    text = (msg.text or '').replace('\n', ' ↩ ')
    text += ' ' if text else ''

    if msg.sender == msg.bot.self:
        ret = '↪ {msg.receiver.name}'
    elif isinstance(msg.chat, Group) and msg.member != msg.receiver:
        ret = '{msg.sender.name} › {msg.member.name}'
    else:
        ret = '{msg.sender.name}'

    ret += ' : {text}({msg.type})'

    return ret.format(msg=msg, text=text)


def get_text_without_at_bot(msg: Message) -> str:
    """
    获得 Message 对象中的消息内容，并清理 @ 机器人的部分

    :param msg: Message 对象
    :return: 清理 @ 机器人部分后的文本内容
    :rtype: str
    """

    from ..api.chats import Group

    text = cast(str, msg.text)

    if isinstance(msg.chat, Group):
        name = cast(str, msg.chat.self.name)
        text = re.sub(r'\s*@' + re.escape(name) + r'\u2005?\s*', '', text)

    return text


def start_new_thread(target: Callable[..., object], args: Iterable[Any] = (), kwargs: Mapping[str, Any] | None = None,
                     daemon: bool = True, use_caller_name: bool = False) -> threading.Thread:
    """
    启动一个新的进程，需要时自动为进程命名，并返回这个线程

    :param target: 调用目标
    :param args: 调用位置参数
    :param kwargs: 调用命名参数
    :param daemon: 作为守护进程
    :param use_caller_name: 为 True 则以调用者为名称，否则以目标为名称

    :return: 新的进程
    :rtype: threading.Thread
    """

    if use_caller_name:
        # 使用调用者的名称
        name = inspect.stack()[1][3]
    else:
        name = target.__name__

    logging.getLogger(
        # 使用外层的 logger
        cast(FrameType, cast(FrameType, inspect.currentframe()).f_back).f_globals.get('__name__')
    ).debug('new thread: {}'.format(name))
    _thread = threading.Thread(
        target=target, args=args, kwargs=kwargs,
        name=name, daemon=daemon
    )
    _thread.start()

    return _thread
