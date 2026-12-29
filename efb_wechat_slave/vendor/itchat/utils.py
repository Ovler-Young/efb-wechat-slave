from __future__ import annotations

import copy
import logging
import os
import re
import socket
import subprocess
import sys
import traceback

from collections.abc import Iterable
from html import unescape
from typing import TYPE_CHECKING, Any, TypeVar, cast
from urllib.parse import urlsplit

from . import config

if TYPE_CHECKING:
    from .core import Core

logger = logging.getLogger('itchat')

_T = TypeVar('_T')
_D = TypeVar('_D', bound='dict[str, Any]')

emojiRegex = re.compile(r'<span class="emoji emoji(.{1,10})"></span>')

BLOCK: str | None = None


def get_block() -> str:
    global BLOCK
    if BLOCK is not None:
        return BLOCK
    try:
        b = u'\u2588'
        sys.stdout.write(b + '\r')
        sys.stdout.flush()
    except UnicodeEncodeError:
        BLOCK = 'MM'
    else:
        BLOCK = b
    return BLOCK

friendInfoTemplate: dict[str, int | str | list[dict[str, Any]]] = {}
for k in ('UserName', 'City', 'DisplayName', 'PYQuanPin', 'RemarkPYInitial', 'Province',
          'KeyWord', 'RemarkName', 'PYInitial', 'EncryChatRoomId', 'Alias', 'Signature',
          'NickName', 'RemarkPYQuanPin', 'HeadImgUrl'):
    friendInfoTemplate[k] = ''
for k in ('UniFriend', 'Sex', 'AppAccountFlag', 'VerifyFlag', 'ChatRoomId', 'HideInputBarFlag',
          'AttrStatus', 'SnsFlag', 'MemberCount', 'OwnerUin', 'ContactFlag', 'Uin',
          'StarFriend', 'Statues'):
    friendInfoTemplate[k] = 0
friendInfoTemplate['MemberList'] = cast('list[dict[str, Any]]', [])


def clear_screen() -> None:
    os.system('cls' if config.OS == 'Windows' else 'clear')


def __fix_miss_match(m: re.Match[str]) -> str:
    return '<span class="emoji emoji{}"></span>' \
        .format({
                    '1f63c': '1f601', '1f639': '1f602', '1f63a': '1f603',
                    '1f4ab': '1f616', '1f64d': '1f614', '1f63b': '1f60d',
                    '1f63d': '1f618', '1f64e': '1f621', '1f63f': '1f622',
                }.get(m.group(1), m.group(1)))


def _emoji_debugger(d: dict[str, Any], k: str) -> str:
    s = d[k].replace('<span class="emoji emoji1f450"></span',
                     '<span class="emoji emoji1f450"></span>')  # fix missing bug

    return emojiRegex.sub(__fix_miss_match, s)


def _emoji_formatter(m: re.Match[str]) -> str:
    s = m.group(1)
    if len(s) == 6:
        return ('\\U%s\\U%s' % (s[:2].rjust(8, '0'), s[2:].rjust(8, '0'))
                ).encode('utf8').decode('unicode-escape', 'replace')
    elif len(s) == 10:
        return ('\\U%s\\U%s' % (s[:5].rjust(8, '0'), s[5:].rjust(8, '0'))
                ).encode('utf8').decode('unicode-escape', 'replace')
    else:
        return ('\\U%s' % m.group(1).rjust(8, '0')
                ).encode('utf8').decode('unicode-escape', 'replace')


def emoji_formatter(d: dict[str, Any], k: str) -> None:
    """ _emoji_debugger is for bugs about emoji match caused by wechat backstage
    like :face with tears of joy: will be replaced with :cat face with tears of joy:
    """

    d[k] = _emoji_debugger(d, k)
    d[k] = emojiRegex.sub(_emoji_formatter, d[k])


def msg_formatter(d: dict[str, Any], k: str) -> None:
    emoji_formatter(d, k)
    d[k] = d[k].replace('<br/>', '\n')
    d[k] = unescape(d[k])


def check_file(fileDir: str) -> bool:
    try:
        with open(fileDir):
            pass
        return True
    except:
        return False


def print_qr(fileDir: str) -> None:
    if config.OS == 'Darwin':
        subprocess.call(['open', fileDir])
    elif config.OS == 'Linux':
        subprocess.call(['xdg-open', fileDir])
    else:
        os.startfile(fileDir)  # pyrefly: ignore[missing-attribute]  # exists on Windows, the system left over


def print_cmd_qr(qrText: str, white: str | None = None, black: str = '  ', enableCmdQR: bool | int = True) -> None:
    if white is None:
        white = get_block()
    blockCount = int(enableCmdQR)
    if abs(blockCount) == 0:
        blockCount = 1
    white *= abs(blockCount)
    if blockCount < 0:
        white, black = black, white
    sys.stdout.write(' ' * 50 + '\r')
    sys.stdout.flush()
    qr = qrText.replace('0', white).replace('1', black)
    sys.stdout.write(qr)
    sys.stdout.flush()


def struct_friend_info(knownInfo: dict[str, Any]) -> dict[str, Any]:
    member = cast('dict[str, Any]', copy.deepcopy(friendInfoTemplate))
    for k, v in copy.deepcopy(knownInfo).items(): member[k] = v
    return member


def search_dict_list(l: Iterable[_D], key: str, value: object) -> _D | None:
    """ Search a list of dict
        * return dict with specific value & key """
    for i in l:
        if i.get(key) == value:
            return i


def print_line(msg: str, oneLine: bool = False) -> None:
    if oneLine:
        sys.stdout.write(' ' * 40 + '\r')
        sys.stdout.flush()
    else:
        sys.stdout.write('\n')
    sys.stdout.write(msg.encode(sys.stdin.encoding or 'utf8', 'replace'
                                ).decode(sys.stdin.encoding or 'utf8', 'replace'))
    sys.stdout.flush()


def test_connect(retryTime: int = 5) -> bool | None:
    for i in range(retryTime):
        try:
            server = urlsplit(config.BASE_URL)
            socket.create_connection((server.hostname, server.port or 443), 10).close()
            return True
        except:
            if i == retryTime - 1:
                logger.error(traceback.format_exc())
                return False


def contact_deep_copy(core: Core, contact: _T) -> _T:
    with core.storageClass.updateLock:
        return copy.deepcopy(contact)


def get_image_postfix(data: bytes) -> str:
    data = data[:20]
    if b'GIF' in data:
        return 'gif'
    elif b'PNG' in data:
        return 'png'
    elif b'JFIF' in data:
        return 'jpg'
    return ''


def update_info_dict(oldInfoDict: dict[str, Any], newInfoDict: dict[str, Any]) -> None:
    """ only normal values will be updated here
        because newInfoDict is normal dict, so it's not necessary to consider templates
    """
    for k, v in newInfoDict.items():
        if any((isinstance(v, t) for t in (tuple, list, dict))):
            pass  # these values will be updated somewhere else
        elif oldInfoDict.get(k) is None or v not in (None, '', '0', 0):
            oldInfoDict[k] = v
