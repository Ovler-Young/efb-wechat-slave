# coding: utf-8

import io
import json
import logging
import re
import tempfile
import time
import threading
from gettext import translation
from importlib.resources import files
from json import JSONDecodeError
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, Optional, List, Tuple, Callable, BinaryIO, IO, Union, Final, cast, override
from uuid import uuid4

import requests
import yaml
from PIL import Image
from pyqrcode import QRCode
from urllib3.exceptions import ProtocolError

from ehforwarderbot import Message, MsgType, Status, Chat, coordinator
from ehforwarderbot import utils as efb_utils
from ehforwarderbot.channel import SlaveChannel
from ehforwarderbot.chat import SystemChat, SelfChatMember
from ehforwarderbot.exceptions import EFBMessageTypeNotSupported, EFBMessageError, EFBChatNotFound, \
    EFBOperationNotSupported
from ehforwarderbot.status import MessageRemoval
from ehforwarderbot.types import MessageID, ModuleID, InstanceID, ChatID
from ehforwarderbot.utils import extra
from . import utils as ews_utils
from .__version__ import __version__
from .chats import ChatManager
from .slave_message import SlaveMessageManager
from .utils import ExperimentalFlagsManager, gif_conversion
from .vendor import wxpy
from .vendor.wxpy import ResponseError
from .vendor.wxpy.utils import PuidMap


