import json
from email.message import Message
from unittest.mock import MagicMock, Mock

import pytest

from app import providers
from app.context import build_context
from app.generation import DraftGeneration
from app.providers import OpenAIProvider, ProviderError, TextDelta, TokenUsage
from app.venice import VeniceProvider


MESSAGES = [{"role": "user", "content": "Draft one sentence about a fictional harbor."}]


@pytest.fixture
def transport(monkeypatch):
    factory = Mock()
    response = MagicMock()
    factory.return_value.getresponse.return_value = response
    response.__enter__.return_value = response
    response.status = 200
    response.headers = Message()
    response.headers["Content-Type"] = "text/event-stream"
    response.getheader.side_effect = response.headers.get
    monkeypatch.setattr(providers, "HTTPSConnection", factory)
    monkeypatch.setattr(providers, "HTTPConnection", factory)
    monkeypatch.setenv("VENICE_API_KEY", "fictional-provider-key")
    return factory, response


def sse(*chunks):
    for chunk in chunks:
        yield b"data: " + json.dumps(chunk).encode("utf-8") + b"\r\n"
        yield b"\r\n"


def test_venice_catalog_uses_text_filter_and_preserves_catalog_metadata(transport):
    factory, response = transport
    entry = {"id": "fictional-model", "type": "text", "model_spec": {
        "availableContextTokens": 100_000, "offline": False, "privacy": "private",
        "capabilities": {"supportsReasoning": True}, "pricing": {"input": {"usd": 0.123}},
    }}
    response.read.return_value = json.dumps({"data": [entry, {"id": "manual-model"}]}).encode()

    first, second = VeniceProvider().list_models()

    assert first.id == "fictional-model"
    assert first.context_capacity == 100_000
    assert first.offline is False
    assert first.metadata == entry
    assert second.context_capacity is None and second.offline is None
    factory.assert_called_once_with("api.venice.ai", None, timeout=180)
    factory.return_value.request.assert_called_once_with(
        "GET", "/api/v1/models?type=text", body=None,
        headers={"Accept": "application/json", "Authorization": "Bearer fictional-provider-key"},
    )
    factory.return_value.close.assert_called_once_with()


def test_missing_credentials_do_not_open_connection(transport, monkeypatch):
    factory, _ = transport
    monkeypatch.delenv("VENICE_API_KEY")
    with pytest.raises(ProviderError, match="valid API key"):
        VeniceProvider().list_models()
    factory.assert_not_called()


def test_invalid_catalog_is_reported_without_echoing_invalid_data(transport):
    factory, response = transport
    response.read.return_value = b'{"data":[{"id":0,"private":"fixture-only-details"}]}'
    with pytest.raises(ProviderError, match="invalid model catalog") as error:
        VeniceProvider().list_models()
    assert "fixture-only-details" not in str(error.value)
    factory.return_value.close.assert_called_once_with()


def test_generic_loopback_requires_no_key_if_configured_and_does_not_use_venice_fields(transport):
    factory, response = transport
    response.read.return_value = b'{"data":[{"id":"local-model"}]}'
    provider = OpenAIProvider("http://127.0.0.1:9000/v1/", api_key_env=None, request_usage=False)

    assert provider.list_models()[0].id == "local-model"
    preview = provider.prepare_completion("local-model", MESSAGES, 42)
    assert preview.url == "http://127.0.0.1:9000/v1/chat/completions"
    assert preview.payload() == {
        "model": "local-model", "messages": MESSAGES, "max_completion_tokens": 42, "stream": True,
    }
    factory.assert_called_once_with("127.0.0.1", 9000, timeout=180)
    factory.return_value.request.assert_called_once_with(
        "GET", "/v1/models", body=None, headers={"Accept": "application/json"},
    )


@pytest.mark.parametrize("url", ["http://example.invalid/v1", "https://user:secret@example.invalid/v1",
                                 "https://example.invalid/v1?token=secret"])
def test_rejects_unsafe_provider_urls(url):
    with pytest.raises(ProviderError) as error:
        OpenAIProvider(url, api_key_env="FICTIONAL_KEY")
    assert "secret" not in str(error.value)


