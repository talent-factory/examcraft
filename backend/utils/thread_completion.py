"""Run blocking database work in a thread, also when the request is cancelled."""

import asyncio
import logging
from typing import Any, Callable, Optional, TypeVar

import anyio
from fastapi.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

T = TypeVar("T")


async def run_to_completion(
    func: Callable[..., T],
    *args: Any,
    undo: Optional[Callable[[T], object]] = None,
    **kwargs: Any,
) -> T:
    """``run_in_threadpool`` that never leaves its thread behind.

    A cancelled task does not stop the thread: it would go on using the
    caller's session, and its result would be lost. So a cancellation is
    raised only once the thread is done. If ``func`` had succeeded by then,
    ``undo`` gets its result first.
    """
    work = asyncio.ensure_future(run_in_threadpool(func, *args, **kwargs))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        # The scope holds back anyio's repeated cancellation, the loop a
        # further ``task.cancel()``.
        with anyio.CancelScope(shield=True):
            while not work.done():
                try:
                    await asyncio.wait({work})
                except asyncio.CancelledError:
                    pass
        if work.cancelled():
            raise
        error = work.exception()
        if error is not None:
            logger.warning("Cancelled request also failed: %r", error)
        elif undo is not None:
            try:
                undo(work.result())
            except Exception:
                logger.error("Undo after a cancelled request failed", exc_info=True)
        raise
