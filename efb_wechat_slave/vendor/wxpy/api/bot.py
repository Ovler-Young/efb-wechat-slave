# coding: utf-8
from __future__ import annotations

import functools
import logging
import os.path
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import suppress
from pprint import pformat
from threading import Thread
from typing import TYPE_CHECKING, Any, TypeVar, cast

import queue

from ... import itchat

from ..api.chats import Chat, Chats, Friend, Group, MP, User
from ..api.consts import SYSTEM
from ..api.messages import Message, MessageConfig, Registered
from ..utils import PuidMap
from ..utils import enhance_webwx_request, ensure_list, get_user_name, handle_response, \
    start_new_thread, wrap_user_name

if TYPE_CHECKING:
    from ...itchat.core import Callback, QrCallback, Rooms
    from ...itchat.returnvalues import ReturnValue
    from ...itchat.storage.templates import ContactList, MassivePlatform, User as ItchatUser
    from ..api.messages.message_config import ChatFilter
    from ..utils.misc import UserLike

_F = TypeVar('_F', bound=Callable[..., object])

logger = logging.getLogger(__name__)
itchat.set_logging(showOnCmd=False, loggingLevel=logging.NOTSET)


class Bot(object):
    """
    机器人对象，用于登陆和操作微信账号，涵盖大部分 Web 微信的功能::

        from .. import *
        bot = Bot()

        # 机器人账号自身
        myself = bot.self

        # 向文件传输助手发送消息
        bot.file_helper.send('Hello from ..!')


    """

    def __init__(self, cache_path: str | bool | None = None, console_qr: bool | int = False, qr_path: str | None = None,
                 qr_callback: QrCallback | None = None, login_callback: Callback | None = None,
                 logout_callback: Callback | None = None, start_immediately: bool = True) -> None:
        """
        :param cache_path:
            * 设置当前会话的缓存路径，并开启缓存功能；为 `None` (默认) 则不开启缓存功能。
            * 开启缓存后可在短时间内避免重复扫码，缓存失效时会重新要求登陆。
            * 设为 `True` 时，使用默认的缓存路径 'wxpy.pkl'。
        :param console_qr:
            * 在终端中显示登陆二维码，需要安装 pillow 模块 (`pip3 install pillow`)。
            * 可为整数(int)，表示二维码单元格的宽度，通常为 2 (当被设为 `True` 时，也将在内部当作 2)。
            * 也可为负数，表示以反色显示二维码，适用于浅底深字的命令行界面。
            * 例如: 在大部分 Linux 系统中可设为 `True` 或 2，而在 macOS Terminal 的默认白底配色中，应设为 -2。
        :param qr_path: 保存二维码的路径
        :param qr_callback: 获得二维码后的回调，可以用来定义二维码的处理方式，接收参数: uuid, status, qrcode
        :param login_callback: 登陆成功后的回调，若不指定，将进行清屏操作，并删除二维码文件
        :param logout_callback: 登出时的回调
        :param start_immediately: Start the bot immediately.
        """

        self.core = itchat.Core()
        self.user_agent = self.core.user_agent

        if cache_path is True:
            cache_path = 'wxpy.pkl'

        self.cache_path = cast('str | None', cache_path)

        if console_qr is True:
            console_qr = 2

        try:
            self.core.auto_login(
                hotReload=bool(cache_path), statusStorageDir=cast(str, cache_path),
                enableCmdQR=console_qr, picDir=qr_path, qrCallback=qr_callback,
                loginCallback=login_callback, exitCallback=logout_callback
            )
        except FileNotFoundError as e:
            if 'xdg-open' in cast(str, e.strerror):
                raise Exception('use `console_qr` arg while under pure console environment')
            raise

        # 用于 "synccheck" 请求的 "_" 参数，每次请求时 + 1
        self._sync_check_iterations = int(time.time() * 1000)

        enhance_webwx_request(self)

        self.self = User(self.core.loginInfo['User'], self)
        self.file_helper = Chat(wrap_user_name('filehelper'), self)

        self.registered = Registered(self)

        self.puid_map: PuidMap | None = None
        self.auto_mark_as_read = False

        self.is_listening = False
        self.listening_thread: Thread | None = None

        self.temp_dir = tempfile.TemporaryDirectory(prefix='wxpy_')

        if start_immediately:
            self.start()

        # atexit.register(self.cleanup)

    def __repr__(self) -> str:
        return '<{}: {}>'.format(self.__class__.__name__, self.self.name)

    def __unicode__(self) -> str:
        return '<{}: {}>'.format(self.__class__.__name__, self.self.name)

    @handle_response()
    def logout(self) -> ReturnValue:
        """
        登出当前账号
        """

        logger.info('{}: logging out'.format(self))

        return self.core.logout()

    @property
    def alive(self) -> bool:
        """
        若为登陆状态，则为 True，否则为 False
        """

        return self.core.alive

    @alive.setter
    def alive(self, value: bool) -> None:
        self.core.alive = value

    def dump_login_status(self, cache_path: str | None = None) -> None:
        logger.debug('{}: dumping login status'.format(self))
        return self.core.dump_login_status(cache_path or self.cache_path)

    # chats

    def enable_puid(self, path: str | os.PathLike[str] = 'wxpy_puid.pkl', puid_logs: str | None = None) -> PuidMap:
        """
        **可选操作:** 启用聊天对象的 :any:`puid <Chat.puid>` 属性::

            # 启用 puid 属性，并指定 puid 所需的映射数据保存/载入路径
            bot.enable_puid('wxpy_puid.pkl')

            # 指定一个好友
            my_friend = bot.friends().search('游否')[0]

            # 查看他的 puid
            print(my_friend.puid)
            # 'edfe8468'

        ..  tip::

            | :any:`puid <Chat.puid>` 是 **wxpy 特有的聊天对象/用户ID**
            | 不同于其他 ID 属性，**puid** 可始终被获取到，且具有稳定的唯一性

        :param path: puid 所需的映射数据保存/载入路径
        :param puid_logs: PUID log path
        """

        puid_map = PuidMap(path, puid_logs)
        try:
            # Match the whole contact list before any puid can be handed out,
            # so that puids are kept no matter which chat is looked up first.
            puid_map.reconcile(self._stored_contacts())
        except Exception:
            logger.exception('%s: failed to match the contact list with known puids; until the next login, '
                             'a chat is given a new puid if its gender, region or signature has changed', self)

        self.puid_map = puid_map
        return self.puid_map

    def _stored_contacts(self) -> list[Friend | Group | MP]:
        """
        Friends, official accounts and groups as they are stored locally after
        login. Nothing is requested from the server, so groups are neither
        updated nor checked for membership.
        """
        chats: list[Friend | Group | MP] = []
        for attr, chat_class in ('memberList', Friend), ('mpList', MP), ('chatroomList', Group):
            for raw in list(self._retrieve_itchat_storage(attr)):
                # The name of a group stored without a name and without members
                # can only be obtained from the server.
                if chat_class is Group and not (raw.get('NickName') or raw.get('MemberList')):
                    continue
                chats.append(chat_class(raw, self))
        return chats

    def except_self(self, chats_or_dicts: Iterable[UserLike]) -> list[UserLike]:
        """
        从聊天对象合集或用户字典列表中排除自身

        :param chats_or_dicts: 聊天对象合集或用户字典列表
        :return: 排除自身后的列表
        :rtype: :class:`wxpy.Chats`
        """
        return list(filter(lambda x: get_user_name(x) != self.self.user_name, chats_or_dicts))

    # Todo: itchat 中更新本地聊天对象时，缺少线程锁，导致 AttributeError: 'NoneType' object has no attribute 'get'

    def chats(self, update: bool = False) -> Chats[Friend | Group | MP]:
        """
        获取所有聊天对象

        :param update: 是否更新
        :return: 聊天对象合集
        :rtype: :class:`wxpy.Chats`
        """
        return Chats(self.friends(update) + self.groups(update) + self.mps(update), self)

    def _retrieve_itchat_storage(self, attr: str) -> ContactList[Any]:
        with self.core.storageClass.updateLock:
            return getattr(self.core.storageClass, attr)

    @handle_response(Friend)
    def friends(self, update: bool = False) -> ContactList[ItchatUser]:
        """
        获取所有好友

        :param update: 是否更新
        :return: 聊天对象合集
        :rtype: :class:`wxpy.Chats`
        """

        if update:
            logger.info('{}: updating friends'.format(self))
            return self.core.get_friends(update=update)
        else:
            return self._retrieve_itchat_storage('memberList')

    @handle_response(Group)
    def groups(self, update: bool = False, contact_only: bool = False) -> Rooms:
        """
        获取所有群聊对象

        一些不活跃的群可能无法被获取到，可通过在群内发言，或修改群名称的方式来激活

        :param update: 是否更新
        :param contact_only: 是否限于保存为联系人的群聊
        :return: 群聊合集
        :rtype: :class:`wxpy.Groups`
        """

        # itchat 原代码有些难懂，似乎 itchat 中的 get_contact() 所获取的内容视其 update 参数而变化
        # 如果 update=False 获取所有类型的本地聊天对象
        # 反之如果 update=True，变为获取收藏的聊天室

        if update or contact_only:
            logger.info('{}: updating groups'.format(self))
            return self.core.get_chatrooms(update=update, contactOnly=contact_only)
        else:
            return self._retrieve_itchat_storage('chatroomList')

    @handle_response(MP)
    def mps(self, update: bool = False) -> ContactList[MassivePlatform]:
        """
        获取所有公众号

        :param update: 是否更新
        :return: 聊天对象合集
        :rtype: :class:`wxpy.Chats`
        """

        if update:
            logger.info('{}: updating mps'.format(self))
            return self.core.get_mps(update=update)
        else:
            return self._retrieve_itchat_storage('mpList')

    @handle_response(User)
    def user_details(self, user_or_users: UserLike | Sequence[UserLike], chunk_size: int = 50) -> object:
        """
        获取单个或批量获取多个用户的详细信息(地区、性别、签名等)，但不可用于群聊成员

        :param user_or_users: 单个或多个用户对象或 user_name
        :param chunk_size: 分配请求时的单批数量，目前为 50
        :return: 单个或多个用户用户的详细信息
        """

        def chunks() -> Iterator[Sequence[UserLike]]:
            total = ensure_list(user_or_users)
            for i in range(0, len(total), chunk_size):
                yield total[i:i + chunk_size]

        @handle_response()
        def process_one_chunk(_chunk: UserLike | Sequence[UserLike]) -> ItchatUser | list[ItchatUser | None] | None:
            return self.core.update_friend(userName=get_user_name(_chunk))

        if isinstance(user_or_users, (list, tuple)):
            ret = list()
            for chunk in chunks():
                chunk_ret = process_one_chunk(chunk)
                if isinstance(chunk_ret, list):
                    ret += chunk_ret
                else:
                    ret.append(chunk_ret)
            return ret
        else:
            return process_one_chunk(user_or_users)

    def search(self, keywords: str | Iterable[str] | None = None, **attributes: object) -> Chats[Friend | Group | MP]:
        """
        在所有类型的聊天对象中进行搜索

        ..  note::

            | 搜索结果为一个 :class:`Chats (列表) <Chats>` 对象
            | 建议搭配 :any:`ensure_one()` 使用

        :param keywords: 聊天对象的名称关键词
        :param attributes: 属性键值对，键可以是 sex(性别), province(省份), city(城市) 等。例如可指定 province='广东'
        :return: 匹配的聊天对象合集
        :rtype: :class:`wxpy.Chats`
        """

        return self.chats().search(keywords, **attributes)

    # add / create

    @handle_response()
    def add_friend(self, user: UserLike, verify_content: str = '') -> ReturnValue:
        """
        添加用户为好友

        :param user: 用户对象，或 user_name
        :param verify_content: 验证说明信息
        """

        logger.info('{}: adding {} (verify_content: {})'.format(self, user, verify_content))
        user_name = get_user_name(user)

        return self.core.add_friend(
            userName=user_name,
            status=2,
            verifyContent=verify_content,
            autoUpdate=True
        )

    @handle_response()
    def add_mp(self, user: UserLike) -> ReturnValue:

        """
        添加/关注 公众号

        :param user: 公众号对象，或 user_name
        """

        logger.info('{}: adding {}'.format(self, user))
        user_name = get_user_name(user)

        return self.core.add_friend(
            userName=user_name,
            status=1,
            autoUpdate=True
        )

    def accept_friend(self, user: UserLike, verify_content: str = '') -> Friend | None:
        """
        接受用户为好友

        :param user: 用户对象或 user_name
        :param verify_content: 验证说明信息
        :return: 新的好友对象
        :rtype: :class:`wxpy.Friend`
        """

        logger.info('{}: accepting {} (verify_content: {})'.format(self, user, verify_content))

        @handle_response()
        def do() -> ReturnValue:
            return self.core.add_friend(
                userName=get_user_name(user),
                status=3,
                verifyContent=verify_content,
                autoUpdate=True
            )

        do()
        # 若上一步没有抛出异常，则返回该好友
        for friend in self.friends():
            if friend == user:
                return friend

    def create_group(self, users: UserLike | Sequence[UserLike], topic: str | None = None) -> Group:
        """
        创建一个新的群聊

        :param users: 用户列表 (不含自己，至少 2 位)
        :param topic: 群名称
        :return: 若建群成功，返回一个新的群聊对象
        :rtype: :class:`wxpy.Group`
        """

        logger.info('{}: creating group (topic: {}), with users:\n{}'.format(
            self, topic, pformat(users)))

        @handle_response()
        def request() -> ReturnValue:
            return self.core.create_chatroom(
                memberList=dict_list,
                topic=topic or ''
            )

        dict_list = wrap_user_name(self.except_self(ensure_list(users)))
        ret = request()
        user_name = ret.get('ChatRoomName')
        if user_name:
            return Group(self.core.update_chatroom(userName=user_name), self)
        else:
            from ..utils import decode_text_from_webwx
            ret = decode_text_from_webwx(pformat(ret))
            raise Exception('Failed to create group:\n{}'.format(ret))

    # upload

    def upload_file(self, path: str) -> str | None:
        """
        | 上传文件，并获取 media_id
        | 可用于重复发送图片、表情、视频，和文件

        :param path: 文件路径
        :return: media_id
        :rtype: str
        """

        logger.info('{}: uploading file: {}'.format(self, path))

        @handle_response()
        def do() -> ReturnValue:
            upload = functools.partial(self.core.upload_file, fileDir=path)
            ext = os.path.splitext(path)[1].lower()

            if ext in ('.bmp', '.png', '.jpeg', '.jpg', '.gif'):
                return upload(isPicture=True)
            elif ext == '.mp4':
                return upload(isVideo=True)
            else:
                return upload()

        return do().get('MediaId')

    # messages / register

    def _process_message(self, msg: Message) -> None:
        """
        处理接收到的消息
        """

        if not self.alive:
            return

        config = self.registered.get_config(msg)

        logger.debug('{}: new message (func: {}):\n{}'.format(
            self, config.func.__name__ if config else None, msg))

        if config:

            def process() -> None:
                # noinspection PyBroadException
                try:
                    ret = config.func(msg)
                    if ret is not None:
                        msg.reply(ret)
                except:
                    logger.exception('an error occurred in {}.'.format(config.func))

                if self.auto_mark_as_read and not msg.type == SYSTEM and msg.sender != self.self:
                    from .. import ResponseError
                    try:
                        msg.chat.mark_as_read()
                    except ResponseError as e:
                        logger.warning('failed to mark as read: {}'.format(e))

            if config.run_async:
                start_new_thread(process, use_caller_name=True)
            else:
                process()

    def register(self, chats: ChatFilter | Sequence[ChatFilter] | None = None,
                 msg_types: str | Sequence[str] | None = None, except_self: bool = True, run_async: bool = True,
                 enabled: bool = True) -> Callable[[_F], _F]:
        """
        装饰器：用于注册消息配置

        :param chats: 消息所在的聊天对象：单个或列表形式的多个聊天对象或聊天类型，为空时匹配所有聊天对象
        :param msg_types: 消息的类型：单个或列表形式的多个消息类型，为空时匹配所有消息类型 (SYSTEM 类消息除外)
        :param except_self: 排除由自己发送的消息
        :param run_async: 是否异步执行所配置的函数：可提高响应速度
        :param enabled: 当前配置的默认开启状态，可事后动态开启或关闭
        """

        def do_register(func: _F) -> _F:
            self.registered.append(MessageConfig(
                bot=self, func=func, chats=chats, msg_types=msg_types,
                except_self=except_self, run_async=run_async, enabled=enabled
            ))

            return func

        return do_register

    def _listen(self) -> None:
        # Todo: 在短时间内收到多条消息时，会偶尔漏收消息(Web 微信没有问题)
        try:
            logger.info('{}: started'.format(self))
            self.is_listening = True

            while self.alive and self.is_listening:

                try:
                    msg = Message(self.core.msgList.get(timeout=0.5), self)
                except queue.Empty:
                    continue

                # noinspection PyBroadException
                try:
                    self._process_message(msg)
                except:
                    logger.exception('an error occurred while processing msg:\n{}'.format(msg))
        finally:
            self.is_listening = False
            logger.info('{}: stopped'.format(self))

    def start(self) -> None:
        """
        开始消息监听和处理 (登陆后会自动开始)
        """

        if not self.alive:
            logger.warning('{} has been logged out!'.format(self))
        elif self.is_listening:
            logger.warning('{} is already running, no need to start again.'.format(self))
        else:
            self.listening_thread = start_new_thread(self._listen)

    def stop(self) -> None:
        """
        停止消息监听和处理 (登出后会自动停止)
        """

        if self.is_listening:
            self.is_listening = False
            cast(Thread, self.listening_thread).join()
        else:
            logger.warning('{} is not running.'.format(self))

    def join(self) -> None:
        """
        堵塞进程，直到结束消息监听 (例如，机器人被登出时)
        """

        if isinstance(self.listening_thread, Thread):
            with suppress(KeyboardInterrupt):
                logger.info('{}: joined'.format(self))
                self.listening_thread.join()

    def cleanup(self) -> None:
        logger.info('{}: cleanup started'.format(self))

        # Save hot reload status first: once polling stops, the polling
        # thread may log out and clear the cookies and contacts at any time.
        if self.core.useHotReload:
            try:
                self.dump_login_status()
            except Exception as e:
                logger.warning('Error dumping login status: {}'.format(e))

        # Set alive to False first to signal all loops to stop
        self.alive = False
        self.is_listening = False

        # Close the session to interrupt any ongoing network requests
        # This will cause requests to raise exceptions and unblock threads
        try:
            self.core.s.close()
        except Exception as e:
            logger.warning('Error closing session: {}'.format(e))

        # Wait for listening thread to finish (with timeout)
        if self.listening_thread and isinstance(self.listening_thread, Thread):
            logger.info('{}: waiting for listening thread to finish'.format(self))
            self.listening_thread.join(timeout=5.0)
            if self.listening_thread.is_alive():
                logger.warning('{}: listening thread did not finish in time'.format(self))

        # Clear the message queue to prevent processing of pending messages
        while not self.core.msgList.empty():
            try:
                self.core.msgList.get_nowait()
            except queue.Empty:
                break

        # Clean up temp directory
        try:
            self.temp_dir.cleanup()
        except Exception as e:
            logger.warning('Error cleaning temp dir: {}'.format(e))

        logger.info('{}: cleanup completed'.format(self))
