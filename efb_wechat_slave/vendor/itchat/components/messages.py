# pyrefly: ignore-errors[method-assign]
# load_messages puts these functions in place of Core's stubs. Their types are still compared.
from __future__ import annotations

import hashlib
import io
import json
import logging
import mimetypes
import os
import re
import time
from collections.abc import Callable
from urllib.parse import quote
from collections import OrderedDict
from typing import IO, TYPE_CHECKING, Any, TypedDict, Union, cast

import requests

from .contact import update_local_uin
from .. import config, utils
from ..returnvalues import ReturnValue
from ..storage import templates

if TYPE_CHECKING:
    from ..core import Core

logger = logging.getLogger('itchat')

# In place of a chatroom that is unknown
NO_CHATROOM: dict[str, Any] = {}

# Downloads into a file, or returns the content if none is given.
DownloadFn = Callable[..., Union[ReturnValue, bytes]]


class PreparedFile(TypedDict):
    fileSize: int
    fileMd5: str
    file_: io.BytesIO


def load_messages(core: type[Core]) -> None:
    core.send_raw_msg = send_raw_msg
    core.send_msg = send_msg
    core.upload_file = upload_file
    core.send_file = send_file
    core.send_image = send_image
    core.send_video = send_video
    core.send = send
    core.revoke = revoke


def get_download_fn(core: Core, url: str, msgId: str) -> DownloadFn:
    params = {
        'msgid': msgId,
        'skey': core.loginInfo['skey'], }
    headers = {'User-Agent': core.user_agent}

    def download_fn(downloadDir: str | None = None) -> ReturnValue | bytes:
        r = core.s.get(url, params=params, stream=True, headers=headers, timeout=config.TIMEOUT)
        tempStorage = io.BytesIO()
        for block in r.iter_content(1024):
            tempStorage.write(block)
        if downloadDir is None:
            return tempStorage.getvalue()
        with open(downloadDir, 'wb') as f:
            f.write(tempStorage.getvalue())
        tempStorage.seek(0)
        return ReturnValue({'BaseResponse': {
            'ErrMsg': 'Successfully downloaded',
            'Ret': 0, },
            'PostFix': utils.get_image_postfix(tempStorage.read(20)), })

    return download_fn


def get_attachment_download_fn(core: Core, url: str, params: dict[str, Any], headers: dict[str, str]) -> DownloadFn:
    def download_atta(attaDir: str | None = None) -> ReturnValue | bytes:
        r = core.s.get(url, params=params, stream=True, headers=headers, timeout=config.TIMEOUT)
        tempStorage = io.BytesIO()
        for block in r.iter_content(1024):
            tempStorage.write(block)
        if attaDir is None:
            return tempStorage.getvalue()
        with open(attaDir, 'wb') as f:
            f.write(tempStorage.getvalue())
        return ReturnValue({'BaseResponse': {
            'ErrMsg': 'Successfully downloaded',
            'Ret': 0, }})
    return download_atta


