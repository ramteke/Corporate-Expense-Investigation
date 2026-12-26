from __future__ import annotations

import json
import os
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


class ModelProvider(Protocol):
    provider_id: str

    def list_models(self) -> list[dict[str, str]]: ...

    def respond(self, model: str, text: str, instructions: str) -> str: ...


class ModelAccessError(RuntimeError):
    pass


class OllamaProvider:
    provider_id = "ollama"

    def __init__(self) -> None:
        self.base_url = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")

    def list_models(self) -> list[dict[str, str]]:
        result = _json_request("GET", f"{self.base_url}/api/tags", timeout_seconds=10)
        return [
            {"id": item.get("name", ""), "name": item.get("name", "")}
            for item in result.get("models", [])
            if item.get("name")
        ]

    def respond(self, model: str, text: str, instructions: str) -> str:
        messages = []
        if instructions:
            messages.append({"role": "system", "content": instructions})
        messages.append({"role": "user", "content": text})
        timeout_seconds = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "90"))
        result = _json_request("POST", f"{self.base_url}/api/chat", {"model": model, "stream": False, "messages": messages}, timeout_seconds=timeout_seconds)
        return str(result.get("message", {}).get("content", ""))


class ChatGPTPlanProvider:
    provider_id = "chatgpt-plan"

    def __init__(self) -> None:
        self.base_url = os.environ.get("CHATGPT_BRIDGE_URL", "http://127.0.0.1:8765").rstrip("/")
        self.bridge_token = os.environ.get("CHATGPT_BRIDGE_TOKEN", "")

    def session(self) -> dict[str, Any]:
        return self._request("GET", "/session")

    def sign_in(self) -> dict[str, Any]:
        return self._request("POST", "/session/sign-in", {})

    def sign_out(self) -> dict[str, Any]:
        return self._request("DELETE", "/session")

    def list_models(self) -> list[dict[str, str]]:
        result = self._request("GET", "/models", timeout_seconds=15)
        models = result.get("models", [])
        preferred = os.environ.get("CHATGPT_MODEL", "gpt-6-luna").lower()
        return sorted(models, key=lambda model: model.get("id", "").lower() != preferred)

    def respond(self, model: str, text: str, instructions: str) -> str:
        timeout_seconds = float(os.environ.get("CHATGPT_TIMEOUT_SECONDS", "60"))
        result = self._request("POST", "/responses", {"model": model, "input": text, "instructions": instructions}, timeout_seconds=timeout_seconds)
        return str(result.get("text", ""))

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None,
                 timeout_seconds: float = 10) -> dict[str, Any]:
        if not self.bridge_token:
            raise ModelAccessError("The local ChatGPT bridge token is not configured. Start the app with start-local.ps1.")
        return _json_request(method, self.base_url + path, body,
                             {"Authorization": f"Bearer {self.bridge_token}"}, timeout_seconds)


class ModelAccess:
    def __init__(self) -> None:
        self.active_provider = os.environ.get("MODEL_PROVIDER", "chatgpt-plan")
        self.providers: dict[str, ModelProvider] = {
            "ollama": OllamaProvider(),
            "chatgpt-plan": ChatGPTPlanProvider(),
        }

    def provider_ids(self) -> list[str]:
        return sorted(self.providers)

    def provider(self, provider_id: str | None = None) -> ModelProvider:
        name = provider_id or self.active_provider
        try:
            return self.providers[name]
        except KeyError as error:
            raise ModelAccessError(f"Unknown model provider: {name}") from error

    def list_models(self, provider_id: str | None = None) -> list[dict[str, str]]:
        return self.provider(provider_id).list_models()

    def respond(self, provider_id: str, model: str, text: str, instructions: str) -> str:
        return self.provider(provider_id).respond(model, text, instructions)

    def chatgpt(self) -> ChatGPTPlanProvider:
        provider = self.providers["chatgpt-plan"]
        assert isinstance(provider, ChatGPTPlanProvider)
        return provider


def _json_request(method: str, url: str, body: dict[str, Any] | None = None,
                  headers: dict[str, str] | None = None, timeout_seconds: float = 10) -> dict[str, Any]:
    request_headers = {"Accept": "application/json", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        # Do not include provider response bodies; they may contain user or account data.
        raise ModelAccessError(f"Model provider returned HTTP {error.code}.") from None
    except URLError:
        raise ModelAccessError("Could not connect to the selected model provider.") from None
