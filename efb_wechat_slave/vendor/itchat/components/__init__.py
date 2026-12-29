from __future__ import annotations

from typing import TYPE_CHECKING

from .contact import load_contact
from .hotreload import load_hotreload
from .login import load_login
from .messages import load_messages
from .register import load_register

if TYPE_CHECKING:
    from ..core import Core


def load_components(core: type[Core]) -> None:
    load_contact(core)
    load_hotreload(core)
    load_login(core)
    load_messages(core)
    load_register(core)
