"""Conservative model-context preflight without a provider tokenizer."""
import math
import re
from dataclasses import dataclass

from .registry import json_bytes


LEXEME = re.compile(r"[A-Za-z0-9_]+|[^\sA-Za-z0-9_]", re.UNICODE)


def estimate_tokens(value):
    """Estimate JSON input tokens conservatively and deterministically.

    DeepSeek does not expose a local tokenizer for the deployment aliases used by
    this application. UTF-8 bytes/3 intentionally overestimates the observed
    English JSON prompts, while the lexical floor protects short-token text where
    a bytes-only ratio could undercount. This is an estimate, never billing data.
    """
    payload = value if isinstance(value, bytes) else json_bytes(value)
    text = payload.decode("utf-8", errors="strict")
    byte_estimate = math.ceil(len(payload) / 3)
    lexical_estimate = 0
    for token in LEXEME.findall(text):
        lexical_estimate += max(1, math.ceil(len(token.encode("utf-8")) / 4))
    return max(byte_estimate, lexical_estimate)


def provider_payload(*, messages, tools, tool_choice, configuration, output_tokens):
    choice = tool_choice if tool_choice in {"auto", "none", "required"} else {
        "type": "function", "function": {"name": tool_choice}}
    payload = {
        "model": configuration.model,
        "messages": messages,
        "tools": [{"type": "function", "function": definition} for definition in tools],
        "tool_choice": choice,
        "thinking": configuration.public()["thinking"],
        "response_format": {"type": "json_object"},
        "max_tokens": output_tokens,
        "stream": False,
    }
    if configuration.thinking:
        payload["reasoning_effort"] = configuration.reasoning_effort
    return payload


@dataclass(frozen=True)
class ContextAssessment:
    payload_bytes: int
    message_bytes: int
    estimated_input_tokens: int
    context_window_tokens: int
    reserved_output_tokens: int
    safety_margin_tokens: int
    available_input_tokens: int
    byte_limit: int
    fits: bool

    def audit(self):
        return {
            "estimation_method": "max(utf8_bytes_div_3,lexical_floor)",
            "payload_bytes": self.payload_bytes,
            "message_bytes": self.message_bytes,
            "estimated_input_tokens": self.estimated_input_tokens,
            "context_window_tokens": self.context_window_tokens,
            "reserved_output_tokens": self.reserved_output_tokens,
            "safety_margin_tokens": self.safety_margin_tokens,
            "available_input_tokens": self.available_input_tokens,
            "application_context_byte_limit": self.byte_limit,
            "fits": self.fits,
        }


def assess_context(*, messages, tools, tool_choice, configuration, limits):
    payload = provider_payload(messages=messages, tools=tools, tool_choice=tool_choice,
                               configuration=configuration, output_tokens=limits.output_tokens)
    encoded = json_bytes(payload)
    message_bytes = len(json_bytes(messages))
    estimated = estimate_tokens(encoded)
    window = configuration.context_window_tokens
    available = max(0, window - limits.output_tokens - limits.context_safety_tokens)
    return ContextAssessment(
        payload_bytes=len(encoded),
        message_bytes=message_bytes,
        estimated_input_tokens=estimated,
        context_window_tokens=window,
        reserved_output_tokens=limits.output_tokens,
        safety_margin_tokens=limits.context_safety_tokens,
        available_input_tokens=available,
        byte_limit=limits.context_bytes,
        # The application byte ceiling applies to the complete provider wire
        # request, not only its messages. Tool definitions and response-format
        # controls also consume transport/context space.
        fits=len(encoded) <= limits.context_bytes and estimated <= available,
    )
