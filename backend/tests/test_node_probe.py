import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from app.comfy.client import ComfyUIClient
from app.services.node_service import probe_error_message


def test_probe_uses_short_timeout_and_preserves_other_request_timeout():
    async def run():
        client = ComfyUIClient(1, "http://node:8188")
        original_timeout = client._http.timeout
        client._http.get = AsyncMock(return_value=httpx.Response(
            200, json={"system": {}}, request=httpx.Request("GET", "http://node:8188/system_stats")
        ))
        try:
            assert await client.probe() == {"system": {}}
            client._http.get.assert_awaited_once_with("/system_stats", timeout=5.0)
            assert client._http.timeout == original_timeout
        finally:
            await client.aclose()
    asyncio.run(run())


@pytest.mark.parametrize("error", [httpx.ConnectTimeout(""), httpx.ReadTimeout(""), TimeoutError()])
def test_empty_timeout_has_actionable_message(error):
    assert "超时" in probe_error_message(error)


def test_empty_connection_error_has_actionable_message():
    assert "无法连接" in probe_error_message(httpx.ConnectError(""))
