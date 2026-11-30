"""Observe an already-submitted backup, restore or export until its deadline."""

import asyncio
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from weaviate import WeaviateAsyncClient

from weaviate_cli.errors import CLIError


async def wait_for_job(
    client: WeaviateAsyncClient,
    read_status: Callable[[], Awaitable[dict]],
    *,
    job: dict[str, Any],
    seconds: int,
) -> dict:
    """Bound connection, status reads and sleeps without cancelling the remote job."""
    last_status = None
    deadline = asyncio.timeout(seconds)
    try:
        async with deadline:
            await client.connect()
            while True:
                result = await read_status()
                last_status = result["status"]
                if last_status == "SUCCESS":
                    return result
                if last_status in {"FAILED", "CANCELED"}:
                    raise CLIError(
                        "JOB_UNSUCCESSFUL",
                        f"Job ended with status {last_status}.",
                        details={**job, **result},
                    )
                await asyncio.sleep(1)
    except TimeoutError:
        if not deadline.expired():
            raise
        raise CLIError(
            "WAIT_TIMEOUT",
            f"Did not observe completion of {job['operation']} '{job['id']}' on {job['backend']} within {seconds}s (last status: {last_status or 'unknown'}).",
            hint="Repeat the get command to check status. Do not resubmit the job.",
            details={**job, "last_status": last_status},
        ) from None
    finally:
        # A cleanup failure must not replace a timeout receipt or remote failure.
        primary_error = sys.exception()
        try:
            await client.close()
        except Exception as close_error:
            if primary_error is None:
                raise
            primary_error.add_note(
                f"Client cleanup also failed: {type(close_error).__name__}"
            )
