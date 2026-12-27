from functools import lru_cache
from django.conf import settings

class GeminiConfigurationError(RuntimeError):
    """Gemini integration configuration error."""

class GeminiClientError(RuntimeError):
    """Safe Gemini request failure."""

class OpenAIConfigurationError(RuntimeError):
    """OpenAI provider configuration or SDK error."""

def _config():
    key = getattr(settings, "GEMINI_API_KEY", "").strip()
    model = getattr(settings, "GEMINI_MODEL", "gemini-helium").strip()
    timeout = getattr(settings, "GEMINI_TIMEOUT_SECONDS", 30)
    if not key:
        raise GeminiConfigurationError("Gemini API key is not configured. Set GEMINI_API_KEY in the environment.")
    if not model or timeout <= 0:
        raise GeminiConfigurationError("Gemini model and positive timeout must be configured.")
    return key, model, int(timeout * 1000)

@lru_cache(maxsize=1)
def get_client():
    key, _model, timeout_ms = _config()
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise GeminiConfigurationError("Gemini SDK is unavailable. Install backend requirements.") from exc
    return genai.Client(
        api_key=key,
        http_options=types.HttpOptions(
            timeout=timeout_ms,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

@lru_cache(maxsize=1)
def get_openai_client():
    key = getattr(settings, "OPENAI_API_KEY", "").strip()
    model = getattr(settings, "OPENAI_MODEL", "").strip()
    timeout = getattr(settings, "OPENAI_TIMEOUT_SECONDS", 30)
    if not key:
        raise OpenAIConfigurationError("OpenAI API key is not configured.")
    if not model or timeout <= 0:
        raise OpenAIConfigurationError("OpenAI model and positive timeout must be configured.")
    try:
        from openai import OpenAI
    except ImportError:
        raise OpenAIConfigurationError("OpenAI SDK is unavailable. Install backend requirements.") from None
    return OpenAI(api_key=key, timeout=timeout, max_retries=0)

def generate_text(prompt: str) -> str:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Prompt must not be empty.")
    _key, model, _timeout_ms = _config()
    try:
        response = get_client().interactions.create(
            model=model,
            input=prompt,
            timeout=settings.GEMINI_TIMEOUT_SECONDS,
        )
    except GeminiConfigurationError:
        raise
    except Exception as exc:
        raise GeminiClientError("Gemini request failed. Check service availability and configuration.") from exc
    output = getattr(response, "output_text", None)
    if not isinstance(output, str) or not output.strip():
        raise GeminiClientError("Gemini returned an empty response.")
    return output.strip()