def test_venice_options_are_copied_and_system_prompt_cannot_be_enabled(transport):
    factory, _ = transport
    options = {"strip_thinking_response": True}
    provider = VeniceProvider(venice_parameters=options)
    options["strip_thinking_response"] = False
    preview = provider.prepare_completion("fictional-model", MESSAGES, 128)
    assert preview.payload()["venice_parameters"] == {
        "include_venice_system_prompt": False, "strip_thinking_response": True,
    }
    with pytest.raises(ProviderError, match="as false"):
        VeniceProvider(venice_parameters={"include_venice_system_prompt": True})
    with pytest.raises(ProviderError, match="feature suffix"):
        provider.prepare_completion("fictional-model:include_venice_system_prompt=true", MESSAGES, 128)
    with pytest.raises(ProviderError, match="does not support"):
        VeniceProvider(venice_parameters={"enable_web_search": True})
    factory.assert_not_called()


def test_a_preview_cannot_be_sent_to_a_different_provider(transport):
    factory, _ = transport
    preview = VeniceProvider().prepare_completion("fictional-model", MESSAGES, 128)
    other = OpenAIProvider("https://other.invalid/v1", api_key_env="OTHER_PROVIDER_KEY")
    with pytest.raises(ProviderError, match="different provider endpoint"):
        list(other.stream_completion(preview))
    factory.assert_not_called()


