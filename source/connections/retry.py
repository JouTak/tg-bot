import time

from source.app_logging import logger

DEFAULT_RETRY_DELAYS = (2, 5, 10)


def retry_request(func, service: str, *args, retry_exceptions, delays=DEFAULT_RETRY_DELAYS, **kwargs):
    max_attempts = len(delays)

    for attempt in range(max_attempts + 1):
        try:
            result = func(*args, **kwargs)
            if attempt:
                logger.info(f"{service}: соединение восстановлено")
            return result
        except retry_exceptions as e:
            if attempt >= max_attempts:
                logger.warning(f"{service}: не удалось выполнить запрос после {attempt + 1} попыток: {e}")
                raise

            delay = delays[attempt]
            logger.warning(
                f"{service}: ошибка соединения ({attempt + 1}/{max_attempts}): {e}. "
                f"Повтор через {delay} секунд"
            )
            time.sleep(delay)
