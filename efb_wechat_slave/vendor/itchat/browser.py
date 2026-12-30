"""Connect to WeChat as Chrome does: requests keeps cookies, redirects and forms, curl_cffi sends each request."""
from __future__ import annotations

import io
import math
import random
import re
import string
from collections import defaultdict
from collections.abc import Mapping
from contextlib import suppress
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast, override
from urllib.parse import urlsplit

import requests
from curl_cffi import CurlECode, CurlInfo, CurlOpt
from curl_cffi import requests as curl
from requests.adapters import HTTPAdapter
from urllib3 import HTTPHeaderDict, HTTPResponse
from urllib3.exceptions import ProtocolError
from urllib3.util import wait_for_read

if TYPE_CHECKING:
    from curl_cffi.requests import HttpMethod

PROFILE = 'chrome154'
# As the profile claims them. A change of the profile needs new values here, and the headers below measured again.
USER_AGENT = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/154.0.0.0 Safari/537.36')
BRANDS = '"Chromium";v="154", "Google Chrome";v="154", "Not A(Brand";v="99"'
PLATFORM = '"macOS"'
LANGUAGE = 'zh-CN,zh;q=0.9'

Server = tuple[str, str]  # scheme, and host with port

NOT_SENT = (CurlECode.COULDNT_RESOLVE_HOST, CurlECode.COULDNT_CONNECT, CurlECode.SSL_CONNECT_ERROR)
DROPPED = (CurlECode.GOT_NOTHING, CurlECode.SEND_ERROR, CurlECode.RECV_ERROR)
# The same over HTTP/2, after a proper close or an error. Only for a GET: the channel sends a dropped message again.
DROPPED_HTTP2 = (CurlECode.HTTP2, CurlECode.HTTP2_STREAM)


def browser_headers(request: requests.PreparedRequest) -> dict[str, str]:
    """What Chrome sends for this request of the WeChat page, in its order. Names are lowered for HTTP/2 by curl."""
    url = urlsplit(cast(str, request.url))
    host = cast(str, url.hostname)
    name = url.path.rsplit('/', 1)[-1]
    page = 'https://' + re.sub(r'^(login|webpush|file)\.', '', host).replace('weixin', 'wx')
    post = request.method == 'POST'
    upload = name == 'webwxuploadmedia'
    # The empty name is the page itself, where a logout leads to.
    data = not upload and (post or name in ('webwxgetcontact', 'webwxnewloginpage', 'webwxlogout', ''))
    video = 'Range' in request.headers
    if upload or data:
        accept, mode, dest, priority = '*/*', 'cors', 'empty', 'u=1, i'
    elif video:
        accept, mode, dest, priority = '*/*', 'no-cors', 'video', 'i'
    elif host.startswith(('login.', 'webpush.')):
        accept, mode, dest, priority = '*/*', 'no-cors', 'script', None
    else:
        accept = 'image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8'
        mode, dest, priority = 'no-cors', 'image', 'i'
    headers = [
        ('Connection', 'keep-alive'),
        ('sec-ch-ua-platform', PLATFORM),
        ('Accept-Encoding', 'identity;q=1, *;q=0' if video else None),
        ('User-Agent', USER_AGENT),
        ('Accept', 'application/json, text/plain, */*' if data else None),
        ('sec-ch-ua', BRANDS),
        ('Content-Type', request.headers['Content-Type'] if upload else
         'application/json;charset=UTF-8' if post else None),
        ('sec-ch-ua-mobile', '?0'),
        ('Accept', None if data else accept),
        ('Origin', page if post else None),
        ('Sec-Fetch-Site', 'same-origin' if page == 'https://' + host else 'same-site'),
        ('Sec-Fetch-Mode', mode),
        ('Sec-Fetch-Dest', dest),
        ('Referer', page + '/'),
        ('Accept-Encoding', None if video else 'gzip, deflate, br, zstd'),
        ('Accept-Language', LANGUAGE),
        ('Cookie', request.headers.get('Cookie')),
        ('Range', request.headers.get('Range')),
        ('priority', priority),
    ]
    return {name: value for name, value in headers if value is not None}