def test_stream_sends_exact_workspace_preview_and_reports_models_and_usage(workspace, transport):
    factory, response = transport
    response.headers["X-Request-Id"] = "request-123"
    response.headers["X-Inference-Request-Id"] = "inference-456"
    response.__iter__.return_value = [
        b": heartbeat\n", b"\n",
        b'data: {"model":"fictional-resolved","choices":[\n',
        b'data: {"index":0,"delta":{"role":"assistant","reasoning_content":"private thinking"}}]}\n', b"\n",
        *sse(
            {"choices": [{"index": 0, "delta": {"content": "Olá "}}]},
            {"choices": [{"index": 0, "delta": {"content": "harbor."}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {
                "prompt_tokens": 1700, "completion_tokens": 85, "total_tokens": 1785,
                "prompt_tokens_details": {"cached_tokens": 1633, "cache_creation_input_tokens": 12,
                                          "cache_write_tokens": 12, "cache_creation_5m_input_tokens": 12},
                "completion_tokens_details": {"reasoning_tokens": 7},
            }},
        ),
        b"data: [DONE]\n", b"\n",
    ]
    provider = VeniceProvider()
    context = build_context(workspace, "lantern", model="fictional-alias")
    preview = provider.prepare_completion(**context["request_preview"])
    display_copy = preview.payload()
    display_copy["venice_parameters"]["include_venice_system_prompt"] = True
    factory.assert_not_called()

    stream = provider.stream_completion(preview)
    assert next(stream) == TextDelta("Olá ")
    response.__exit__.assert_not_called()
    delta, result = list(stream)

    assert delta == TextDelta("harbor.")
    assert result.status == "completed"
    assert (result.requested_model, result.resolved_model, result.finish_reason) == (
        "fictional-alias", "fictional-resolved", "stop",
    )
    assert (result.request_id, result.inference_request_id) == ("request-123", "inference-456")
    assert result.usage == TokenUsage(1700, 85, 1785, 1633, 12, 12, None, 7)
    assert result.error is None
    assert preview.payload()["messages"] == context["request_preview"]["messages"]
    assert preview.payload()["venice_parameters"] == {"include_venice_system_prompt": False}
    assert preview.payload()["stream_options"] == {"include_usage": True}
    factory.return_value.request.assert_called_once_with(
        "POST", "/api/v1/chat/completions", body=preview.body,
        headers={"Accept": "text/event-stream", "Authorization": "Bearer fictional-provider-key",
                 "Content-Type": "application/json"},
    )
    factory.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("finish,status", [("stop", "completed"), ("length", "incomplete"),
                                           (None, "incomplete")])
def test_clean_end_without_usage_keeps_missing_usage_unknown(transport, finish, status):
    _, response = transport
    response.__iter__.return_value = list(sse({"choices": [{"delta": {"content": "The harbor"},
                                                          "finish_reason": finish}]}))
    provider = VeniceProvider()
    delta, result = list(provider.stream_completion(provider.prepare_completion("fictional-model", MESSAGES, 10)))
    assert delta == TextDelta("The harbor")
    assert result.status == status
    assert result.finish_reason == finish
    assert result.usage is None
    assert (result.error is None) == (finish is not None)


def test_explicit_zero_and_cache_write_alias_preserve_provider_usage(transport):
    _, response = transport
    response.__iter__.return_value = list(sse(
        {"choices": [{"delta": {"content": "A line."}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 22}}},
    ))
    provider = VeniceProvider()
    _, result = list(provider.stream_completion(provider.prepare_completion("fictional-model", MESSAGES, 40)))
    assert result.usage == TokenUsage(cache_read_tokens=0, cache_write_tokens=22)


def test_draft_run_calls_catalog_then_sends_preview_and_redacts_metadata(workspace, transport):
    factory, response = transport
    response.read.return_value = json.dumps({"data": [
        {"id": "fictional-model", "model_spec": {"availableContextTokens": 32000}},
    ]}).encode("utf-8")
    response.__iter__.return_value = list(sse({
        "model": "fictional-provider-key",
        "choices": [{"delta": {"content": "A line."}, "finish_reason": "fictional-provider-key"}],
    }))
    service = DraftGeneration(workspace, VeniceProvider())
    preview = service.prepare("lantern", model="fictional-model")
    result = service.run(preview["approval_id"])

    catalog_call, stream_call = factory.return_value.request.call_args_list
    assert catalog_call.args == ("GET", "/api/v1/models?type=text")
    assert stream_call.args == ("POST", "/api/v1/chat/completions")
    assert json.loads(stream_call.kwargs["body"]) == preview["request_preview"]
    assert result["status"] == "incomplete"
    assert result["resolved_model"] is None
    assert result["finish_reason"] is None
    directory = workspace / "runs" / result["run_id"]
    assert all(b"fictional-provider-key" not in path.read_bytes() for path in directory.iterdir())


@pytest.mark.parametrize("failure", ["disconnect", "event", "payload"])
def test_interrupted_stream_keeps_partial_text_and_sanitizes_diagnostics(transport, failure):
    factory, response = transport

    def broken_stream():
        yield from sse({"choices": [{"delta": {"content": "The harbor"}}]})
        if failure == "disconnect":
            raise ConnectionResetError("unsafe prompt diagnostic with fictional-provider-key")
        if failure == "event":
            yield b"event: error\n"
        yield from sse({"error": {"message": "unsafe prompt diagnostic with fictional-provider-key"}})

    response.__iter__.side_effect = broken_stream
    provider = VeniceProvider()
    delta, result = list(provider.stream_completion(provider.prepare_completion("fictional-model", MESSAGES, 10)))
    assert delta == TextDelta("The harbor")
    assert result.status == "incomplete"
    assert isinstance(result.error, ProviderError)
    assert "fictional-provider-key" not in str(result.error)
    assert "unsafe prompt diagnostic" not in str(result.error)
    factory.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("http_status", [302, 401, 402, 429])
def test_http_failure_is_reported_without_retry_redirect_or_raw_body(transport, http_status):
    factory, response = transport
    response.status = http_status
    response.headers["Location"] = "https://different.invalid/chat/completions"
    response.headers["X-Request-Id"] = "request-789"
    response.headers["X-Inference-Request-Id"] = "fictional-provider-key"
    provider = VeniceProvider()
    [result] = list(provider.stream_completion(provider.prepare_completion("fictional-model", MESSAGES, 10)))
    assert result.status == "failed"
    assert result.request_id == "request-789"
    assert result.inference_request_id is None
    assert result.error.http_status == http_status
    factory.return_value.request.assert_called_once()
    factory.return_value.close.assert_called_once_with()
    response.read.assert_not_called()


@pytest.mark.parametrize("header,expected", [("30", "30"), ("Wed, 21 Oct 2015 07:28:00 GMT", "Wed, 21 Oct 2015 07:28:00 GMT"),
                                          ("fictional-provider-key", None), ("invalid time", None)])
def test_rate_limit_carries_safe_retry_after_without_retrying(transport, header, expected):
    factory, response = transport
    response.status = 429
    response.headers["Retry-After"] = header

    with pytest.raises(ProviderError) as error:
        VeniceProvider().list_models()

    assert error.value.retry_after == expected
    assert error.value.http_status == 429
    factory.return_value.request.assert_called_once()


def test_closing_a_partial_stream_closes_connection(transport):
    factory, response = transport
    response.__iter__.return_value = list(sse({"choices": [{"delta": {"content": "First word"}}]}))
    provider = VeniceProvider()
    stream = provider.stream_completion(provider.prepare_completion("fictional-model", MESSAGES, 10))
    assert next(stream) == TextDelta("First word")
    stream.close()
    factory.return_value.close.assert_called_once_with()
