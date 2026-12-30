# coding: utf-8
from __future__ import annotations

from typing import TYPE_CHECKING, Any, override

from .user import User

if TYPE_CHECKING:
    from ....itchat.returnvalues import ReturnValue
    from .group import Group


# Todo: 若尝试获取群成员信息时为空，自动更新成员信息 (并要照顾到遍历所有群成员的场景)


class Member(User):
    """
    群聊成员对象
    """

    def __init__(self, raw: dict[str, Any], group: Group) -> None:
        super(Member, self).__init__(raw, group.bot)
        self._group_user_name = group.user_name

    @property
    def group(self) -> Group:
        for _group in self.bot.groups():
            if _group.user_name == self._group_user_name:
                return _group
        raise Exception('failed to find the group belong to')

    @property
    def display_name(self) -> str | None:
        """
        在群聊中的显示昵称
        """
        return self.raw.get('DisplayName')

    def remove(self) -> ReturnValue:
        """
        从群聊中移除该成员
        """
        return self.group.remove_members(self)

    @property
    @override
    def name(self) -> str | None:
        """
        | 该群成员的友好名称
        | 具体为: 从 群聊显示名称、昵称(或群名称)，或微信号中，按序选取第一个可用的
        """
        for attr in 'display_name', 'nick_name', 'wxid':
            _name = getattr(self, attr, None)
            if _name:
                return _name
