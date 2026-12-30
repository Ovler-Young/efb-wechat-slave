import logging
import queue
from typing import Any, Optional, override

from ..returnvalues import ReturnValue
from .templates import AttributeDict

logger = logging.getLogger('itchat')


class Queue(queue.Queue['Message']):
    @override
    def put(self, item: dict[str, Any], block: bool = True, timeout: Optional[float] = None) -> None:
        super().put(Message(item), block, timeout)


class Message(AttributeDict):
    def download(self, fileName: str) -> ReturnValue | bytes:
        if hasattr(self.text, '__call__'):
            return self.text(fileName)
        else:
            return b''

    @override
    def __getitem__(self, value: str) -> Any:
        if value in ('isAdmin', 'isAt'):
            v = value[0].upper() + value[1:]  # ''[1:] == ''
            logger.debug('%s is expired in 1.3.0, use %s instead.' % (value, v))
            value = v
        return super(Message, self).__getitem__(value)

    def __str__(self) -> str:
        return '{%s}' % ', '.join(
            ['%s: %s' % (repr(k), repr(v)) for k, v in self.items()])

    def __repr__(self) -> str:
        return '<%s: %s>' % (self.__class__.__name__.split('.')[-1],
                             self.__str__())
