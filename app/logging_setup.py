"""Configure structured JSON logs without request or response bodies."""

import logging

from pythonjsonlogger.json import JsonFormatter

from app.observability.request_context import request_id_context


class RequestIdFilter(logging.Filter):
    """Attach the current request ID to each log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_context.get()
        return True


def configure_logging(level: str) -> None:
    """Add structured console logging without removing host or test handlers."""
    root_logger = logging.getLogger()
    root_logger.setLevel(level.upper())
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    has_json_handler = any(
        getattr(handler, "_gateway_json_handler", False) for handler in root_logger.handlers
    )
    if not has_json_handler:
        handler = logging.StreamHandler()
        handler.addFilter(RequestIdFilter())
        handler.setFormatter(
            JsonFormatter(
                "%(asctime)s %(levelname)s %(name)s %(message)s %(request_id)s"
            )
        )
        handler._gateway_json_handler = True
        root_logger.addHandler(handler)