class WeChatChannel(SlaveChannel):
    """
    EFB Channel - WeChat Slave Channel
    Based on wxpy (itchat), WeChat Web Client

    Author: Eana Hufwe <https://github.com/blueset>
    """

    channel_name = "WeChat Slave"
    channel_emoji = "💬"
    channel_id = ModuleID('blueset.wechat')

    __version__ = __version__

    supported_message_types = {MsgType.Text, MsgType.Sticker, MsgType.Image,
                               MsgType.File, MsgType.Video, MsgType.Link, MsgType.Voice,
                               MsgType.Animation}
    logger: logging.Logger = logging.getLogger(
        "plugins.%s.WeChatChannel" % channel_id)
    done_reauth: threading.Event = threading.Event()
    # True only while logging in again, never during the first login.
    _relogin_in_progress: bool = False
    _stop_polling_event: threading.Event = threading.Event()
    # Timer of the next contact refresh; None when no refresh is scheduled.
    _contact_refresh_timer: Optional[threading.Timer] = None
    _contact_refresh_lock = threading.Lock()
    # Timer of the notice sent before the session usually ends; None when not scheduled.
    _session_notice_timer: Optional[threading.Timer] = None

    config: Dict[str, Any] = dict()

    bot: wxpy.Bot

    # GNU Gettext Translator

    translator = translation("efb_wechat_slave",
                             str(files('efb_wechat_slave') / 'locale'),
                             fallback=True)

    _: Callable[[str], str] = translator.gettext
    ngettext: Callable[[str, str, int], str] = translator.ngettext

    # Constants
    MAX_FILE_SIZE: int = 5 * 2 ** 20
    MAX_SEND_FILE_SIZE: int = 25 * 2 ** 20  # For files, audio, and video
    # Seconds an outgoing message waits for a re-login in progress to finish
    REAUTH_WAIT_TIMEOUT: float = 120
    # Seconds between a login that has failed and the next attempt
    LOGIN_RETRY_INTERVAL: float = 5
    # Seconds between two refreshes of the contact list while logged in
    CONTACT_REFRESH_INTERVAL: float = 24 * 60 * 60
    # Seconds to connect, and to wait for data, when fetching the contact list for a refresh
    CONTACT_REFRESH_TIMEOUT = (10, 60)
    # Days after login when the user is told the session may end soon
    SESSION_NOTICE_DAYS: int = 30
    # Days after login when WeChat has usually ended the session
    SESSION_EXPIRY_DAYS: int = 31
    SYSTEM_ACCOUNTS: Final = {
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'filehelper': _('filehelper'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'newsapp': _('newsapp'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'fmessage': _('fmessage'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'weibo': _('weibo'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'qqmail': _('qqmail'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'tmessage': _('tmessage'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'qmessage': _('qmessage'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'qqsync': _('qqsync'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'floatbottle': _('floatbottle'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'lbsapp': _('lbsapp'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'shakeapp': _('shakeapp'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'medianote': _('medianote'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'qqfriend': _('qqfriend'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'readerapp': _('readerapp'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'blogapp': _('blogapp'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'facebookapp': _('facebookapp'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'masssendapp': _('masssendapp'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'meishiapp': _('meishiapp'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'feedsapp': _('feedsapp'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'voip': _('voip'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'blogappweixin': _('blogappweixin'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'weixin': _('weixin'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'brandsessionholder': _('brandsessionholder'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'weixinreminder': _('weixinreminder'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'officialaccounts': _('officialaccounts'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'notification_messages': _('notification_messages'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'wxitil': _('wxitil'),
        # TRANSLATORS: Translate this to the corresponding display name of the WeChat system account. Guessed names are not accepted.
        'userexperience_alarm': _('userexperience_alarm'),
    }
    MEDIA_MSG_TYPES: Final = {MsgType.Voice, MsgType.Video, MsgType.Animation,
                              MsgType.Image, MsgType.Sticker, MsgType.File}

    QUOTE_DIVIDER = "- - - - - - - - - - - - - - -"

    def __init__(self, instance_id: Optional[InstanceID] = None) -> None:
        """
        Initialize the channel

        Args:
            coordinator (:obj:`ehforwarderbot.coordinator.EFBCoordinator`):
                The EFB framework coordinator
        """
        super().__init__(cast(InstanceID, instance_id))
        self.load_config()

        PuidMap.SYSTEM_ACCOUNTS = self.SYSTEM_ACCOUNTS

        self.flag: ExperimentalFlagsManager = ExperimentalFlagsManager(self)

        self.qr_uuid: Tuple[str, int] = ('', 0)
        # Messages about logging in shown in the master channel: kind -> (ID, content)
        self._login_messages: Dict[str, Tuple[MessageID, Tuple[str, Optional[str]]]] = {}
        self.user_auth_chat = SystemChat(channel=self,
                                         name=self._("EWS User Auth"),
                                         uid=ChatID("__ews_user_auth__"))

        # Set once logged in, with the managers below ready.
        self._logged_in = threading.Event()
        # Set once the first login shows a QR code, fails or succeeds.
        self._start_released = threading.Event()
        # Held while logging in, so only one login runs at a time.
        self._login_lock = threading.Lock()
        threading.Thread(target=self._first_login,
                         name="EWS first login thread", daemon=True).start()
        # A saved session is logged in before EFB goes on starting, as before,
        # but a QR code waits for its scan without holding up other channels.
        self._start_released.wait()

    def _first_login(self) -> None:
        """Log in for the first time, which also sets up the managers."""
        with self._login_lock:
            try:
                if not self._keep_logging_in(first_start=True):
                    return
                if self._start_released.is_set():
                    # A QR code or a failure was shown, so someone is waiting to hear it worked.
                    self._notify_master(self._("Successfully logged in."))
            finally:
                self._start_released.set()
        if not self.bot.alive:
            self.exit_callback()

    def _relogin(self) -> None:
        """Log in again. Called with ``_login_lock`` held, which it releases."""
        try:
            logged_in = self._keep_logging_in()
        finally:
            self._login_lock.release()
        if logged_in and not self.bot.alive:
            # The new session has ended already, while its end could not be acted on.
            self.exit_callback()

    def _keep_logging_in(self, first_start: bool = False) -> bool:
        """Try to log in, showing one QR code after another, until it works.

        Returns False if EFB stops first.
        """
        while not self._stop_polling_event.is_set():
            try:
                self.authenticate('_login_qr_code', first_start=first_start)
                if first_start:
                    self.slave_message: SlaveMessageManager = SlaveMessageManager(self)
                    self.chats: ChatManager = ChatManager(self)
                    self._logged_in.set()
                self._login_messages = {}
                return True
            except Exception as e:
                self.logger.exception("Failed to log in.")
                self._show_login_failure(e)
                self._start_released.set()
                self._stop_polling_event.wait(self.LOGIN_RETRY_INTERVAL)
        return False

    def _login_qr_code(self, uuid: str, status: str, qrcode: Optional[bytes] = None) -> None:
        """Show a QR code of a login and let EFB go on starting.

        At start, the master channel is initialized after this one, so the
        first QR code waits for it.
        """
        self._start_released.set()
        while not getattr(coordinator, 'master', None):
            if self._stop_polling_event.wait(0.1):
                return
        show = getattr(self, self.flag('qr_reload'), self.master_qr_code)
        return show(uuid, status, qrcode)

    def _not_logged_in_text(self) -> str:
        return self._("WeChat is not logged in yet, waiting for a QR code scan.")

    def load_config(self) -> None:
        """
        Load configuration from path specified by the framework.

        Configuration file is in YAML format.
        """
        config_path = efb_utils.get_config_path(self.channel_id)
        if not config_path.exists():
            return
        with config_path.open() as f:
            d = yaml.full_load(f)
            if not d:
                return
            self.config: Dict[str, Any] = d

    #
    # Utilities
    #

    def console_qr_code(self, uuid: str, status: Union[str, int], qrcode: Optional[bytes] = None) -> None:
        status = int(status)
        if self.qr_uuid == (uuid, status):
            return
        self.qr_uuid = (uuid, status)
        if status == 201:
            qr = self._('Confirm on your phone.')
            return self.logger.log(99, qr)
        elif status == 200:
            self._hold_messages_for_relogin()
            qr = self._("Successfully logged in.")
            return self.logger.log(99, qr)
        else:
            # 0: First QR code
            # 408: Updated QR code
            qr = self._("EWS: Please scan the QR code with your camera, screenshots will not work. ({0}, {1})") \
                     .format(uuid, status) + "\n"
            if status == 408:
                qr += self._("QR code expired, please scan the new one.") + "\n"
            qr += "\n"
            qr_url = "https://login.weixin.qq.com/l/" + uuid
            qr_obj = QRCode(qr_url)
            if self.flag("imgcat_qr"):
                qr_file = io.BytesIO()
                qr_obj.png(qr_file, scale=10)
                qr_file.seek(0)
                qr += ews_utils.imgcat(qr_file,
                                       f"{self.channel_id}_QR_{uuid}.png")
            else:
                qr += qr_obj.terminal()
            qr += "\n" + self._("If the QR code was not shown correctly, please visit:\n"
                                "https://login.weixin.qq.com/qrcode/{0}").format(uuid)
            return self.logger.log(99, qr)

    def master_qr_code(self, uuid: str, status: Union[str, int], qrcode: Optional[bytes] = None) -> None:
        status = int(status)
        if self.qr_uuid == (uuid, status):
            return
        self.qr_uuid = (uuid, status)

        if status == 201:
            self._show_in_master('status', self._('Confirm on your phone.'))
        elif status == 200:
            self._hold_messages_for_relogin()
            self._show_in_master('status', self._("Scanned successfully, loading contacts…"))
        elif status == 0:
            # A new code. One that expires (400, 408) is followed by the next at once.
            if 'qr' in self._login_messages:
                text = self._("QR code expired, please scan the new one.")
            else:
                text = self._("Scan this QR code with WeChat to log in.")
            self._show_in_master('qr', text, "https://login.weixin.qq.com/l/" + uuid)

    def _show_login_failure(self, error: Exception) -> None:
        """Tell the user why logging in failed, with any link in the reason also as a QR code."""
        reason = str(error) or type(error).__name__
        if isinstance(error, requests.RequestException):
            # Its text can quote the request, whose query holds login tickets.
            reason = re.sub(r"\?\S+", "?…", reason)
        self._show_in_master('status', self._("Failed to log in to WeChat: {error}\nTrying again.")
                             .format(error=reason))
        link = re.search(r"https?://[\w\-.~:/?#\[\]@!$&()*+,;=%]+", reason, re.ASCII)
        if link:
            url = link.group().rstrip(".,;)")
            self._show_in_master('link', url, url)

    def _show_in_master(self, kind: str, text: str, qr: Optional[str] = None) -> None:
        """Show a message about logging in, in place of the last one of its kind.

        With ``qr``, the message is a picture of it as a QR code. Never raises.
        """
        try:
            if not getattr(coordinator, 'master', None):
                return
            uid, shown = self._login_messages.get(kind, (None, None))
            if shown == (text, qr):
                # Telegram refuses an edit that changes nothing.
                return
            editing = uid is not None
            uid = uid or MessageID(f"ews_auth_{kind}_{uuid4()}")
            msg = Message(
                uid=uid,
                type=MsgType.Text,
                chat=self.user_auth_chat,
                author=self.user_auth_chat.other,
                deliver_to=coordinator.master,
                text=text,
            )
            if qr:
                file = NamedTemporaryFile(suffix=".png")
                QRCode(qr).png(file, scale=10)
                msg.type = MsgType.Image
                msg.path = Path(file.name)
                msg.file = cast(BinaryIO, file)
                msg.mime = 'image/png'
            if editing:
                msg.edit = True
                msg.edit_media = qr is not None
            self._login_messages[kind] = (uid, (text, qr))
            coordinator.send_message(msg)
        except Exception:
            self.logger.exception("Failed to show the login in the master channel.")

    def _notify_master(self, text: str) -> None:
        """Send a text notice to the master channel. Never raises."""
        try:
            if not getattr(coordinator, 'master', None):
                return
            coordinator.send_message(Message(
                uid=MessageID(f"__reauth__.{uuid4()}"),
                type=MsgType.Text,
                chat=self.user_auth_chat,
                author=self.user_auth_chat.other,
                deliver_to=coordinator.master,
                text=text,
            ))
        except Exception:
            self.logger.exception(
                "Failed to send a notice to the master channel.")

    def _hold_messages_for_relogin(self) -> None:
        """Hold outgoing messages once the QR code scan is confirmed.

        Only applies while logging in again: the first login has no previous
        session that messages could be waiting to replace.
        """
        if self._relogin_in_progress:
            self.done_reauth.clear()

    def _wait_for_reauth(self) -> None:
        """Wait for a re-login to finish once its QR code scan is confirmed.

        The hold begins when the scan is confirmed: from then on the new
        session is loading its chats, so anything sent has to wait until
        it is ready. Before that, nothing is held and messages go through
        the previous session as usual.

        Raises:
            EFBMessageError: If not logged in yet, or if the new session
                is not ready in time.
        """
        if not self._logged_in.is_set():
            raise EFBMessageError(self._not_logged_in_text())
        if not self.done_reauth.wait(self.REAUTH_WAIT_TIMEOUT):
            raise EFBMessageError(
                self._("WeChat is re-logging in, please retry later."))

    def _retire_puid_map(self, bot: Optional[wxpy.Bot]) -> None:
        """Stop the chat ID mapping of a replaced session from being saved.

        Otherwise it would overwrite the mapping of the session that
        replaced it when the process exits. Never raises.
        """
        puid_map = getattr(bot, 'puid_map', None)
        if puid_map is None:
            return
        try:
            puid_map.close()
        except Exception:
            self.logger.exception(
                "Failed to retire the chat ID mapping of the previous session.")

    def _schedule_contact_refresh(self, bot: wxpy.Bot, after_refresh: bool = False) -> None:
        """Schedule the next contact refresh of a login session.

        Nothing is scheduled for a session that is no longer in use or once
        the channel is stopping, nor after a refresh that was cancelled
        while it was running.
        """
        with self._contact_refresh_lock:
            if bot is not self.bot or self._stop_polling_event.is_set():
                return
            if after_refresh and self._contact_refresh_timer is None:
                return
            if self._contact_refresh_timer:
                self._contact_refresh_timer.cancel()
            timer = threading.Timer(self.CONTACT_REFRESH_INTERVAL,
                                    self._refresh_contacts, args=(bot,))
            timer.name = "EWS contact refresh timer"
            timer.daemon = True
            self._contact_refresh_timer = timer
            timer.start()

    def _cancel_contact_refresh(self) -> None:
        """Cancel the scheduled contact refresh, if any."""
        with self._contact_refresh_lock:
            if self._contact_refresh_timer:
                self._contact_refresh_timer.cancel()
            self._contact_refresh_timer = None

    def _refresh_contacts(self, bot: wxpy.Bot) -> None:
        """Fetch the contact list and store the latest profile of every chat.

        Chat IDs are matched by profile when logging in again, so the stored
        profiles must follow the changes made during a long session. Runs
        on a timer and schedules the next run itself. Never raises: a failed
        refresh is only logged.
        """
        try:
            if bot is not self.bot or self._stop_polling_event.is_set():
                return
            if not bot.alive:
                self.logger.debug("Not logged in, contact refresh skipped.")
                return
            self.logger.debug("Refreshing contacts...")
            bot.core.get_contact(update=True, timeout=self.CONTACT_REFRESH_TIMEOUT)
            refreshed = 0
            for chat in bot.chats():
                # Looking up the ID of a chat stores its latest profile.
                if chat.puid:
                    refreshed += 1
            self.logger.debug("Refreshed %s contacts.", refreshed)
        except Exception:
            self.logger.exception("Failed to refresh contacts.")
        finally:
            self._schedule_contact_refresh(bot, after_refresh=True)

    @staticmethod
    def _login_time(bot: wxpy.Bot) -> Optional[float]:
        """When the session of the bot logged in, in seconds since the epoch.

        Taken from the login time saved with the session, which is kept
        across restarts. It is in milliseconds and grows by one at every
        poll, so it stays accurate to a few minutes. None if unknown.
        """
        login_info = getattr(getattr(bot, 'core', None), 'loginInfo', None)
        login_time = login_info.get('logintime') if isinstance(login_info, dict) else None
        if not isinstance(login_time, (int, float)):
            return None
        return login_time / 1000

    def _schedule_session_notice(self, bot: wxpy.Bot) -> None:
        """Schedule the notice that the session may end soon, replacing any earlier one.

        If that time has already passed, the notice is sent right away.
        """
        self._cancel_session_notice()
        login_time = self._login_time(bot)
        if login_time is None or self._stop_polling_event.is_set():
            return
        notice_time = login_time + self.SESSION_NOTICE_DAYS * 24 * 60 * 60
        timer = threading.Timer(max(0.0, notice_time - time.time()),
                                self._send_session_notice, args=(bot,))
        timer.name = "EWS session notice timer"
        timer.daemon = True
        self._session_notice_timer = timer
        timer.start()

    def _cancel_session_notice(self) -> None:
        """Cancel the scheduled session notice, if any."""
        if self._session_notice_timer:
            self._session_notice_timer.cancel()
        self._session_notice_timer = None

    def _send_session_notice(self, bot: wxpy.Bot) -> None:
        """Tell the user the session may end soon, while it is still in use."""
        if bot is not self.bot or self._stop_polling_event.is_set() or not bot.alive:
            return
        days = int((time.time() - cast(float, self._login_time(bot))) // (24 * 60 * 60))
        self._notify_master(self._(
            "You have been logged in to WeChat for {days} days. WeChat has usually "
            "ended sessions after {limit} days, so you may be logged out soon. To "
            "choose when, log out with the “force_log_out” command at a convenient "
            "time, and scan the QR code that follows."
        ).format(days=days, limit=self.SESSION_EXPIRY_DAYS))

    def exit_callback(self) -> None:
        """Log in again at once when a session ends."""
        if self._stop_polling_event.is_set():
            return
        bot = getattr(self, 'bot', None)
        # A live bot means the session which ended has been replaced already.
        if bot is None or bot.alive or not self._login_lock.acquire(blocking=False):
            return
        text = self._("WeChat server has logged you out. Scan the QR code to log in again.")
        login_time = self._login_time(bot)
        if login_time is not None:
            days, seconds = divmod(int(time.time() - login_time), 24 * 60 * 60)
            text += "\n" + self._("This session lasted {days} days and {hours} hours.").format(
                days=days, hours=seconds // 3600)
        self._notify_master(text)
        threading.Thread(target=self._relogin, name="EWS reauth thread", daemon=True).start()

    def poll(self) -> None:
        # The first login may still be waiting for its QR code to be scanned.
        while not self._logged_in.wait(1):
            if self._stop_polling_event.is_set():
                return
        self.bot.start()
        # Scheduled here for the first login, once the master channel is ready.
        self._schedule_session_notice(self.bot)
        self._stop_polling_event.wait()
        # while not self.stop_polling:
        #     if not self.bot.alive:
        #         self.done_reauth.wait()
        #         self.done_reauth.clear()
        self.logger.debug("%s (%s) gracefully stopped.",
                          self.channel_name, self.channel_id)

    def send_message(self, msg: Message) -> Message:
        """Send a message to WeChat.
        Supports text, image, sticker, and file.

        Args:
            msg (channel.Message): Message Object to be sent.

        Returns:
            This method returns nothing.

        Raises:
            EFBChatNotFound:
                Raised when a chat required is not found.

            EFBMessageTypeNotSupported:
                Raised when the message type sent is not supported by the
                channel.

            EFBOperationNotSupported:
                Raised when an message edit request is sent, but not
                supported by the channel.

            EFBMessageNotFound:
                Raised when an existing message indicated is not found.
                E.g.: The message to be edited, the message referred
                in the :attr:`msg.target <.Message.target>`
                attribute.

            EFBMessageError:
                Raised when other error occurred while sending or editing the
                message.
        """
        if msg.chat == self.user_auth_chat:
            raise EFBChatNotFound

        self._wait_for_reauth()

        chat: wxpy.Chat = self.chats.get_wxpy_chat_by_uid(msg.chat.uid)

        # List of "SentMessage" response for all messages sent
        r: List[wxpy.SentMessage] = []
        self.logger.info("[%s] Sending message to WeChat:\n"
                         "uid: %s\n"
                         "UserName: %s\n"
                         "NickName: %s\n"
                         "Type: %s\n"
                         "Text: %s",
                         msg.uid,
                         msg.chat.uid, chat.user_name, chat.name, msg.type, msg.text)

        try:
            chat.mark_as_read()
        except wxpy.ResponseError as e:
            self.logger.exception(
                "[%s] Error occurred while marking chat as read. (%s)", msg.uid, e)
        except requests.ConnectionError as e:
            if not self._is_dropped_connection(e):
                raise
            self.logger.exception(
                "[%s] Connection dropped while marking chat as read.", msg.uid)

        send_text_only = False
        self.logger.debug('[%s] Is edited: %s', msg.uid, msg.edit)
        if msg.edit and msg.uid:
            if self.flag('delete_on_edit'):
                msg_ids = json.loads(msg.uid)
                if msg.type in self.MEDIA_MSG_TYPES and not msg.edit_media:
                    # Treat message as text message to prevent resend of media
                    msg_ids = msg_ids[1:]
                    send_text_only = True
                failed = 0
                for i in msg_ids:
                    try:
                        ews_utils.message_id_to_dummy_message(i, self).recall()
                    except wxpy.ResponseError as e:
                        self.logger.error(
                            "[%s] Trying to recall message but failed: %s", msg.uid, e)
                        failed += 1
                if failed:
                    raise EFBMessageError(
                        self.ngettext('Failed to recall {failed} out of {total} message, edited message was not sent.',
                                      'Failed to recall {failed} out of {total} messages, edited message was not sent.',
                                      len(msg_ids)).format(
                            failed=failed,
                            total=len(msg_ids)
                        ))
                # Not caching message ID as message recall feedback is not needed in edit mode
            else:
                raise EFBOperationNotSupported()
        if send_text_only or msg.type in [MsgType.Text, MsgType.Link]:
            if isinstance(msg.target, Message):
                max_length = self.flag("max_quote_length")
                if max_length != 0:
                    qt_txt = msg.target.text or msg.target.type.name
                    if self.QUOTE_DIVIDER in qt_txt:
                        qt_txt = qt_txt.split(self.QUOTE_DIVIDER)[-1]
                    if max_length > 0:
                        if len(qt_txt) >= max_length:
                            tgt_text = qt_txt[:max_length]
                            tgt_text += "…"
                        else:
                            tgt_text = qt_txt
                    else:  # tgt_text < 0
                        tgt_text = qt_txt
                    if isinstance(chat, wxpy.Group) and not isinstance(msg.target.author, SelfChatMember):
                        tgt_alias = "@%s\u2005：" % msg.target.author.display_name
                    else:
                        tgt_alias = ""
                    msg.text = f"「{tgt_alias}{tgt_text}」\n{self.QUOTE_DIVIDER}\n{msg.text}"
            r.append(self._bot_send_msg(chat, msg.text))
            self.logger.debug(
                '[%s] Sent as a text message. %s', msg.uid, msg.text)
        elif msg.type in (MsgType.Image, MsgType.Sticker, MsgType.Animation):
            self.logger.info("[%s] Image/GIF/Sticker %s", msg.uid, msg.type)

            convert_to = None
            file: Optional[IO[bytes]] = msg.file
            assert file is not None

            if self.flag('send_stickers_and_gif_as_jpeg'):
                if msg.type == MsgType.Sticker or msg.mime == "image/gif":
                    convert_to = "image/jpeg"
            else:
                if msg.type == MsgType.Sticker:
                    convert_to = "image/gif"

            if convert_to == "image/gif":
                with NamedTemporaryFile(suffix=".gif") as f:
                    try:
                        img: Image.Image = Image.open(file)
                        try:
                            alpha = img.split()[3]
                            mask = Image.eval(
                                alpha, lambda a: 255 if a <= 128 else 0)
                        except IndexError:
                            mask = Image.eval(img.split()[0], lambda a: 0)
                        img = img.convert('RGB').convert(
                            'P', palette=Image.Palette.ADAPTIVE, colors=255)
                        img.paste(255, mask)
                        img.save(f, transparency=255)
                        msg.path = Path(f.name)
                        self.logger.debug(
                            '[%s] Image converted from %s to GIF', msg.uid, msg.mime)
                        file.close()
                        f.seek(0)
                        r.append(self._bot_send_image(chat, f.name, f))
                    finally:
                        if not file.closed:
                            file.close()
            elif convert_to == "image/jpeg":
                with NamedTemporaryFile(suffix=".jpg") as f:
                    try:
                        img = Image.open(file).convert('RGBA')
                        out = Image.new("RGBA", img.size, (255, 255, 255, 255))
                        out.paste(img, img)
                        out.convert('RGB').save(f)
                        msg.path = Path(f.name)
                        self.logger.debug(
                            '[%s] Image converted from %s to JPEG', msg.uid, msg.mime)
                        file.close()
                        if f.seek(0, 2) > self.MAX_FILE_SIZE:
                            raise EFBMessageError(
                                self._("Image size is too large. (IS02)"))
                        f.seek(0)
                        r.append(self._bot_send_image(chat, f.name, f))
                    finally:
                        if not file.closed:
                            file.close()
            else:
                if msg.mime == "image/gif" and file.seek(0, 2) > 1048576:
                    file = gif_conversion(file)
                try:
                    if file.seek(0, 2) > self.MAX_FILE_SIZE:
                        raise EFBMessageError(
                            self._("Image size is too large. (IS01)"))
                    file.seek(0)
                    self.logger.debug(
                        "[%s] Sending %s (image) to WeChat.", msg.uid, msg.path)
                    filename = msg.filename or (msg.path and msg.path.name)
                    assert filename
                    r.append(self._bot_send_image(chat, filename, file))
                finally:
                    if not file.closed:
                        file.close()
            if msg.text:
                r.append(self._bot_send_msg(chat, msg.text))
        elif msg.type in (MsgType.File, MsgType.Audio):
            self.logger.info("[%s] Sending %s to WeChat\nFileName: %s\nPath: %s\nFilename: %s",
                             msg.uid, msg.type, msg.text, msg.path, msg.filename)
            filename = msg.filename or (msg.path and msg.path.name)
            assert filename and msg.file
            # Check file size
            file_size = msg.file.seek(0, 2)
            msg.file.seek(0)
            if file_size > self.MAX_SEND_FILE_SIZE:
                raise EFBMessageError(
                    self._("File size exceeds 25MB limit. File size: {size:.2f}MB")
                    .format(size=file_size / (2 ** 20)))
            r.append(self._bot_send_file(chat, filename, file=msg.file))
            if msg.text:
                self._bot_send_msg(chat, msg.text)
            if not msg.file.closed:
                msg.file.close()
        elif msg.type == MsgType.Video:
            self.logger.info(
                "[%s] Sending video to WeChat\nFileName: %s\nPath: %s", msg.uid, msg.text, msg.path)
            filename = msg.filename or (msg.path and msg.path.name)
            assert filename and msg.file
            # Check file size
            file_size = msg.file.seek(0, 2)
            msg.file.seek(0)
            if file_size > self.MAX_SEND_FILE_SIZE:
                raise EFBMessageError(
                    self._("File size exceeds 25MB limit. File size: {size:.2f}MB")
                    .format(size=file_size / (2 ** 20)))
            r.append(self._bot_send_video(chat, filename, file=msg.file))
            if msg.text:
                r.append(self._bot_send_msg(chat, msg.text))
            if not msg.file.closed:
                msg.file.close()
        else:
            raise EFBMessageTypeNotSupported()

        msg.uid = ews_utils.generate_message_uid(r)
        self.logger.debug(
            'WeChat message is assigned with unique ID: %s', msg.uid)
        return msg

    def send_status(self, status: Status) -> None:
        if isinstance(status, MessageRemoval):
            if not isinstance(status.message.author, SelfChatMember):
                raise EFBOperationNotSupported(
                    self._('You can only recall your own messages.'))
            if status.message.uid:
                try:
                    msg_ids = json.loads(status.message.uid)
                except JSONDecodeError:
                    raise EFBMessageError(
                        self._("ID of the message to recall is invalid."))
            else:
                raise EFBMessageError(
                    self._("ID of the message to recall is not found."))
            failed = 0
            if any(len(i) == 1 for i in msg_ids):  # Message is not sent through EWS
                raise EFBOperationNotSupported(
                    self._("You may only recall messages sent via EWS.")
                )
            self._wait_for_reauth()
            for i in msg_ids:
                try:
                    ews_utils.message_id_to_dummy_message(i, self).recall()
                except wxpy.ResponseError:
                    failed += 1
            if failed:
                raise EFBMessageError(
                    self.ngettext(
                        'Failed to recall {failed} of {total} message.',
                        'Failed to recall {failed} of {total} messages.',
                        len(msg_ids)
                    ).format(failed=failed, total=len(msg_ids)))
            else:
                val = (status.message.uid, len(msg_ids))
                for i in msg_ids:
                    self.slave_message.recall_msg_id_conversion[str(
                        i[1])] = val
        else:
            raise EFBOperationNotSupported()

    def get_chat_picture(self, chat: Chat) -> BinaryIO:
        if not self._logged_in.is_set():
            raise EFBOperationNotSupported(self._not_logged_in_text())
        uid = chat.uid
        if uid in wxpy.Chat.SYSTEM_ACCOUNTS:
            wxpy_chat: wxpy.Chat = wxpy.Chat(
                wxpy.utils.wrap_user_name(uid), self.bot)
        else:
            wxpy_chat = wxpy.utils.ensure_one(self.bot.search(puid=uid))
        f: Optional[BinaryIO] = None
        try:
            f = cast(BinaryIO, tempfile.NamedTemporaryFile(suffix='.jpg'))
            # Without a path to save to, it is the picture itself.
            data = cast(bytes, wxpy_chat.get_avatar(None))
            if not data:
                raise EFBOperationNotSupported()
            f.write(data)
            f.seek(0)
            return f
        except (TypeError, ResponseError):
            if f is not None:
                f.close()
            raise EFBOperationNotSupported()

    # Additional features

    @extra(name=_("Show chat list"),
           desc=_("Show a list of chats from WeChat.\n"
                  "Usage:\n    {function_name} [-r]\n"
                  "    -r: Refresh list"))
    def get_chat_list(self, param: str = "") -> str:
        if not self._logged_in.is_set():
            return self._not_logged_in_text()
        refresh = False
        if param:
            if param == "-r":
                refresh = True
            else:
                return self._("Unknown parameter: {}.").format(param)
        l = self.bot.chats(refresh)

        msg = self._("Chat list:") + "\n"
        for i in l:
            alias = ews_utils.wechat_string_unescape(getattr(i, 'remark_name', '') or
                                                     getattr(i, 'display_name', ''))
            name = ews_utils.wechat_string_unescape(i.nick_name)
            display_name = "%s (%s)" % (
                alias, name) if alias and alias != name else name
            chat_type = "?"
            if isinstance(i, wxpy.MP):
                # TRANSLATORS: Acronym for MP accounts
                chat_type = self._('MP')
            elif isinstance(i, wxpy.Group):
                # TRANSLATORS: Acronym for groups
                chat_type = self._('Gr')
            elif isinstance(i, wxpy.User):
                # TRANSLATORS: Acronym for users/friends
                chat_type = self._('Fr')
            msg += "\n%s: [%s] %s" % (i.puid, chat_type, display_name)

        return msg

    @extra(name=_("Set alias"),
           desc=_("Set an alias (remark name) for friends. Not applicable to "
                  "groups and MPs.\n"
                  "Usage:\n"
                  "    {function_name} id [alias]\n"
                  "    id: Chat ID, available from \"Show chat list\".\n"
                  "    alias: Alias. Leave empty to delete alias."))
    def set_alias(self, r_param: str = "") -> str:
        if not self._logged_in.is_set():
            return self._not_logged_in_text()
        if r_param:
            param = r_param.split(maxsplit=1)
            if len(param) == 1:
                cid = param[0]
                alias = ""
            else:
                cid, alias = param
        else:
            return self.set_alias.desc  # pyrefly: ignore[missing-attribute]  # set by @extra

        chats = self.bot.search(puid=cid)

        if not chats:
            return self._("Chat {0} is not found.").format(cid)
        if len(chats) > 1:
            return self._("Nothing was changed: {0} chats share the ID {1}. "
                          "Please set the remark name in WeChat on your phone.").format(len(chats), cid)

        chat = chats[0]
        if not isinstance(chat, wxpy.Friend):
            return self._("Remark name is only applicable to friends.")

        try:
            chat.set_remark_name(alias)
        except wxpy.ResponseError as r:
            return self._("Error occurred while processing (SA01).") + "\n\n{}: {!r}".format(r.err_code, r.err_msg)

        if alias:
            return self._("\"{0}\" now has remark name \"{1}\".").format(chat.nick_name, alias)
        else:
            return self._("Remark name of \"{0}\" has been removed.").format(chat.nick_name)

    @extra(name=_("Log out"),
           desc=_("Log out from WeChat and try to log in again.\n"
                  "Usage: {function_name}"))
    def force_log_out(self, _: str = "") -> str:
        if not self._logged_in.is_set():
            return self._not_logged_in_text()
        self.bot.logout()
        self.exit_callback()
        return self._("Done.")

    def authenticate(self, qr_reload: str, first_start: bool = False) -> None:
        if not first_start:
            # Outgoing messages are held from the moment the QR code scan
            # is confirmed (see the QR code callbacks), not from here.
            self._relogin_in_progress = True
        try:
            qr_callback = getattr(self, qr_reload, self.master_qr_code)
            previous_bot = getattr(self, 'bot', None)
            if getattr(self, 'bot', None):  # if a bot exists
                self._cancel_contact_refresh()
                self._cancel_session_notice()
                self.bot.cleanup()
            with coordinator.mutex:
                self.bot: wxpy.Bot = wxpy.Bot(cache_path=str(efb_utils.get_data_path(self.channel_id) / "wxpy.pkl"),
                                              qr_callback=qr_callback,
                                              logout_callback=self.exit_callback,
                                              start_immediately=not first_start)
                self._retire_puid_map(previous_bot)
                self.bot.enable_puid(
                    efb_utils.get_data_path(self.channel_id) / "wxpy_puid.pkl",
                    self.flag('puid_logs')
                )
                self._schedule_contact_refresh(self.bot)
                if not first_start:
                    self._schedule_session_notice(self.bot)
                if hasattr(self, "slave_message"):
                    self.slave_message.bot = self.bot
                    self.slave_message.wechat_msg_register()
                self.done_reauth.set()
        finally:
            if not first_start:
                # However the re-login ended, never leave messages on hold.
                self._relogin_in_progress = False
                self.done_reauth.set()
        if not first_start:
            self._notify_master(
                self._("Switch complete, you can send and receive messages now."))

    def add_friend(self, username: Optional[str] = None, verify_information: str = "") -> str:
        if not username:
            return self._("Empty username (UE02).")
        try:
            self.bot.add_friend(
                user=username, verify_content=verify_information)
        except wxpy.ResponseError as r:
            return self._("Error occurred while processing (AF01).") + "\n\n{}: {!r}".format(r.err_code, r.err_msg)
        return self._("Request sent.")

    def accept_friend(self, username: Optional[str] = None, verify_information: str = "") -> str:
        if not username:
            return self._("Empty username (UE03).")
        try:
            self.bot.accept_friend(
                user=username, verify_content=verify_information)
        except wxpy.ResponseError as r:
            return self._("Error occurred while processing (AF02).") + "\n\n{}: {!r}".format(r.err_code, r.err_msg)
        return self._("Request accepted.")

    def get_chats(self) -> List[Chat]:
        """
        Get all chats available from WeChat
        """
        if not self._logged_in.is_set():
            return []
        return self.chats.get_chats()

    def get_chat(self, chat_uid: str) -> Chat:
        if not self._logged_in.is_set():
            raise EFBChatNotFound()
        chat = self.chats.search_chat(uid=chat_uid)
        if not chat:
            raise EFBChatNotFound()
        else:
            return chat

    @override
    def stop_polling(self) -> None:
        if self._stop_polling_event.is_set():
            self.done_reauth.set()
        # Set first: the session ending below must not start a new login.
        self._stop_polling_event.set()
        self._cancel_contact_refresh()
        self._cancel_session_notice()
        if self._logged_in.is_set():
            self.bot.cleanup()

    @staticmethod
    def _is_dropped_connection(error: requests.ConnectionError) -> bool:
        """
        Whether the connection was closed on us, e.g. a kept-alive connection
        the server had already given up. Timeouts do not count.
        """
        cause = error.args[0] if error.args else None
        return isinstance(cause, ProtocolError) and len(cause.args) > 1 \
            and isinstance(cause.args[1], ConnectionError)

    def _retry_if_dropped(self, send: Callable[[], wxpy.SentMessage],
                          file: Optional[IO[bytes]] = None  # noqa: UP045 (Python 3.6)
                          ) -> wxpy.SentMessage:
        """
        Call ``send``, and once more if the connection is dropped.
        ``file`` is the stream read by ``send``, rewound before the second attempt.
        """
        position = 0 if file is None else file.tell()
        try:
            return send()
        except requests.ConnectionError as e:
            if not self._is_dropped_connection(e):
                raise
            self.logger.warning("Connection dropped while sending, retrying once. (%s)", e)
            if file is not None:
                file.seek(position)
            return send()

    def _bot_send_msg(self, chat: wxpy.Chat, message: str) -> wxpy.SentMessage:
        try:
            return self._retry_if_dropped(lambda: chat.send_msg(message))
        except wxpy.ResponseError as e:
            e = self.substitute_known_error_reason(e)
            raise EFBMessageError(self._("Error from Web WeChat while sending message: [{code}] {message}")
                                  .format(code=e.err_code, message=e.err_msg))

    def _bot_send_file(self, chat: wxpy.Chat, filename: str, file: IO[bytes]) -> wxpy.SentMessage:
        try:
            return self._retry_if_dropped(lambda: chat.send_file(filename, file=file), file)
        except wxpy.ResponseError as e:
            e = self.substitute_known_error_reason(e)
            raise EFBMessageError(self._("Error from Web WeChat while sending file: [{code}] {message}")
                                  .format(code=e.err_code, message=e.err_msg))

    def _bot_send_image(self, chat: wxpy.Chat, filename: str, file: IO[bytes]) -> wxpy.SentMessage:
        try:
            return self._retry_if_dropped(lambda: chat.send_image(filename, file=file), file)
        except wxpy.ResponseError as e:
            e = self.substitute_known_error_reason(e)
            raise EFBMessageError(self._("Error from Web WeChat while sending image: [{code}] {message}")
                                  .format(code=e.err_code, message=e.err_msg))

    def _bot_send_video(self, chat: wxpy.Chat, filename: str, file: IO[bytes]) -> wxpy.SentMessage:
        try:
            return self._retry_if_dropped(lambda: chat.send_video(filename, file=file), file)
        except wxpy.ResponseError as e:
            e = self.substitute_known_error_reason(e)
            raise EFBMessageError(self._("Error from Web WeChat while sending video: [{code}] {message}")
                                  .format(code=e.err_code, message=e.err_msg))

    def substitute_known_error_reason(self, err: wxpy.ResponseError) -> wxpy.ResponseError:
        if not err.err_msg:
            issue_url = "https://ews.1a23.studio/issues/55"
            if err.err_code in (1101, 1102, 1103):
                err.err_msg = self._("Your Web WeChat session might be expired. "
                                     "Please try to log out with the “force_log_out” command, and log in again. "
                                     "If you believe that is not the case, please leave a comment at {issue_url} .").format(
                    issue_url=issue_url
                )
            elif err.err_code == 1204:
                err.err_msg = self._(
                    "You don’t have access to the chat that you are trying to send message to.")
            elif err.err_code == 1205:
                err.err_msg = self._("You might have sent your messages too fast. Please try to slow down "
                                     "and retry after a while.")
            elif err.err_code == 3:
                err.err_msg = self._("Your mobile WeChat client is offline for too long. Please ensure your mobile"
                                     "WeChat client is always online.")
            else:
                err.err_msg = self._("This is an unknown error from Web WeChat which we know nothing about why this "
                                     "is happening. If you have seen a pattern or if you happen to know the reason "
                                     "for this error code, please leave a comment at {issue_url} .").format(
                    issue_url=issue_url
                )
        return err

    @override
    def get_message_by_id(self, chat: Chat, msg_id: MessageID) -> Optional['Message']:
        raise EFBOperationNotSupported()
