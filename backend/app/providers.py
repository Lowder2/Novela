"""Read-only catalog discovery and streaming transport for OpenAI-compatible providers."""

import base64
import json
import os
import re
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.utils import format_datetime, parsedate_to_datetime
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from typing import Literal
from urllib.parse import urlsplit


class ProviderError(Exception):
    """A diagnostic that can be shown without exposing credentials or request bodies."""

    def __init__(self, message: str, *, http_status: int | None = None,
                 request_id: str | None = None, inference_request_id: str | None = None,
                 retry_after: str | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.request_id = request_id
        self.inference_request_id = inference_request_id
        self.retry_after = retry_after


@dataclass(frozen=True)
class ModelInfo:
    id: str
    context_capacity: int | None = None
    offline: bool | None = None
    metadata: dict = field(default_factory=dict, repr=False)
    pricing_usd_per_million: dict[str, float] | None = None


def _capabilities(model: ModelInfo | None) -> dict:
    spec = model.metadata.get("model_spec") if model else None
    capabilities = spec.get("capabilities") if isinstance(spec, dict) else None
    return capabilities if isinstance(capabilities, dict) else {}


def supports_response_schema(model: ModelInfo | None) -> bool:
    return _capabilities(model).get("supportsResponseSchema") is True


def reasoning_effort_options(model: ModelInfo | None) -> list[str]:
    capabilities = _capabilities(model)
    options = capabilities.get("reasoningEffortOptions")
    if capabilities.get("supportsReasoningEffort") is False or not isinstance(options, list):
        return []
    return list(dict.fromkeys(option for option in options if isinstance(option, str) and option.strip()))


def vision_image_limit(model: ModelInfo | None) -> int:
    capabilities = _capabilities(model)
    if capabilities.get("supportsVision") is not True:
        return 0
    multiple = capabilities.get("supportsMultipleImages")
    maximum = capabilities.get("maxImages")
    if multiple is False:
        return 1
    if type(maximum) is int and maximum > 0:
        return maximum
    return 2 if multiple is True else 1


@dataclass(frozen=True)
class ImageInput:
    mime: Literal["image/png", "image/jpeg", "image/webp"]
    data: bytes = field(repr=False)


def _strict_schema(schema: dict) -> dict:
    """Send a portable strict shape; the result models enforce all local bounds."""
    result = {key: schema[key] for key in ("type", "enum", "$ref", "additionalProperties") if key in schema}
    for key in ("properties", "$defs"):
        if key in schema:
            result[key] = {name: _strict_schema(child) for name, child in schema[key].items()}
    if "properties" in result:
        result["required"] = list(result["properties"])
    if "items" in schema:
        result["items"] = _strict_schema(schema["items"])
    if "anyOf" in schema:
        result["anyOf"] = [_strict_schema(option) for option in schema["anyOf"]]
    return result


@dataclass(frozen=True)
class PreparedCompletion:
    url: str
    requested_model: str
    body: bytes = field(repr=False)

    def payload(self) -> dict:
        """Return the exact JSON fields from the immutable bytes that will be sent."""
        return json.loads(self.body)


@dataclass(frozen=True)
class TokenUsage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cache_write_5m_tokens: int | None = None
    cache_write_1h_tokens: int | None = None
    reasoning_tokens: int | None = None
    image_tokens: int | None = None


@dataclass(frozen=True)
class TextDelta:
    text: str = field(repr=False)


@dataclass(frozen=True)
class CompletionResult:
    status: Literal["completed", "incomplete", "failed"]
    requested_model: str
    resolved_model: str | None
    finish_reason: str | None
    usage: TokenUsage | None
    request_id: str | None
    inference_request_id: str | None
    error: ProviderError | None = None


_STATUS_ERRORS = {
    400: "The provider rejected the request. Check the model and its supported parameters.",
    401: "The provider rejected the API credentials.",
    402: "The provider reported a funding or spending limit issue.",
    403: "The provider denied access to this request.",
    404: "The provider could not find the model or endpoint.",
    429: "The provider rate-limited the request.",
}


def _json_object(body: bytes) -> dict:
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        raise ProviderError("The provider returned invalid JSON.") from None
    if not isinstance(value, dict):
        raise ProviderError("The provider returned an unexpected JSON structure.")
    return value


def _token_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _usage(data: dict) -> TokenUsage:
    prompt = data.get("prompt_tokens_details")
    prompt = prompt if isinstance(prompt, dict) else {}
    completion = data.get("completion_tokens_details")
    completion = completion if isinstance(completion, dict) else {}
    cache_write = _token_count(prompt.get("cache_creation_input_tokens"))
    if cache_write is None:
        cache_write = _token_count(prompt.get("cache_write_tokens"))
    return TokenUsage(
        prompt_tokens=_token_count(data.get("prompt_tokens")),
        completion_tokens=_token_count(data.get("completion_tokens")),
        total_tokens=_token_count(data.get("total_tokens")),
        cache_read_tokens=_token_count(prompt.get("cached_tokens")),
        cache_write_tokens=cache_write,
        cache_write_5m_tokens=_token_count(prompt.get("cache_creation_5m_input_tokens")),
        cache_write_1h_tokens=_token_count(prompt.get("cache_creation_1h_input_tokens")),
        reasoning_tokens=_token_count(completion.get("reasoning_tokens")),
        image_tokens=_token_count(prompt.get("image_tokens")),
    )


def _sse_events(lines: Iterable[bytes]) -> Iterator[tuple[bytes, bytes]]:
    event = b""
    data: list[bytes] = []
    for raw_line in lines:
        line = raw_line.rstrip(b"\r\n")
        if not line:
            if data:
                yield event, b"\n".join(data)
            event = b""
            data.clear()
            continue
        name, _, value = line.partition(b":")
        if name == b"event":
            event = value.removeprefix(b" ")
        elif name == b"data":
            data.append(value.removeprefix(b" "))
    if data:
        yield event, b"\n".join(data)


def is_bearer_token(value: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value) is not None


class OpenAIProvider:
    """Prepare requests offline and make network calls only through explicit methods."""

    _models_path = "/models"

    def __init__(
        self, base_url: str, *, api_key_env: str | None, timeout: float = 180,
        request_usage: bool = True, manual_model: ModelInfo | None = None,
        completion_token_field: Literal["max_tokens", "max_completion_tokens"] = "max_completion_tokens",
        environment: Mapping[str, str] = os.environ,
    ) -> None:
        try:
            url = urlsplit(base_url)
            hostname, port = url.hostname, url.port
        except ValueError:
            raise ProviderError("The provider base URL is invalid.") from None
        if (not hostname or url.username is not None or "?" in base_url or "#" in base_url or
                any(char.isspace() for char in base_url)):
            raise ProviderError("Use a provider base URL without credentials, a query, or a fragment.")
        if url.scheme != "https" and not (url.scheme == "http" and hostname in {"127.0.0.1", "::1", "localhost"}):
            raise ProviderError("Use HTTPS for remote providers. HTTP is available for loopback endpoints.")

        self._base_url = base_url.rstrip("/")
        self._host = hostname
        self._port = port
        self._base_path = url.path.rstrip("/")
        self._connection_type = HTTPSConnection if url.scheme == "https" else HTTPConnection
        self._api_key_env = api_key_env
        self._environment = environment
        self._timeout = timeout
        self._request_usage = request_usage
        self._manual_model = manual_model
        self._completion_token_field = completion_token_field

    @property
    def base_url(self) -> str:
        return self._base_url

    def prepare_completion(
        self, model: str | None, messages: Sequence[Mapping[str, str]], max_completion_tokens: int | None = None,
        *, response_schema: dict | None = None,
    ) -> PreparedCompletion:
        if not isinstance(model, str) or not model or any(char.isspace() for char in model):
            raise ProviderError("Select a model ID without whitespace before preparing a provider request.")
        if max_completion_tokens is not None and (type(max_completion_tokens) is not int or max_completion_tokens < 1):
            raise ProviderError("The completion token budget must be a positive integer.")
        if not messages or any(
            not isinstance(message, Mapping)
            or set(message) != {"role", "content"}
            or message["role"] not in ("system", "user", "assistant")
            or not isinstance(message["content"], str)
            for message in messages
        ):
            raise ProviderError("A completion needs text messages with a system, user, or assistant role.")

        payload = {
            "model": model,
            "messages": [dict(message) for message in messages],
            **({self._completion_token_field: max_completion_tokens} if max_completion_tokens is not None else {}),
            "stream": True,
            **self._completion_extensions(model),
        }
        if response_schema is not None:
            payload["response_format"] = {"type": "json_schema", "json_schema": {
                "name": response_schema["title"], "strict": True, "schema": _strict_schema(response_schema),
            }}
        if self._request_usage:
            payload["stream_options"] = {"include_usage": True}
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            raise ProviderError("The provider request contains text or settings that cannot be encoded.") from None
        return PreparedCompletion(self._base_url + "/chat/completions", model, body)

    def prepare_image_analysis(
        self, model: ModelInfo, instruction: str, user_text: str, images: Sequence[ImageInput],
        max_completion_tokens: int | None = None, *, response_schema: dict | None = None,
        reasoning_effort: str | None = None,
    ) -> PreparedCompletion:
        if reasoning_effort is not None and reasoning_effort not in reasoning_effort_options(model):
            raise ProviderError("The catalog does not confirm this reasoning effort for the selected model.")
        if not 1 <= len(images) <= vision_image_limit(model):
            raise ProviderError("The catalog does not confirm vision support for this image count.")
        prepared = self.prepare_completion(model.id, [
            {"role": "system", "content": instruction}, {"role": "user", "content": user_text},
        ], max_completion_tokens, response_schema=response_schema)
        parts = [{"type": "text", "text": user_text}]
        prefixes = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff", "image/webp": b"RIFF"}
        for image in images:
            if (not isinstance(image, ImageInput) or image.mime not in prefixes
                    or not isinstance(image.data, bytes) or not image.data.startswith(prefixes[image.mime])
                    or image.mime == "image/webp" and image.data[8:12] != b"WEBP"):
                raise ProviderError("Only validated local PNG, JPEG, and WebP inputs are supported.")
            encoded = base64.b64encode(image.data).decode("ascii")
            parts.append({"type": "image_url", "image_url": {"url": f"data:{image.mime};base64,{encoded}"}})
        payload = prepared.payload()
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort
        payload["messages"][1]["content"] = parts
        return PreparedCompletion(prepared.url, prepared.requested_model,
                                  json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8"))

    def _completion_extensions(self, model: str) -> dict:
        return {}

    def _catalog_entry(self, entry: dict) -> ModelInfo:
        return ModelInfo(id=entry["id"], metadata=entry)

    def list_models(self) -> list[ModelInfo]:
        if self._manual_model is not None:
            return [self._manual_model]
        with self._request("GET", self._models_path, accept="application/json") as (response, _):
            catalog = _json_object(response.read())
        entries = catalog.get("data")
        if not isinstance(entries, list) or any(
            not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"].strip()
            for entry in entries
        ):
            raise ProviderError("The provider returned an invalid model catalog.")
        return [self._catalog_entry(entry) for entry in entries]

    def stream_completion(self, request: PreparedCompletion) -> Generator[TextDelta | CompletionResult, None, None]:
        if request.url != self._base_url + "/chat/completions":
            raise ProviderError("This request was prepared for a different provider endpoint.")

        resolved_model = finish_reason = request_id = inference_request_id = key = None
        usage = None
        error = None
        emitted_text = False
        saw_done = False
        try:
            with self._request("POST", "/chat/completions", accept="text/event-stream",
                               body=request.body) as (response, key):
                request_id = _diagnostic_id(response.getheader("X-Request-Id"), key)
                inference_request_id = _diagnostic_id(response.getheader("X-Inference-Request-Id"), key)
                if response.headers.get_content_type() != "text/event-stream":
                    raise ProviderError("The provider returned an unexpected format for a streaming request.")
                for event, data in _sse_events(response):
                    if event == b"error":
                        raise ProviderError("The provider reported an error during streaming.")
                    if data.strip() == b"[DONE]":
                        saw_done = True
                        break
                    if not data.strip():
                        continue
                    chunk = _json_object(data)
                    if chunk.get("error") is not None:
                        raise ProviderError("The provider reported an error during streaming.")
                    model = chunk.get("model")
                    if isinstance(model, str) and model:
                        if resolved_model is not None and resolved_model != model:
                            raise ProviderError("The provider reported conflicting model IDs during streaming.")
                        resolved_model = model
                    if isinstance(chunk.get("usage"), dict):
                        usage = _usage(chunk["usage"])
                    choice = _first_choice(chunk)
                    if choice is None:
                        continue
                    reason = choice.get("finish_reason")
                    if isinstance(reason, str) and reason:
                        finish_reason = reason
                    delta = choice.get("delta")
                    if isinstance(delta, dict):
                        content = delta.get("content")
                        if isinstance(content, str) and content:
                            emitted_text = True
                            yield TextDelta(content)

                if not saw_done and finish_reason is None:
                    raise ProviderError("The stream ended before the provider reported completion.")
                if not emitted_text and finish_reason not in {"length", "content_filter"}:
                    raise ProviderError("The provider completed without returning text.")
        except ProviderError as exc:
            error = exc
            request_id = request_id or exc.request_id
            inference_request_id = inference_request_id or exc.inference_request_id

        if error is not None:
            status = "incomplete" if emitted_text else "failed"
        else:
            status = "completed" if finish_reason in {None, "stop"} else "incomplete"
        if key and resolved_model and key in resolved_model:
            resolved_model = None
        if key and finish_reason and key in finish_reason:
            finish_reason = None
        yield CompletionResult(status, request.requested_model, resolved_model, finish_reason, usage,
                               request_id, inference_request_id, error)

    @contextmanager
    def _request(self, method: str, path: str, *, accept: str,
                 body: bytes | None = None) -> Iterator[tuple[HTTPResponse, str | None]]:
        key = None
        headers = {"Accept": accept}
        if self._api_key_env is not None:
            key = self._environment.get(self._api_key_env, "").strip()
            if not is_bearer_token(key):
                raise ProviderError("Set the configured provider environment variable to a valid API key.")
            headers["Authorization"] = f"Bearer {key}"
        if body is not None:
            headers["Content-Type"] = "application/json"

        connection = self._connection_type(self._host, self._port, timeout=self._timeout)
        try:
            connection.request(method, self._base_path + path, body=body, headers=headers)
            with connection.getresponse() as response:
                if response.status != 200:
                    message = _STATUS_ERRORS.get(response.status, "The provider returned an unexpected HTTP status.")
                    raise ProviderError(
                        f"{message} (HTTP {response.status})", http_status=response.status,
                        request_id=_diagnostic_id(response.getheader("X-Request-Id"), key),
                        inference_request_id=_diagnostic_id(response.getheader("X-Inference-Request-Id"), key),
                        retry_after=_retry_after(response.getheader("Retry-After"), key),
                    )
                yield response, key
        except TimeoutError:
            raise ProviderError("The provider connection timed out.") from None
        except (OSError, HTTPException, UnicodeError):
            raise ProviderError("The provider connection failed before a complete response arrived.") from None
        finally:
            connection.close()


def _first_choice(chunk: dict) -> dict | None:
    choices = chunk.get("choices", [])
    if not isinstance(choices, list) or any(not isinstance(choice, dict) for choice in choices):
        raise ProviderError("The provider returned invalid streaming choices.")
    return next((choice for choice in choices if choice.get("index", 0) == 0), None)


def _diagnostic_id(value: str | None, key: str | None) -> str | None:
    if value and (key is None or key not in value) and re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value):
        return value
    return None


def _retry_after(value: str | None, key: str | None) -> str | None:
    if not value or (key is not None and key in value):
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,12}", value):
        return value
    try:
        return format_datetime(parsedate_to_datetime(value), usegmt=True)
    except (ValueError, OverflowError):
        return None
