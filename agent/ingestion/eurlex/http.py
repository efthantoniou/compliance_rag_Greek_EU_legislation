import time
from collections.abc import Callable

import httpx

RETRY_STATUSES = {429, 500, 502, 503, 504}
RETRIES = 4


def request(
    client: httpx.Client,
    method: str,
    url: str,
    on_retry: Callable[[int], None] | None = None,
    **kwargs,
) -> httpx.Response:
    """Send a request, retrying rate limits, server errors and dropped
    connections with exponential backoff. The final response is returned
    whatever its status; callers decide what a 404 means. `on_retry` hears
    the status of every answer that is retried."""
    for attempt in range(RETRIES):
        last = attempt == RETRIES - 1
        try:
            response = client.request(method, url, **kwargs)
        except httpx.TransportError:
            if last:
                raise
        else:
            if response.status_code not in RETRY_STATUSES or last:
                return response
            if on_retry:
                on_retry(response.status_code)
        time.sleep(2**attempt)
    raise AssertionError("unreachable")
