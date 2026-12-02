import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.engines import OpenAIEngine
from backend.main import create_app
from conftest import details, new_session, prompt, read_turn, relay_path, setup


def sse(*deltas, finish="stop"):
    lines = ["data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}) for delta in deltas]
    lines += ["data: " + json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}), "data: [DONE]"]
    return "\n\n".join(lines) + "\n\n"


async def collect(engine, invoke, history=None, context=None, text="check order"):
    return "".join([token async for token in engine.stream(text, history or [{"role": "user", "content": text}], context if context is not None else {}, invoke)])


async def test_streamed_content_preserves_token_spaces(settings):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=sse({"content": "Hello"}, {"content": " there!"})))
    async with httpx.AsyncClient(transport=transport) as client:
        result = await collect(OpenAIEngine(settings, client), None)
    assert result == "Hello there!"


async def test_fragmented_tool_calls_are_assembled_and_results_returned_to_llm(settings):
    requests = []
    invoked = []

    def handler(request):
        body = json.loads(request.content); requests.append(body)
        assert body["stream"] is True and len(body["tools"]) == 5
        if len(requests) == 1:
            return httpx.Response(200, text=sse(
                {"tool_calls": [{"index": 0, "id": "call_42", "type": "function", "function": {"name": "order_status", "arguments": '{"order_'}}]},
                {"tool_calls": [{"index": 0, "function": {"arguments": 'id":"ORD-1042"}'}}]}, finish="tool_calls"))
        assert body["messages"][-2]["tool_calls"][0]["id"] == "call_42"
        assert body["messages"][-1]["tool_call_id"] == "call_42"
        return httpx.Response(200, text=sse({"content": "It is in transit."}))

    async def invoke(name, args):
        invoked.append((name, args))
        return {"ok": True, "status": "in_transit"}

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        answer = await collect(OpenAIEngine(settings, client), invoke)
    assert invoked == [("order_status", {"order_id": "ORD-1042"})]
    assert answer == "It is in transit."
    assert len(requests) == 2


async def test_invalid_json_tool_arguments_never_execute(settings):
    requests = []

    def handler(request):
        body = json.loads(request.content); requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, text=sse({"tool_calls": [{"index": 0, "id": "bad", "function": {"name": "order_status", "arguments": "{bad"}}]}, finish="tool_calls"))
        assert "Malformed tool arguments" in body["messages"][-1]["content"]
        return httpx.Response(200, text=sse({"content": "Please repeat your order ID."}))

    async def invoke(*args):
        pytest.fail("Malformed tools must not execute")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert "repeat" in await collect(OpenAIEngine(settings, client), invoke)


async def test_provider_http_failure_and_truncated_stream_are_raised(settings):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(401))) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await collect(OpenAIEngine(settings, client), None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text='data: {"choices":[]}\n\n'))) as client:
        with pytest.raises(RuntimeError, match="prematurely"):
            await collect(OpenAIEngine(settings, client), None)


async def test_tool_loop_is_bounded(settings):
    count = 0
    response = sse({"tool_calls": [{"index": 0, "id": "id", "function": {"name": "order_status", "arguments": '{"order_id":"ORD-1042"}'}}]}, finish="tool_calls")

    async def invoke(name, args):
        nonlocal count
        count += 1
        return {"ok": True}

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=response))) as client:
        assert "action limit" in await collect(OpenAIEngine(settings, client), invoke)
    assert count == 4


class MutationEngine:
    """A provider cannot bypass confirmation even if it ignores its system prompt."""
    async def stream(self, text, history, context, invoke):
        result = await invoke("triage_refund", {"order_id": "ORD-1008", "reason": "damaged item"})
        yield json.dumps(result)


def test_server_confirmation_gate_is_independent_of_model_behavior(settings):
    app = create_app(settings, MutationEngine())
    with TestClient(app) as client:
        session = new_session(client)
        with client.websocket_connect(relay_path(session)) as ws:
            setup(ws, session); read_turn(ws)
            assert "confirmation_required" in prompt(ws, "refund it now")
            assert details(client, session)["actions"] == []
            prompt(ws, "yes")
            assert details(client, session)["actions"][0]["result"]["status"] == "pending_review"


class SlowBytes(httpx.AsyncByteStream):
    def __init__(self):
        self.closed = False
    async def __aiter__(self):
        yield b'data: {"choices":[{"delta":{"content":"First "}}]}\n\n'
        await asyncio.sleep(30)
    async def aclose(self):
        self.closed = True


async def test_cancellation_closes_streaming_provider_connection(settings):
    stream = SlowBytes()
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=stream))) as client:
        generator = OpenAIEngine(settings, client).stream("hello", [], {}, None)
        assert await anext(generator) == "First "
        task = asyncio.create_task(anext(generator))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream.closed
