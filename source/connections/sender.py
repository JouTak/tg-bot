import time
from collections import deque, defaultdict

import requests
from telebot.apihelper import ApiException
from telebot.types import InputRichMessage

from source.connections.bot_factory import bot
from source.app_logging import logger


def _fmt_duration(seconds: float) -> str:
    if seconds < 1: return f"{int(round(seconds * 1000))} ms"
    if seconds < 60: return f"{seconds:.2f} s"
    m, s = divmod(int(round(seconds)), 60)
    return f"{m}m {s}s"

def retry_forever(func, service: str, *args, **kwargs):
    attempts = 0

    while True:
        try:
            result = func(*args, **kwargs)
            if attempts:
                logger.info(f"{service}: соединение восстановлено")

            return result

        except (requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as e:
            attempts += 1
            if attempts <= 5:
                delay = 2 ** attempts
            elif attempts < 10:
                delay = 60
            else:
                delay = 300

            logger.warning(
                f"{service}: ошибка соединения ({attempts}): {e}. "
                f"Повтор через {delay} секунд"
            )
            time.sleep(delay)

class TokenBucket:
    def __init__(self, max_calls: int, period: float):
        self.max_calls = max_calls
        self.period = period
        self.calls = deque()

    def wait(self):
        now = time.time()
        while self.calls and self.calls[0] <= now - self.period:
            self.calls.popleft()
        if len(self.calls) >= self.max_calls:
            sleep_time = self.period - (now - self.calls[0])
            if sleep_time > 0:
                logger.debug(f"Пауза {_fmt_duration(sleep_time)} (лимит {self.max_calls}/{int(self.period)}s)")
                time.sleep(sleep_time)
        self.calls.append(time.time())


_global = TokenBucket(max_calls=30, period=1.0)  # ~30/s суммарно
_per_chat = defaultdict(lambda: TokenBucket(max_calls=1, period=1.0))  # ~1/s в чат


def _rich(text: str) -> InputRichMessage:
    return InputRichMessage(markdown=text.strip() or "")

def send_message_limited(chat_id: int, text: str, **kwargs):
    _global.wait()
    _per_chat[chat_id].wait()
    kwargs.pop("parse_mode", None)

    try:
        return retry_forever(
            bot.send_rich_message,
            "TELEGRAM",
            chat_id=chat_id,
            rich_message=_rich(text),
            **kwargs,
        )
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
        logger.warning(
            f"Не смог отправить сообщение в chat_id={chat_id}: сеть недоступна "
            f"({'таймаут' if isinstance(e, requests.exceptions.Timeout) else 'нет соединения'})."
        )
        return None
    except ApiException as e:
        logger.warning(
            f"Ошибка Telegram API при отправке в chat_id={chat_id}: {e}"
        )
        return None


def edit_message_limited(chat_id: int, message_id: int, text: str, **kwargs):
    _global.wait()
    _per_chat[chat_id].wait()

    kwargs.pop("parse_mode", None)

    try:
        return retry_forever(
            bot.edit_message_text,
            "TELEGRAM",
            chat_id=chat_id,
            message_id=message_id,
            rich_message=_rich(text),
            **kwargs,
        )
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
        logger.warning(
            f"Не смог изменить сообщение в chat_id={chat_id}: сеть недоступна "
            f"({'таймаут' if isinstance(e, requests.exceptions.Timeout) else 'нет соединения'})."
        )
        return None
    except ApiException as e:
        logger.warning(
            f"Ошибка Telegram API при изменении сообщения в chat_id={chat_id}: {e}"
        )
        return None