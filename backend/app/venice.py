"""Venice's text catalog and chat request options."""

import os
from collections.abc import Mapping
from math import isfinite

from .providers import ModelInfo, OpenAIProvider, ProviderError

VENICE_BASE_URL = "https://api.venice.ai/api/v1"
_SYSTEM_PROMPT = "include_venice_system_prompt"


class VeniceProvider(OpenAIProvider):
    _models_path = "/models?type=text"

    def __init__(
        self, *, venice_parameters: Mapping[str, bool] | None = None, timeout: float = 180,
        environment: Mapping[str, str] = os.environ,
    ) -> None:
        super().__init__(VENICE_BASE_URL, api_key_env="VENICE_API_KEY", timeout=timeout, environment=environment)
        parameters = dict(venice_parameters or {})
        if parameters.get(_SYSTEM_PROMPT, False) is not False:
            raise ProviderError("Novela sends include_venice_system_prompt as false for Venice.")
        if any(name not in {_SYSTEM_PROMPT, "strip_thinking_response"} for name in parameters):
            raise ProviderError("This Novela milestone does not support the requested Venice option.")
        if any(type(value) is not bool for value in parameters.values()):
            raise ProviderError("Supported Venice options must have Boolean values.")
        self._parameters = {**parameters, _SYSTEM_PROMPT: False}

    def _completion_extensions(self, model: str) -> dict:
        if ":" in model:
            raise ProviderError("Choose a Venice model ID without a feature suffix. Use previewed request options.")
        return {"venice_parameters": self._parameters}

    def _catalog_entry(self, entry: dict) -> ModelInfo:
        spec = entry.get("model_spec")
        spec = spec if isinstance(spec, dict) else {}
        capacity = spec.get("availableContextTokens")
        offline = spec.get("offline")
        prices = spec.get("pricing")
        prices = prices if isinstance(prices, dict) else {}
        rates = {}
        for key in ("input", "output", "cache_input", "cache_write", "cache_write_1h"):
            currency = prices.get(key)
            usd = currency.get("usd") if isinstance(currency, dict) else None
            if type(usd) in (int, float) and 0 <= usd <= 1e12 and isfinite(usd):
                rates[key] = float(usd)
        return ModelInfo(
            id=entry["id"],
            context_capacity=capacity if type(capacity) is int and capacity > 0 else None,
            offline=offline if isinstance(offline, bool) else None,
            metadata=entry,
            pricing_usd_per_million=rates if {'input', 'output'} <= rates.keys() else None,
        )
