from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any, Self, TypeVar, Union, cast, override
from weakref import ref

from ..returnvalues import ReturnValue
from ..utils import update_info_dict

if TYPE_CHECKING:
    from ..core import Core

logger = logging.getLogger('itchat')

_C = TypeVar('_C', bound='AbstractUserDict')
# Members of a chatroom, of which only the UserName is read.
Members = Sequence[dict[str, Any]]
# What an update returns: the updated chat, or why there is none.
Updated = Union['AbstractUserDict', ReturnValue, 'list[User | None]', None]


class AttributeDict(dict[str, Any]):
    def __getattr__(self, value: str) -> Any:
        keyName = value[0].upper() + value[1:]
        try:
            return self[keyName]
        except KeyError:
            raise AttributeError("'%s' object has no attribute '%s'" % (
                self.__class__.__name__.split('.')[-1], keyName))

    @override
    def get(self, v: str, d: Any = None, /) -> Any:
        try:
            return self[v]
        except KeyError:
            return d


class UnInitializedItchat(object):
    def _raise_error(self, *args: object, **kwargs: object) -> None:
        logger.warning('An itchat instance is called before initialized')

    def __getattr__(self, value: str) -> Callable[..., None]:
        return self._raise_error


class ContactList(list[_C]):
    """ when a dict is append, init function will be called to format that dict """

    def __init__(self, *args: Iterable[_C], **kwargs: Any) -> None:
        super(ContactList, self).__init__(*args, **kwargs)
        self.__setstate__(None)

    @property
    def core(self) -> Core:
        return getattr(self, '_core', lambda: fakeItchat)() or fakeItchat

    @core.setter
    def core(self, value: Core) -> None:
        self._core = ref(value)

    def set_default_value(self, initFunction: Callable[[ContactList[_C], _C], _C | None] | None = None,
                          contactClass: type[_C] | None = None) -> None:
        if callable(initFunction):
            self.contactInitFn = initFunction
        if callable(contactClass):
            self.contactClass = contactClass

    @override
    def append(self, value: dict[str, Any], /) -> None:
        contact = self.contactClass(value)
        contact.core = self.core
        if self.contactInitFn is not None:
            contact = self.contactInitFn(self, contact) or contact
        super(ContactList, self).append(contact)

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        r = self.__class__([copy.deepcopy(v) for v in self])
        r.contactInitFn = self.contactInitFn
        r.contactClass = self.contactClass
        r.core = self.core
        return r

    def __getstate__(self) -> int:
        return 1

    def __setstate__(self, state: object) -> None:
        self.contactInitFn: Callable[[ContactList[_C], _C], _C | None] | None = None
        self.contactClass: type[_C] = cast('type[_C]', User)  # until set_default_value

    def __str__(self) -> str:
        return '[%s]' % ', '.join([repr(v) for v in self])

    def __repr__(self) -> str:
        return '<%s: %s>' % (self.__class__.__name__.split('.')[-1],
                             self.__str__())


