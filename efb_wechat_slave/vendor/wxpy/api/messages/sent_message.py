# coding: utf-8
from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ...utils import repr_message

if TYPE_CHECKING:
    from ....itchat.returnvalues import ReturnValue
    from ..bot import Bot
    from ..chats import Chat, Member, User

logger = logging.getLogger(__name__)


class SentMessage(object):
    """
    程序中通过 .send/reply() 系列方法发出的消息
    """

    def __init__(self, attributes: dict[str, Any]) -> None:

        # 消息的类型 (仅可为 'Text', 'Picture', 'Video', 'Attachment')
        self.type: str | None = None

        # 消息的服务端 ID
        self.id: int | None = None

        # 消息的本地 ID (撤回时需要用到)
        self.local_id: str | None = None

        # 消息的文本内容
        self.text: str | None = None

        # 消息附件的本地路径
        self.path: str | None = None

        # 消息的附件 media_id
        self.media_id: str | None = None

        # 本地发送时间
        self.create_time: datetime | None = None

        # 接收服务端响应时间
        self.receive_time: datetime | None = None

        self.receiver: Chat = attributes['receiver']

        # send_raw_msg 的各属性
        self.raw_type: int | None = None
        self.raw_content: str | None = None
        self.uri: str | None = None
        self.msg_ext: dict[str, Any] | None = None

        for k, v in attributes.items():
            setattr(self, k, v)

    def __hash__(self) -> int:
        return hash((SentMessage, self.id))

    def __repr__(self):
        return repr_message(self)

    def __unicode__(self):
        return repr_message(self)

    @property
    def latency(self) -> float | None:
        """
        消息的延迟秒数 (发送时间和响应时间的差值)
        """
        if self.create_time and self.receive_time:
            return (self.receive_time - self.create_time).total_seconds()

    @property
    def chat(self) -> Chat:
        """
        消息所在的聊天会话 (始终为消息的接受者)
        """
        return self.receiver

    @property
    def member(self) -> Member | None:
        """
        若在群聊中发送消息，则为群员
        """
        from ... import Group

        if isinstance(self.receiver, Group):
            return self.receiver.self

    @property
    def bot(self) -> Bot:
        """
        消息所属的机器人
        """
        return self.receiver.bot

    @property
    def sender(self) -> User:
        """
        消息的发送者
        """
        return self.receiver.bot.self

    def recall(self) -> ReturnValue:
        """
        撤回本条消息 (应为 2 分钟内发出的消息)
        """

        logger.info('recalling msg:\n{}'.format(self))

        from ...utils import BaseRequest
        req = BaseRequest(self.bot, '/webwxrevokemsg')
        req.data.update({
            "ClientMsgId": self.local_id,
            "SvrMsgId": str(self.id),
            "ToUserName": self.receiver.user_name,
        })

        # noinspection PyUnresolvedReferences
        return req.post()
