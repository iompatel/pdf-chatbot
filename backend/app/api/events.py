from __future__ import annotations

import asyncio
import json
import queue
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from app.api.deps import get_current_user
from app.models import User
from app.services.events import event_bus

router = APIRouter(prefix="/events", tags=["events"])

_HEARTBEAT_SECONDS = 15.0
_POLL_INTERVAL_SECONDS = 0.25


@router.get("/stream")
async def stream_events(
    request: Request,
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Authenticated SSE stream pushing user-scoped live invalidation events."""
    user_id = user.id
    sub_queue = event_bus.subscribe(user_id)
    if sub_queue is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Too many live event connections. Please retry shortly.",
            headers={"Retry-After": "5"},
        )

    async def generator() -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        last_ping = loop.time()
        try:
            hello = json.dumps({"type": "connected", "user_id": user_id}, separators=(",", ":"))
            yield f"event: connected\ndata: {hello}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                drained = False
                for _ in range(16):
                    try:
                        item = sub_queue.get_nowait()
                    except queue.Empty:
                        break
                    drained = True
                    yield item.to_sse()
                now = loop.time()
                if drained:
                    last_ping = now
                elif now - last_ping >= _HEARTBEAT_SECONDS:
                    last_ping = now
                    yield ": ping\n\n"
                await asyncio.sleep(_POLL_INTERVAL_SECONDS)
        finally:
            event_bus.unsubscribe(user_id, sub_queue)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
