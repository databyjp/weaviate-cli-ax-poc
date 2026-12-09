"""Observe an already-submitted backup, restore or export until its deadline."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypedDict, TypeVar

from weaviate import WeaviateAsyncClient

from weaviate_cli.errors import CLIError
from weaviate_cli.version import check_connected_server_version

_CLOSE_TIMEOUT_SECONDS = 1


class JobStatus(TypedDict):
    status: str


_JobStatusT = TypeVar("_JobStatusT", bound=JobStatus)


async def wait_for_job(
    client: WeaviateAsyncClient,
    read_status: Callable[[], Awaitable[_JobStatusT]],
    *,
    job: dict[str, str | None],
    seconds: int,
    on_warning: Callable[[str], None],
) -> _JobStatusT:
    """Poll for up to `seconds`, then allow one extra second to close the client.

    Cleanup failures warn without replacing the observed result or polling error.
    """
    last_status = None
    deadline = asyncio.timeout(seconds)
    try:
        async with deadline:
            await client.connect()
            if warning := check_connected_server_version(client):
                on_warning(warning)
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
        try:
            async with asyncio.timeout(_CLOSE_TIMEOUT_SECONDS):
                await client.close()
        except Exception:
            on_warning("Could not close the Weaviate client.")
