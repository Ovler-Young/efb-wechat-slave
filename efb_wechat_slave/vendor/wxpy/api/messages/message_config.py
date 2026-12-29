# coding: utf-8
from __future__ import annotations

import logging
import weakref
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Union

from ...utils import ensure_list

if TYPE_CHECKING:
    from ..bot import Bot
    from ..chats import Chat
    from .message import Message

logger = logging.getLogger(__name__)

Handler = Callable[['Message'], object]
# A chat, or a class of them.
ChatFilter = Union['Chat', type['Chat']]


class MessageConfig(object):
    """
    单个消息注册配置
    """

    def __init__(self, bot: Bot, func: Handler, chats: ChatFilter | Sequence[ChatFilter] | None,
                 msg_types: str | Sequence[str] | None, except_self: bool, run_async: bool, enabled: bool) -> None:
        self.bot: Bot = weakref.proxy(bot)
        self.func = func

        self.chats = ensure_list(chats)
        self.msg_types = ensure_list(msg_types)
        self.except_self = except_self

        self.run_async = run_async
        self._enabled: bool | None = None
        self.enabled = enabled

    @property
    def enabled(self) -> bool | None:
        """
        配置的开启状态
        """
        return self._enabled

    @enabled.setter
    def enabled(self, boolean: bool) -> None:
        """
        设置配置的开启状态
        """
        self._enabled = boolean
        logger.info(self)

    def __repr__(self) -> str:
        return '<{}: {}: {} ({}{})>'.format(
            self.__class__.__name__,
            self.bot.self.name,
            self.func.__name__,
            'Enabled' if self.enabled else 'Disabled',
            ', Async' if self.run_async else '',
        )

    def __unicode__(self) -> str:
        return '<{}: {}: {} ({}{})>'.format(
            self.__class__.__name__,
            self.bot.self.name,
            self.func.__name__,
            'Enabled' if self.enabled else 'Disabled',
            ', Async' if self.run_async else '',
        )