class AbstractUserDict(AttributeDict):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super(AbstractUserDict, self).__init__(*args, **kwargs)

    @property
    def core(self) -> Core:
        return getattr(self, '_core', lambda: fakeItchat)() or fakeItchat

    @core.setter
    def core(self, value: Core) -> None:
        self._core = ref(value)

    @override
    def update(self) -> Updated:  # pyrefly: ignore[bad-override]  # itchat's own meaning, not that of dict
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not be updated' % \
                      self.__class__.__name__, }, })

    def set_alias(self, alias: str) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not set alias' % \
                      self.__class__.__name__, }, })

    def set_pinned(self, isPinned: bool = True) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not be pinned' % \
                      self.__class__.__name__, }, })

    def verify(self) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s do not need verify' % \
                      self.__class__.__name__, }, })

    def get_head_image(self, imageDir: str | None = None) -> ReturnValue | bytes:
        return self.core.get_head_img(self.userName, picDir=imageDir)

    def delete_member(self, userName: Members) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not delete member' % \
                      self.__class__.__name__, }, })

    def add_member(self, userName: Members) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not add member' % \
                      self.__class__.__name__, }, })

    def send_raw_msg(self, msgType: int, content: str) -> ReturnValue:
        return self.core.send_raw_msg(msgType, content, self.userName)

    def send_msg(self, msg: str = 'Test Message') -> ReturnValue:
        return self.core.send_msg(msg, self.userName)

    def send_file(self, fileDir: str, mediaId: str | None = None) -> ReturnValue:
        return self.core.send_file(fileDir, self.userName, mediaId)

    def send_image(self, fileDir: str, mediaId: str | None = None) -> ReturnValue:
        return self.core.send_image(fileDir, self.userName, mediaId)

    def send_video(self, fileDir: str | None = None, mediaId: str | None = None) -> ReturnValue:
        return self.core.send_video(fileDir, self.userName, mediaId)

    def send(self, msg: str, mediaId: str | None = None) -> ReturnValue:
        return self.core.send(msg, self.userName, mediaId)

    def search_member(self, name: str | None = None, userName: str | None = None, remarkName: str | None = None,
                      nickName: str | None = None,
                      wechatAccount: str | None = None) -> ReturnValue | ChatroomMember | list[ChatroomMember] | None:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s do not have members' % \
                      self.__class__.__name__, }, })

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        r = self.__class__()
        for k, v in self.items():
            r[copy.deepcopy(k)] = copy.deepcopy(v)
        r.core = self.core
        return r

    def __str__(self) -> str:
        return '{%s}' % ', '.join(
            ['%s: %s' % (repr(k), repr(v)) for k, v in self.items()])

    def __repr__(self) -> str:
        return '<%s: %s>' % (self.__class__.__name__.split('.')[-1],
                             self.__str__())

    def __getstate__(self) -> int:
        return 1

    def __setstate__(self, state: object) -> None:
        pass


class User(AbstractUserDict):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super(User, self).__init__(*args, **kwargs)
        self.__setstate__(None)

    @override
    def update(self) -> Updated:
        r = self.core.update_friend(self.userName)
        if isinstance(r, User):
            update_info_dict(self, r)
        return r

    @override
    def set_alias(self, alias: str) -> ReturnValue:
        return self.core.set_alias(self.userName, alias)

    @override
    def set_pinned(self, isPinned: bool = True) -> ReturnValue:
        return self.core.set_pinned(self.userName, isPinned)

    @override
    def verify(self) -> ReturnValue:
        return self.core.add_friend(**self.verifyDict)

    @override
    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        r = super(User, self).__deepcopy__(memo)
        r.verifyDict = copy.deepcopy(self.verifyDict)
        return r

    @override
    def __setstate__(self, state: object) -> None:
        super(User, self).__setstate__(state)
        self.verifyDict: dict[str, Any] = {}
        self['MemberList'] = fakeContactList


class MassivePlatform(AbstractUserDict):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super(MassivePlatform, self).__init__(*args, **kwargs)
        self.__setstate__(None)

    @override
    def __setstate__(self, state: object) -> None:
        super(MassivePlatform, self).__setstate__(state)
        self['MemberList'] = fakeContactList


