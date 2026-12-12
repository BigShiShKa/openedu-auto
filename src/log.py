import logging
import re
import sys
from types import TracebackType

from src import config


class RedactingFormatter(logging.Formatter):
    """Redact configured secrets and credential headers, including exception text."""

    sensitive_header = re.compile(r'''(?i)(\b(?:authorization|cookie|set-cookie|password|api[-_]?key)\b['"]?\s*[:=]\s*['"]?)([^'"\r\n}]+)''')

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for key, value in config.config.items():
            if any(part in key.lower() for part in ('key', 'password', 'token', 'cookie')) and isinstance(value, str) and value:
                text = text.replace(value, '[REDACTED]')
        return self.sensitive_header.sub(r'\1[REDACTED]', text)


def handle_exception(exc_type: type[BaseException], exception: BaseException, tb: TracebackType | None):
    if isinstance(exception, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exception, tb)
        logging.debug("Keyboard interrupt")
        return
    logging.critical("Unhandled exception", exc_info=(exc_type, exception, tb))


def setup_logging():
    logging.getLogger().setLevel(logging.DEBUG)

    simple_formatter = RedactingFormatter(fmt="{levelname}: {message}", style='{')
    named_formatter = RedactingFormatter(fmt="{levelname} ({name}): {message}", style='{')
    for name in ('openai', 'httpx', 'httpcore', 'urllib3'):
        logging.getLogger(name).setLevel(logging.WARNING)

    console_handler = logging.StreamHandler(stream=sys.stdout)
    console_handler.setLevel(logging.WARNING)
    console_handler.setFormatter(simple_formatter)

    file_handler = logging.FileHandler(filename="userdata/last.log", mode='w', encoding='utf-8')
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(named_formatter)

    logging.getLogger().addHandler(console_handler)
    logging.getLogger().addHandler(file_handler)

    sys.excepthook = handle_exception
