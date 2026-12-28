"""Small retry and timeout helpers for exchange operations."""

import asyncio
import time
from typing import Callable, Any


def retry_sync(operation: Callable[..., Any], *args,
               attempts: int = 3, delay_seconds: float = 0.5,
               retry_exceptions: tuple = (Exception,),
               **kwargs) -> Any:
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            return operation(*args, **kwargs)
        except retry_exceptions as exc:
            last_error = exc
            if attempt >= attempts:
                break
            time.sleep(delay_seconds * attempt)
    raise last_error


async def retry_async(operation: Callable[..., Any], *args,
                      attempts: int = 3, delay_seconds: float = 0.5,
                      retry_exceptions: tuple = (Exception,),
                      **kwargs) -> Any:
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            return await operation(*args, **kwargs)
        except retry_exceptions as exc:
            last_error = exc
            if attempt >= attempts:
                break
            await asyncio.sleep(delay_seconds * attempt)
    raise last_error