class BrowserAdapter(HTTPAdapter):
    """
    Repeats and fails like the adapter of requests, so that callers see the errors they know: 30 more attempts if
    no connection can be made, one more for a GET without an answer, and none for a POST, which may have arrived.
    Without an answer, a GET ends in a ConnectionError and a POST in a ReadTimeout.
    """

    def __init__(self) -> None:
        super().__init__()
        # For each server, the handles that no request uses, and their connections.
        self.idle: defaultdict[Server, list[tuple[curl.Session[curl.Response], int]]] = defaultdict(list)

    def take_handle(self, server: Server) -> curl.Session[curl.Response]:
        """A handle whose connection to the server is still open, or a new one."""
        with suppress(IndexError):  # Another thread may take the last one.
            while True:
                handle, connection = self.idle[server].pop()
                # As in urllib3: something to read before a request means that the server has ended the connection.
                # curl can miss that over HTTP/2, and the request would not reach the server.
                # pyrefly: ignore[bad-argument-type]  # select takes a file number too
                if connection >= 0 and not wait_for_read(connection, 0):
                    return handle
                handle.close()
        return curl.Session(use_thread_local_curl=False, impersonate=PROFILE, default_headers=False,
                            discard_cookies=True, allow_redirects=False,
                            timeout=None,  # pyrefly: ignore[bad-argument-type]  # no limit; missing in curl_cffi's type
                            curl_infos=[CurlInfo.ACTIVESOCKET])

    @override
    def send(self, request: requests.PreparedRequest, stream: bool = False,
             timeout: float | tuple[float, float] | tuple[float, None] | None = None, verify: bool | str = True,
             cert: bytes | str | tuple[bytes | str, bytes | str] | None = None,
             proxies: Mapping[str, str] | None = None) -> requests.Response:
        connect, read = timeout if isinstance(timeout, tuple) else (timeout, timeout)
        headers, body = browser_headers(request), request.body
        if 'boundary=' in headers.get('Content-Type', ''):
            old = headers['Content-Type'].split('boundary=')[1]
            new = '----WebKitFormBoundary' + ''.join(random.choices(string.ascii_letters + string.digits, k=16))
            headers['Content-Type'] = headers['Content-Type'].replace(old, new)
            body = cast(bytes, body).replace(old.encode(), new.encode())
        options = {
            CurlOpt.CONNECTTIMEOUT_MS: int((connect or 0) * 1000),
            # Limits the silence, not the whole request: less than 1 byte per second for so many seconds.
            CurlOpt.LOW_SPEED_LIMIT: 1,
            CurlOpt.LOW_SPEED_TIME: math.ceil(read or 0),
            CurlOpt.SPLIT_COOKIES: 1,
            CurlOpt.HTTPHEADER_ORDER: ','.join(['Host', 'Connection', 'Content-Length', *list(headers)[1:]]),
        }
        server, unanswered = cast(Server, urlsplit(request.url)[:2]), 0
        for attempt in range(31):
            handle = self.take_handle(server)
            handle.curl_options = options
            try:
                answer = handle.request(cast('HttpMethod', request.method), cast(str, request.url), data=body,
                                        headers=headers, verify=cast(bool, verify),
                                        accept_encoding=headers['Accept-Encoding'], quote=False)
                self.idle[server].append((handle, cast('dict[CurlInfo, int]', answer.infos)[CurlInfo.ACTIVESOCKET]))
                break
            except curl.RequestsError as e:
                handle.close()  # Used again, it could send the next request into the same dead connection.
                timed_out = e.code == CurlECode.OPERATION_TIMEDOUT
                if e.response is not None and e.response.status_code:
                    # The request has arrived, so this must not look like a dropped connection.
                    if timed_out:
                        raise requests.ConnectionError(e, request=request) from e
                    raise requests.exceptions.ChunkedEncodingError(e, request=request) from e
                # Only curl's text tells a connection that was not made in time from an answer that did not come.
                unsent = e.code in NOT_SENT or timed_out and re.search('(Resolving|Connection) time', str(e))
                unanswered += not unsent
                if attempt < 30 and (unsent or request.method == 'GET' and unanswered < 2):
                    continue
                if timed_out and not unsent and request.method != 'GET':
                    raise requests.ReadTimeout(e, request=request) from e
                dropped = e.code in DROPPED or request.method == 'GET' and e.code in DROPPED_HTTP2
                cause = ConnectionResetError(str(e)) if dropped else e
                raise requests.ConnectionError(ProtocolError('Connection aborted.', cause), request=request) from e
        # The body is unpacked already. requests takes the cookies from the original response.
        # pyrefly: ignore[unbound-name]  # the last attempt ends in an answer or an error
        answer_fields = cast('list[tuple[str, str]]', answer.headers.multi_items())
        fields = HTTPHeaderDict((name, value) for name, value in answer_fields
                                if name.lower() not in ('content-encoding', 'content-length', 'transfer-encoding'))
        return self.build_response(request, HTTPResponse(
            io.BytesIO(answer.content), fields, answer.status_code, reason=answer.reason, preload_content=False,
            # pyrefly: ignore[bad-argument-type]  # requests uses only these three
            original_response=SimpleNamespace(msg=fields, isclosed=lambda: True, close=lambda: None)))

    @override
    def close(self) -> None:
        super().close()
        for handles in list(self.idle.values()):
            with suppress(IndexError):
                while True:
                    handles.pop()[0].close()
