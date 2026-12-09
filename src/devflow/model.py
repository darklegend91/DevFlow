import os
import re

GROQ_URL = "https://api.groq.com/openai/v1"
MODELS = {"groq": "openai/gpt-oss-20b", "openai": "gpt-4.1-mini"}
KEYS = {"groq": "GROQ_API_KEY", "openai": "OPENAI_API_KEY"}


def available_providers() -> list[str]:
    return [provider for provider, variable in KEYS.items() if os.getenv(variable)]


def default_provider() -> str:
    configured = os.getenv("DEVFLOW_MODEL", "").partition("/")[0]
    available = available_providers()
    return configured if configured in available else next(iter(available), "openai")


def model_options(provider: str | None = None) -> dict:
    selected = provider or default_provider()
    if selected not in MODELS:
        raise ValueError("Select Groq or OpenAI.")
    key = os.getenv(KEYS[selected])
    if not key:
        raise ValueError(f"Configure {KEYS[selected]} to use {selected}.")
    configured_provider, _, configured_model = os.getenv("DEVFLOW_MODEL", "").partition("/")
    model = configured_model if selected == configured_provider else MODELS[selected]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,119}", model):
        raise ValueError("The configured model ID is invalid.")
    # Groq exposes the same chat-completions API. Fix its URL rather than accepting
    # a user-generated destination or forwarding the OpenAI key.
    options = {"model": "openai/" + model, "api_key": key, "timeout": 25, "max_retries": 0}
    if selected == "groq":
        options["base_url"] = GROQ_URL
    else:
        options["base_url"] = "https://api.openai.com/v1"
    return options


def draft_failure_message(provider: str, error: Exception) -> str:
    """Describe a provider failure without exposing request or response data."""
    label = "Groq" if provider == "groq" else "OpenAI"
    seen = set()
    current: BaseException | None = error
    errors = {
        400: "rejected the review request. Check the selected model and review input.",
        401: "rejected the API key. Update the provider key in .env and restart Streamlit.",
        402: "could not bill the request. Check your provider account.",
        403: "denied access to the selected model. Check the API key's model permissions.",
        404: "could not find the selected model. Check DEVFLOW_MODEL.",
        429: "reached a rate or quota limit. Wait before retrying the draft.",
    }
    while current and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        code = getattr(current, "code", None)
        if code == "json_validate_failed":
            return f"{label} returned an invalid review format. Retry the AI draft."
        if isinstance(status, int):
            if status in errors:
                return f"{label} {errors[status]}"
            if status >= 500:
                return f"{label} reported a service error (HTTP {status}). Retry the AI draft."
        if isinstance(current, TimeoutError) or type(current).__name__ == "APITimeoutError":
            return f"The {label} review request timed out. Retry the AI draft."
        if type(current).__name__ == "APIConnectionError":
            return f"Could not reach {label}. Check your connection and retry the AI draft."
        current = current.__cause__ or current.__context__
    return f"The CrewAI draft failed ({type(error).__name__}). The evidence is still available."
