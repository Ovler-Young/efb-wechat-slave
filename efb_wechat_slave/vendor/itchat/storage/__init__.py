from __future__ import annotations

import copy
from collections.abc import Callable
from threading import Lock
from typing import TYPE_CHECKING, Any, Concatenate, ParamSpec, TypeVar, overload

from .messagequeue import Queue
from .templates import (
    ContactList, AbstractUserDict, User,
    MassivePlatform, Chatroom, ChatroomMember)

if TYPE_CHECKING:
    from ..core import Core

P = ParamSpec('P')
R = TypeVar('R')


def contact_change(fn: Callable[Concatenate[Core, P], R]) -> Callable[Concatenate[Core, P], R]:
    def _contact_change(core: Core, *args: P.args, **kwargs: P.kwargs) -> R:
        with core.storageClass.updateLock:
            return fn(core, *args, **kwargs)

    return _contact_change


class Storage(object):
    def __init__(self, core: Core) -> None:
        self.userName: str | None = None
        self.nickName: str | None = None
        self.updateLock = Lock()
        self.memberList: ContactList[User] = ContactList()
        self.mpList: ContactList[MassivePlatform] = ContactList()
        self.chatroomList: ContactList[Chatroom] = ContactList()
        self.msgList = Queue(-1)
        self.lastInputUserName: str | None = None
        self.memberList.set_default_value(contactClass=User)
        self.memberList.core = core
        self.mpList.set_default_value(contactClass=MassivePlatform)
        self.mpList.core = core
        self.chatroomList.set_default_value(contactClass=Chatroom)
        self.chatroomList.core = core

    def dumps(self) -> dict[str, Any]:
        return {
            'userName': self.userName,
            'nickName': self.nickName,
            'memberList': self.memberList,
            'mpList': self.mpList,
            'chatroomList': self.chatroomList,
            'lastInputUserName': self.lastInputUserName, }

    def loads(self, j: dict[str, Any]) -> None:
        self.userName = j.get('userName', None)
        self.nickName = j.get('nickName', None)
        del self.memberList[:]
        for i in j.get('memberList', []):
            self.memberList.append(i)
        del self.mpList[:]
        for i in j.get('mpList', []):
            self.mpList.append(i)
        del self.chatroomList[:]
        for i in j.get('chatroomList', []):
            self.chatroomList.append(i)
        # I tried to solve everything in pickle
        # but this way is easier and more storage-saving
        for chatroom in self.chatroomList:
            if 'MemberList' in chatroom:
                for member in chatroom['MemberList']:
                    member.core = chatroom.core
                    member.chatroom = chatroom
            if 'Self' in chatroom:
                chatroom['Self'].core = chatroom.core
                chatroom['Self'].chatroom = chatroom
        self.lastInputUserName = j.get('lastInputUserName', None)

    @overload
    def search_friends(self, *, userName: str | None) -> User | None: ...

    @overload
    def search_friends(self, name: str | None = None, userName: str | None = None, remarkName: str | None = None,
                       nickName: str | None = None,
                       wechatAccount: str | None = None) -> User | list[User] | None: ...

    def search_friends(self, name: str | None = None, userName: str | None = None, remarkName: str | None = None,
                       nickName: str | None = None, wechatAccount: str | None = None) -> User | list[User] | None:
        with self.updateLock:
            if (name or userName or remarkName or nickName or wechatAccount) is None:
                return copy.deepcopy(self.memberList[0])  # my own account
            elif userName:  # return the only userName match
                for m in self.memberList:
                    if m['UserName'] == userName:
                        return copy.deepcopy(m)
            else:
                matchDict: dict[str, str | None] = {
                    'RemarkName': remarkName,
                    'NickName': nickName,
                    'Alias': wechatAccount, }
                for k in ('RemarkName', 'NickName', 'Alias'):
                    if matchDict[k] is None:
                        del matchDict[k]
                if name:  # select based on name
                    contact = []
                    for m in self.memberList:
                        if any([m.get(k) == name for k in ('RemarkName', 'NickName', 'Alias')]):
                            contact.append(m)
                else:
                    contact = self.memberList[:]
                if matchDict:  # select again based on matchDict
                    friendList = []
                    for m in contact:
                        if all([m.get(k) == v for k, v in matchDict.items()]):
                            friendList.append(m)
                    return copy.deepcopy(friendList)
                else:
                    return copy.deepcopy(contact)

    @overload
    def search_chatrooms(self, *, userName: str | None) -> Chatroom | None: ...

    @overload
    def search_chatrooms(self, name: str | None = None,
                         userName: str | None = None) -> Chatroom | list[Chatroom] | None: ...

    def search_chatrooms(self, name: str | None = None,
                         userName: str | None = None) -> Chatroom | list[Chatroom] | None:
        with self.updateLock:
            if userName is not None:
                for m in self.chatroomList:
                    if m['UserName'] == userName:
                        return copy.deepcopy(m)
            elif name is not None:
                matchList = []
                for m in self.chatroomList:
                    if name in m['NickName']:
                        matchList.append(copy.deepcopy(m))
                return matchList

    @overload
    def search_mps(self, *, userName: str | None) -> MassivePlatform | None: ...

    @overload
    def search_mps(self, name: str | None = None,
                   userName: str | None = None) -> MassivePlatform | list[MassivePlatform] | None: ...

    def search_mps(self, name: str | None = None,
                   userName: str | None = None) -> MassivePlatform | list[MassivePlatform] | None:
        with self.updateLock:
            if userName is not None:
                for m in self.mpList:
                    if m['UserName'] == userName:
                        return copy.deepcopy(m)
            elif name is not None:
                matchList = []
                for m in self.mpList:
                    if name in m['NickName']:
                        matchList.append(copy.deepcopy(m))
                return matchList