def produce_msg(core: Core, msgList: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """ for messages types
     * 40 msg, 43 videochat, 50 VOIPMSG, 52 voipnotifymsg
     * 53 webwxvoipnotifymsg, 9999 sysnotice
    """
    rl = []
    srl = [40, 43, 50, 52, 53, 9999]
    for m in msgList:
        # get actual opposite
        if m['FromUserName'] == core.storageClass.userName:
            actualOpposite = m['ToUserName']
        else:
            actualOpposite = m['FromUserName']
        # produce basic message
        if '@@' in m['FromUserName'] or '@@' in m['ToUserName']:
            produce_group_chat(core, m)
        else:
            utils.msg_formatter(m, 'Content')
        # set user of msg
        if '@@' in actualOpposite:
            m['User'] = core.search_chatrooms(userName=actualOpposite) or \
                        templates.Chatroom({'UserName': actualOpposite})
            # we don't need to update chatroom here because we have
            # updated once when producing basic message
        elif actualOpposite in ('filehelper', 'fmessage'):
            m['User'] = templates.User({'UserName': actualOpposite})
        else:
            m['User'] = core.search_mps(userName=actualOpposite) or \
                        core.search_friends(userName=actualOpposite) or \
                        templates.User(userName=actualOpposite)
            # by default we think there may be a user missing not a mp
        m['User'].core = core
        if m['MsgType'] == 1:  # words
            if m['Url']:
                regx = r'(.+?\(.+?\))'
                data = re.search(regx, m['Content'])
                data = 'Map' if data is None else data.group(1)
                msg = {
                    'Type': 'Map',
                    'Text': data, }
            else:
                msg = {
                    'Type': 'Text',
                    'Text': m['Content'], }
        elif m['MsgType'] == 3 or m['MsgType'] == 47:  # picture
            download_fn = get_download_fn(core,
                                          '%s/webwxgetmsgimg' % core.loginInfo['url'], m['NewMsgId'])
            msg = {
                'Type': 'Picture' if m['MsgType'] == 3 else 'Sticker',
                'FileName': '%s.%s' % (time.strftime('%y%m%d-%H%M%S', time.localtime()),
                                       'png' if m['MsgType'] == 3 else 'gif'),
                'Text': download_fn, }
        elif m['MsgType'] == 34:  # voice
            download_fn = get_download_fn(core,
                                          '%s/webwxgetvoice' % core.loginInfo['url'], m['NewMsgId'])
            msg = {
                'Type': 'Recording',
                'FileName': '%s.mp3' % time.strftime('%y%m%d-%H%M%S', time.localtime()),
                'Text': download_fn, }
        elif m['MsgType'] == 37:  # friends
            m['User']['UserName'] = m['RecommendInfo']['UserName']
            msg = {
                'Type': 'Friends',
                'Text': {
                    'status': m['Status'],
                    'userName': m['RecommendInfo']['UserName'],
                    'verifyContent': m['Ticket'],
                    'autoUpdate': m['RecommendInfo'], }, }
            cast('templates.User', m['User']).verifyDict = msg['Text']
        elif m['MsgType'] == 42:  # name card
            msg = {
                'Type': 'Card',
                'Text': m['RecommendInfo'], }
        elif m['MsgType'] in (43, 62):  # tiny video
            msgId = m['MsgId']

            url = '%s/webwxgetvideo' % core.loginInfo['url']
            params = {
                'msgid': msgId,
                'skey': core.loginInfo['skey'], }
            headers = {'Range': 'bytes=0-', 'User-Agent': core.user_agent}

            download_video = get_attachment_download_fn(core, url, params, headers)

            msg = {
                'Type': 'Video',
                'FileName': '%s.mp4' % time.strftime('%y%m%d-%H%M%S', time.localtime()),
                'Text': download_video, }
        elif m['MsgType'] == 49:  # App msg
            if m['AppMsgType'] == 0:  # chat history
                msg = {
                    'Type': 'Note',
                    'Text': m['Content'], }
            elif m['AppMsgType'] == 6:
                rawMsg = m
                cookiesList = {name: data for name, data in core.s.cookies.items()}
                url = core.loginInfo['fileUrl'] + '/webwxgetmedia'
                params = {
                    'sender': rawMsg['FromUserName'],
                    'mediaid': rawMsg['MediaId'],
                    'filename': rawMsg['FileName'],
                    'fromuser': core.loginInfo['wxuin'],
                    'pass_ticket': 'undefined',
                    'webwx_data_ticket': cookiesList['webwx_data_ticket'], }
                headers = {'User-Agent': core.user_agent}

                download_atta = get_attachment_download_fn(core, url, params, headers)

                msg = {
                    'Type': 'Attachment',
                    'Text': download_atta, }
            elif m['AppMsgType'] == 8:
                download_fn = get_download_fn(core,
                                              '%s/webwxgetmsgimg' % core.loginInfo['url'], m['NewMsgId'])
                msg = {
                    'Type': 'Picture',
                    'FileName': '%s.gif' % (
                        time.strftime('%y%m%d-%H%M%S', time.localtime())),
                    'Text': download_fn, }
            elif m['AppMsgType'] == 17:
                msg = {
                    'Type': 'Note',
                    'Text': m['FileName'], }
            elif m['AppMsgType'] == 2000:
                regx = r'\[CDATA\[(.+?)\][\s\S]+?\[CDATA\[(.+?)\]'
                data = re.search(regx, m['Content'])
                if data:
                    data = data.group(2).split(u'\u3002')[0]
                else:
                    data = 'You may found detailed info in Content key.'
                msg = {
                    'Type': 'Note',
                    'Text': data, }
            else:
                msg = {
                    'Type': 'Sharing',
                    'Text': m['FileName'], }
        elif m['MsgType'] == 51 and m['Content']:  # phone init
            msg = update_local_uin(core, m)
        elif m['MsgType'] == 10000:
            msg = {
                'Type': 'Note',
                'Text': m['Content'], }
        elif m['MsgType'] == 10002:
            regx = r'\[CDATA\[(.+?)\]\]'
            data = re.search(regx, m['Content'])
            data = 'System message' if data is None else data.group(1).replace('\\', '')
            msg = {
                'Type': 'Note',
                'Text': data, }
        elif m['MsgType'] in srl:
            msg = {
                'Type': 'Useless',
                'Text': 'UselessMsg', }
        else:
            logger.debug('Useless message received: %s\n%s' % (m['MsgType'], str(m)))
            msg = {
                'Type': 'Useless',
                'Text': 'UselessMsg', }
        m = dict(m, **msg)
        rl.append(m)
    return rl


def produce_group_chat(core: Core, msg: dict[str, Any]) -> None:
    r = re.match('(@[0-9a-z]*?):<br/>(.*)$', msg['Content'])
    if r:
        actualUserName, content = r.groups()
        chatroomUserName = msg['FromUserName']
    elif msg['FromUserName'] == core.storageClass.userName:
        actualUserName = core.storageClass.userName
        content = msg['Content']
        chatroomUserName = msg['ToUserName']
    else:
        msg['ActualUserName'] = core.storageClass.userName
        msg['ActualNickName'] = core.storageClass.nickName
        msg['IsAt'] = False
        utils.msg_formatter(msg, 'Content')
        return
    chatroom = core.storageClass.search_chatrooms(userName=chatroomUserName)
    member = utils.search_dict_list((chatroom or NO_CHATROOM).get(
        'MemberList') or (), 'UserName', actualUserName)
    if member is None:
        chatroom = core.update_chatroom(chatroomUserName)
        member = utils.search_dict_list((chatroom or NO_CHATROOM).get(
            'MemberList') or (), 'UserName', actualUserName)
    if member is None:
        logger.debug('chatroom member fetch failed with %s' % actualUserName)
        msg['ActualNickName'] = ''
        msg['IsAt'] = False
    else:
        msg['ActualNickName'] = member.get('DisplayName', '') or member['NickName']
        atFlag = '@' + (cast('dict[str, Any]', chatroom)['Self'].get('DisplayName', '')
                        or cast(str, core.storageClass.nickName))
        msg['IsAt'] = (
                (atFlag + (u'\u2005' if u'\u2005' in msg['Content'] else ' '))
                in msg['Content'] or msg['Content'].endswith(atFlag))
    msg['ActualUserName'] = actualUserName
    msg['Content'] = content
    utils.msg_formatter(msg, 'Content')


def send_raw_msg(self: Core, msgType: int, content: str, toUserName: str | None) -> ReturnValue:
    url = '%s/webwxsendmsg' % self.loginInfo['url']
    data = {
        'BaseRequest': self.loginInfo['BaseRequest'],
        'Msg': {
            'Type': msgType,
            'Content': content,
            'FromUserName': self.storageClass.userName,
            'ToUserName': (toUserName if toUserName else self.storageClass.userName),
            'LocalID': int(time.time() * 1e4),
            'ClientMsgId': int(time.time() * 1e4),
        },
        'Scene': 0, }
    headers = {'ContentType': 'application/json; charset=UTF-8', 'User-Agent': self.user_agent}
    r = self.s.post(url, headers=headers,
                    data=json.dumps(data, ensure_ascii=False).encode('utf8'))
    return ReturnValue(rawResponse=r)


def send_msg(self: Core, msg: str = 'Test Message', toUserName: str | None = None) -> ReturnValue:
    logger.debug('Request to send a text message to %s: %s' % (toUserName, msg))
    r = self.send_raw_msg(1, msg, toUserName)
    return r


def _prepare_file(fileDir: str, file_: IO[bytes] | None = None) -> PreparedFile | ReturnValue:
    if file_:
        if hasattr(file_, 'read'):
            content = file_.read()
        else:
            return ReturnValue({'BaseResponse': {
                'ErrMsg': 'file_ param should be opened file',
                'Ret': -1005, }})
    else:
        if not utils.check_file(fileDir):
            return ReturnValue({'BaseResponse': {
                'ErrMsg': 'No file found in specific dir',
                'Ret': -1002, }})
        with open(fileDir, 'rb') as f:
            content = f.read()
    return {'fileSize': len(content), 'fileMd5': hashlib.md5(content).hexdigest(), 'file_': io.BytesIO(content)}


def upload_file(self: Core, fileDir: str, isPicture: bool = False, isVideo: bool = False,
                toUserName: str = 'filehelper', file_: IO[bytes] | None = None,
                preparedFile: PreparedFile | None = None) -> ReturnValue:
    logger.debug('Request to upload a %s: %s' % (
        'picture' if isPicture else 'video' if isVideo else 'file', fileDir))
    if not preparedFile:
        prepared = _prepare_file(fileDir, file_)
        if isinstance(prepared, ReturnValue):  # what went wrong
            return prepared
        preparedFile = prepared
    fileSize, fileMd5, file_ = \
        preparedFile['fileSize'], preparedFile['fileMd5'], preparedFile['file_']
    fileSymbol = 'pic' if isPicture else 'video' if isVideo else 'doc'
    chunks = int((fileSize - 1) / 524288) + 1
    clientMediaId = int(time.time() * 1e4)
    uploadMediaRequest = json.dumps(OrderedDict([
        ('UploadType', 2),
        ('BaseRequest', self.loginInfo['BaseRequest']),
        ('ClientMediaId', clientMediaId),
        ('TotalLen', fileSize),
        ('StartPos', 0),
        ('DataLen', fileSize),
        ('MediaType', 4),
        ('FromUserName', self.storageClass.userName),
        ('ToUserName', toUserName),
        ('FileMd5', fileMd5)]
    ), separators=(',', ':'))
    r = {'BaseResponse': {'Ret': -1005, 'ErrMsg': 'Empty file detected'}}
    for chunk in range(chunks):
        r = upload_chunk_file(self, fileDir, fileSymbol, fileSize,
                              file_, chunk, chunks, uploadMediaRequest)
    file_.close()
    if isinstance(r, dict):
        return ReturnValue(r)
    return ReturnValue(rawResponse=r)


def upload_chunk_file(core: Core, fileDir: str, fileSymbol: str, fileSize: int, file_: IO[bytes], chunk: int,
                      chunks: int, uploadMediaRequest: str) -> requests.Response:
    url = core.loginInfo.get('fileUrl', core.loginInfo['url']) + \
          '/webwxuploadmedia?f=json'
    # save it on server
    cookiesList = {name: data for name, data in core.s.cookies.items()}
    fileType = mimetypes.guess_type(fileDir)[0] or 'application/octet-stream'
    fileName = os.path.basename(fileDir)
    files: OrderedDict[str, Any] = OrderedDict([
        ('id', (None, 'WU_FILE_0')),
        ('name', (None, fileName)),
        ('type', (None, fileType)),
        ('lastModifiedDate', (None, time.strftime('%a %b %d %Y %H:%M:%S GMT+0800 (CST)'))),
        ('size', (None, str(fileSize))),
        ('chunks', (None, None)),
        ('chunk', (None, None)),
        ('mediatype', (None, fileSymbol)),
        ('uploadmediarequest', (None, uploadMediaRequest)),
        ('webwx_data_ticket', (None, cookiesList['webwx_data_ticket'])),
        ('pass_ticket', (None, core.loginInfo['pass_ticket'])),
        ('filename', (quote(fileName), file_.read(524288), 'application/octet-stream'))])
    if chunks == 1:
        del files['chunk']
        del files['chunks']
    else:
        files['chunk'], files['chunks'] = (None, str(chunk)), (None, str(chunks))
    headers = {'User-Agent': core.user_agent}
    return core.s.post(url, files=files, headers=headers, timeout=config.TIMEOUT)


def send_file(self: Core, fileDir: str, toUserName: str | None = None, mediaId: str | None = None,
              file_: IO[bytes] | None = None) -> ReturnValue:
    logger.debug('Request to send a file(mediaId: %s) to %s: %s' % (
        mediaId, toUserName, fileDir))
    if hasattr(fileDir, 'read'):
        return ReturnValue({'BaseResponse': {
            'ErrMsg': 'fileDir param should not be an opened file in send_file',
            'Ret': -1005, }})
    if toUserName is None:
        toUserName = self.storageClass.userName
    preparedFile = _prepare_file(fileDir, file_)
    if isinstance(preparedFile, ReturnValue):  # what went wrong
        return preparedFile
    fileSize = preparedFile['fileSize']
    if mediaId is None:
        r = self.upload_file(fileDir, preparedFile=preparedFile)
        if r:
            mediaId = r['MediaId']
        else:
            return r
    url = '%s/webwxsendappmsg?fun=async&f=json' % self.loginInfo['url']
    data = {
        'BaseRequest': self.loginInfo['BaseRequest'],
        'Msg': {
            'Type': 6,
            'Content': ("<appmsg appid='wxeb7ec651dd0aefa9' sdkver=''><title>%s</title>" % os.path.basename(fileDir) +
                        "<des></des><action></action><type>6</type><content></content><url></url><lowurl></lowurl>" +
                        "<appattach><totallen>%s</totallen><attachid>%s</attachid>" % (str(fileSize), mediaId) +
                        "<fileext>%s</fileext></appattach><extinfo></extinfo></appmsg>" % os.path.splitext(fileDir)[
                            1].replace('.', '')),
            'FromUserName': self.storageClass.userName,
            'ToUserName': toUserName,
            'LocalID': int(time.time() * 1e4),
            'ClientMsgId': int(time.time() * 1e4), },
        'Scene': 0, }
    headers = {
        'User-Agent': self.user_agent,
        'Content-Type': 'application/json;charset=UTF-8', }
    r = self.s.post(url, headers=headers,
                    data=json.dumps(data, ensure_ascii=False).encode('utf8'))
    return ReturnValue(rawResponse=r)


def send_image(self: Core, fileDir: str | None = None, toUserName: str | None = None, mediaId: str | None = None,
               file_: IO[bytes] | None = None) -> ReturnValue:
    logger.debug('Request to send a image(mediaId: %s) to %s: %s' % (
        mediaId, toUserName, fileDir))
    if fileDir or file_:
        if hasattr(fileDir, 'read'):
            file_, fileDir = cast('IO[bytes]', fileDir), None
        if fileDir is None:
            fileDir = 'tmp.jpg'  # specific fileDir to send gifs
    else:
        return ReturnValue({'BaseResponse': {
            'ErrMsg': 'Either fileDir or file_ should be specific',
            'Ret': -1005, }})
    if toUserName is None:
        toUserName = self.storageClass.userName
    if mediaId is None:
        r = self.upload_file(fileDir, isPicture=not fileDir[-4:] == '.gif', file_=file_)
        if r:
            mediaId = r['MediaId']
        else:
            return r
    url = '%s/webwxsendmsgimg?fun=async&f=json' % self.loginInfo['url']
    data = {
        'BaseRequest': self.loginInfo['BaseRequest'],
        'Msg': {
            'Type': 3,
            'MediaId': mediaId,
            'FromUserName': self.storageClass.userName,
            'ToUserName': toUserName,
            'LocalID': int(time.time() * 1e4),
            'ClientMsgId': int(time.time() * 1e4), },
        'Scene': 0, }
    if fileDir[-4:] == '.gif':
        url = '%s/webwxsendemoticon?fun=sys' % self.loginInfo['url']
        data['Msg']['Type'] = 47
        data['Msg']['EmojiFlag'] = 2
    headers = {
        'User-Agent': self.user_agent,
        'Content-Type': 'application/json;charset=UTF-8', }
    r = self.s.post(url, headers=headers,
                    data=json.dumps(data, ensure_ascii=False).encode('utf8'))
    return ReturnValue(rawResponse=r)


def send_video(self: Core, fileDir: str | None = None, toUserName: str | None = None, mediaId: str | None = None,
               file_: IO[bytes] | None = None) -> ReturnValue:
    logger.debug('Request to send a video(mediaId: %s) to %s: %s' % (
        mediaId, toUserName, fileDir))
    if fileDir or file_:
        if hasattr(fileDir, 'read'):
            file_, fileDir = cast('IO[bytes]', fileDir), None
        if fileDir is None:
            fileDir = 'tmp.mp4'  # specific fileDir to send other formats
    else:
        return ReturnValue({'BaseResponse': {
            'ErrMsg': 'Either fileDir or file_ should be specific',
            'Ret': -1005, }})
    if toUserName is None:
        toUserName = self.storageClass.userName
    if mediaId is None:
        r = self.upload_file(fileDir, isVideo=True, file_=file_)
        if r:
            mediaId = r['MediaId']
        else:
            return r
    url = '%s/webwxsendvideomsg?fun=async&f=json&pass_ticket=%s' % (
        self.loginInfo['url'], self.loginInfo['pass_ticket'])
    data = {
        'BaseRequest': self.loginInfo['BaseRequest'],
        'Msg': {
            'Type': 43,
            'MediaId': mediaId,
            'FromUserName': self.storageClass.userName,
            'ToUserName': toUserName,
            'LocalID': int(time.time() * 1e4),
            'ClientMsgId': int(time.time() * 1e4), },
        'Scene': 0, }
    headers = {
        'User-Agent': self.user_agent,
        'Content-Type': 'application/json;charset=UTF-8', }
    r = self.s.post(url, headers=headers,
                    data=json.dumps(data, ensure_ascii=False).encode('utf8'))
    return ReturnValue(rawResponse=r)


def send(self: Core, msg: str, toUserName: str | None = None, mediaId: str | None = None) -> ReturnValue:
    if not msg:
        r = ReturnValue({'BaseResponse': {
            'ErrMsg': 'No message.',
            'Ret': -1005, }})
    elif msg[:5] == '@fil@':
        if mediaId is None:
            r = self.send_file(msg[5:], toUserName)
        else:
            r = self.send_file(msg[5:], toUserName, mediaId)
    elif msg[:5] == '@img@':
        if mediaId is None:
            r = self.send_image(msg[5:], toUserName)
        else:
            r = self.send_image(msg[5:], toUserName, mediaId)
    elif msg[:5] == '@msg@':
        r = self.send_msg(msg[5:], toUserName)
    elif msg[:5] == '@vid@':
        if mediaId is None:
            r = self.send_video(msg[5:], toUserName)
        else:
            r = self.send_video(msg[5:], toUserName, mediaId)
    else:
        r = self.send_msg(msg, toUserName)
    return r


def revoke(self: Core, msgId: str, toUserName: str, localId: str | None = None) -> ReturnValue:
    url = '%s/webwxrevokemsg' % self.loginInfo['url']
    data = {
        'BaseRequest': self.loginInfo['BaseRequest'],
        "ClientMsgId": localId or str(time.time() * 1e3),
        "SvrMsgId": msgId,
        "ToUserName": toUserName}
    headers = {
        'ContentType': 'application/json; charset=UTF-8',
        'User-Agent': self.user_agent}
    r = self.s.post(url, headers=headers,
                    data=json.dumps(data, ensure_ascii=False).encode('utf8'))
    return ReturnValue(rawResponse=r)