class Chatroom(AbstractUserDict):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super(Chatroom, self).__init__(*args, **kwargs)
        memberList: ContactList[ChatroomMember] = ContactList()
        userName = self.get('UserName', '')
        refSelf = ref(self)

        def init_fn(parentList: ContactList[ChatroomMember], d: ChatroomMember) -> None:
            d.chatroom = refSelf() or \
                         parentList.core.search_chatrooms(userName=userName)

        memberList.set_default_value(init_fn, ChatroomMember)
        if 'MemberList' in self:
            for member in self.memberList:
                memberList.append(member)
        self['MemberList'] = memberList

    @property
    @override
    def core(self) -> Core:
        return getattr(self, '_core', lambda: fakeItchat)() or fakeItchat

    @core.setter
    def core(self, value: Core) -> None:
        self._core = ref(value)
        self.memberList.core = value
        for member in self.memberList:
            member.core = value

    @override
    def update(self, detailedMember: bool = False) -> Updated:
        r = self.core.update_chatroom(self.userName, detailedMember)
        if r:
            update_info_dict(self, r)
            self['MemberList'] = r['MemberList']
        return r

    @override
    def set_alias(self, alias: str) -> ReturnValue:
        return self.core.set_chatroom_name(self.userName, alias)

    @override
    def set_pinned(self, isPinned: bool = True) -> ReturnValue:
        return self.core.set_pinned(self.userName, isPinned)

    @override
    def delete_member(self, userName: Members) -> ReturnValue:
        return self.core.delete_member_from_chatroom(self.userName, userName)

    @override
    def add_member(self, userName: Members) -> ReturnValue:
        return self.core.add_member_into_chatroom(self.userName, userName)

    @override
    def search_member(self, name: str | None = None, userName: str | None = None, remarkName: str | None = None,
                      nickName: str | None = None,
                      wechatAccount: str | None = None) -> ChatroomMember | list[ChatroomMember] | None:
        with self.core.storageClass.updateLock:
            if (name or userName or remarkName or nickName or wechatAccount) is None:
                return None
            elif userName:  # return the only userName match
                for m in self.memberList:
                    if m.userName == userName:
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

    @override
    def __setstate__(self, state: object) -> None:
        super(Chatroom, self).__setstate__(state)
        if not 'MemberList' in self:
            self['MemberList'] = fakeContactList


class ChatroomMember(AbstractUserDict):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super(AbstractUserDict, self).__init__(*args, **kwargs)
        self.__setstate__(None)

    @property
    def chatroom(self) -> Chatroom:
        r = getattr(self, '_chatroom', lambda: fakeChatroom)()
        if r is None:
            userName = getattr(self, '_chatroomUserName', '')
            r = self.core.search_chatrooms(userName=userName)
            if isinstance(r, dict):
                self.chatroom = r
        return r or fakeChatroom

    @chatroom.setter
    def chatroom(self, value: object) -> None:
        if isinstance(value, dict) and 'UserName' in value:
            self._chatroom = ref(value)
            self._chatroomUserName = value['UserName']

    @override
    def get_head_image(self, imageDir: str | None = None) -> ReturnValue | bytes:
        return self.core.get_head_img(self.userName, self.chatroom.userName, picDir=imageDir)

    @override
    def delete_member(self, userName: Members) -> ReturnValue:
        return self.core.delete_member_from_chatroom(self.chatroom.userName, self.userName)

    @override
    def send_raw_msg(self, msgType: int, content: str) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not send message directly' % \
                      self.__class__.__name__, }, })

    @override
    def send_msg(self, msg: str = 'Test Message') -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not send message directly' % \
                      self.__class__.__name__, }, })

    @override
    def send_file(self, fileDir: str, mediaId: str | None = None) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not send message directly' % \
                      self.__class__.__name__, }, })

    @override
    def send_image(self, fileDir: str, mediaId: str | None = None) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not send message directly' % \
                      self.__class__.__name__, }, })

    @override
    def send_video(self, fileDir: str | None = None, mediaId: str | None = None) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not send message directly' % \
                      self.__class__.__name__, }, })

    @override
    def send(self, msg: str, mediaId: str | None = None) -> ReturnValue:
        return ReturnValue({'BaseResponse': {
            'Ret': -1006,
            'ErrMsg': '%s can not send message directly' % \
                      self.__class__.__name__, }, })

    @override
    def __setstate__(self, state: object) -> None:
        super(ChatroomMember, self).__setstate__(state)
        self['MemberList'] = fakeContactList


def wrap_user_dict(d: dict[str, Any]) -> Chatroom | MassivePlatform | User:
    userName = cast(str, d.get('UserName'))
    if '@@' in userName:
        r = Chatroom(d)
    elif d.get('VerifyFlag', 8) & 8 == 0:
        r = User(d)
    else:
        r = MassivePlatform(d)
    return r


fakeItchat = cast('Core', UnInitializedItchat())
fakeContactList: ContactList[ChatroomMember] = ContactList()
fakeChatroom = Chatroom()
