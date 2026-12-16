import pickle
from types import SimpleNamespace
from unittest.mock import Mock

from efb_wechat_slave.vendor import itchat
from efb_wechat_slave.vendor.wxpy.api.bot import Bot


def test_cleanup_keeps_saved_login_when_polling_stops_at_once(tmp_path):
    """
    Stopping the bot must not save a session that the polling thread has
    already cleared on its way out; otherwise the next start needs a new
    QR code scan.
    """
    cache_path = tmp_path / "wxpy.pkl"
    core = itchat.Core()
    core.useHotReload = True
    core.hotReloadDir = str(cache_path)
    core.alive = True
    core.s.cookies.set("wxuin", "12345")

    # The polling thread notices the stop and logs out (clearing cookies)
    # as soon as the session is closed.
    core.s.close = lambda: core.logout()

    bot = Bot.__new__(Bot)
    bot.core = core
    bot.cache_path = str(cache_path)
    bot.self = SimpleNamespace(name="me")
    bot.listening_thread = None
    bot.temp_dir = Mock()

    bot.cleanup()

    with open(cache_path, "rb") as f:
        assert pickle.load(f)["cookies"] == {"wxuin": "12345"}
