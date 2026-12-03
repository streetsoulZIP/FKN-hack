from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import random
import time
import urllib.error
import urllib.parse
import urllib.request

from core import BaselineError


DEFAULT_SERVER = "https://hack-contest.hse-hack-club.ru"
DEFAULT_ENDPOINT = f"{DEFAULT_SERVER}/v1/chat/completions"
DEFAULT_MODEL = "Qwen/Qwen3-Coder-Next"


@dataclass(frozen=True)
class ApiSettings:
    endpoint: str
    model: str
    api_key: str
    timeout_seconds: float = 50.0
    max_attempts: int = 2

    @classmethod
    def from_environment(cls, repository_root: Path) -> "ApiSettings":
        endpoint = os.environ.get("LLM_API_URL", DEFAULT_ENDPOINT).strip()
        model = os.environ.get("LLM_MODEL", DEFAULT_MODEL).strip()
        explicit_key = os.environ.get("LLM_API_KEY", "").strip()
        is_official = _same_origin(endpoint, DEFAULT_SERVER)

        if explicit_key:
            api_key = explicit_key
        elif is_official:
            api_key = os.environ.get("HACK_TOKEN", "").strip()
            token_file = repository_root / ".secrets" / "participant.token"
            if not api_key and token_file.is_file():
                api_key = token_file.read_text(encoding="utf-8").strip()
        else:
            api_key = ""

        if not endpoint or not model:
            raise BaselineError("LLM_API_URL and LLM_MODEL must not be empty")
        if not api_key:
            if is_official:
                raise BaselineError(
                    "Organizer API key not found. Run `python contest.py configure` "
                    "or set HACK_TOKEN."
                )
            raise BaselineError(
                "A custom LLM_API_URL requires an explicit LLM_API_KEY; the contest "
                "token is never sent to another host automatically."
            )
        return cls(
            endpoint=endpoint,
            model=model,
            api_key=api_key,
            timeout_seconds=float(os.environ.get("LLM_API_TIMEOUT", "50")),
            max_attempts=int(os.environ.get("LLM_API_ATTEMPTS", "2")),
        )

    def public_record(self) -> dict:
        parsed = urllib.parse.urlsplit(self.endpoint)
        return {
            "endpoint": urllib.parse.urlunsplit(
                (parsed.scheme, parsed.netloc, parsed.path, "", "")
            ),
            "model": self.model,
            "timeout_seconds": self.timeout_seconds,
            "max_attempts": self.max_attempts,
        }


@dataclass(frozen=True)
class Completion:
    content: str
    usage: dict
    request_id: str | None
    elapsed_seconds: float


def _same_origin(url: str, origin: str) -> bool:
    left = urllib.parse.urlsplit(url)
    right = urllib.parse.urlsplit(origin)
    return (left.scheme.lower(), left.netloc.lower()) == (
        right.scheme.lower(),
        right.netloc.lower(),
    )


def decode_completion(payload: dict, elapsed_seconds: float = 0.0) -> Completion:
    try:
        message = payload["choices"][0]["message"]
        content = message["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise BaselineError("LLM API response has no choices[0].message.content") from error
    if isinstance(content, list):
        content = "".join(
            item.get("text", "") for item in content if isinstance(item, dict)
        )
    if not isinstance(content, str) or not content.strip():
        raise BaselineError("LLM API returned an empty completion")
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    return Completion(
        content=content,
        usage=usage,
        request_id=payload.get("id") if isinstance(payload.get("id"), str) else None,
        elapsed_seconds=elapsed_seconds,
    )


class OpenAIChatClient:
    def __init__(self, settings: ApiSettings) -> None:
        self.settings = settings

    def complete(
        self,
        messages: list[dict[str, str]],
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> Completion:
        body = json.dumps(
            {
                "model": self.settings.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.settings.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        for attempt in range(1, self.settings.max_attempts + 1):
            request = urllib.request.Request(
                self.settings.endpoint, data=body, headers=headers, method="POST"
            )
            started = time.perf_counter()
            try:
                with urllib.request.urlopen(
                    request, timeout=self.settings.timeout_seconds
                ) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                return decode_completion(payload, time.perf_counter() - started)
            except urllib.error.HTTPError as error:
                detail = error.read(4096).decode("utf-8", errors="replace")
                retryable = error.code == 429 or 500 <= error.code < 600
                if not retryable or attempt == self.settings.max_attempts:
                    raise BaselineError(
                        f"LLM API returned HTTP {error.code}: {detail}"
                    ) from error
                retry_after = error.headers.get("Retry-After", "")
                delay = float(retry_after) if retry_after.isdigit() else 1.5 * attempt
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
                if attempt == self.settings.max_attempts:
                    raise BaselineError(f"LLM API request failed: {error}") from error
                delay = 1.5 * attempt
            time.sleep(min(delay + random.random() * 0.25, 10.0))

        raise AssertionError("unreachable")
