import openai


def explain_provider_error(exc: Exception, service: str) -> str | None:
    """What a user can do about a failed call to an AI provider, None if `exc` is
    something else. LiteLLM's exceptions are subclasses of these. The provider's own
    text stays in the log: it can quote part of the key."""
    if not isinstance(exc, openai.APIError):
        return None
    # Without any OpenAI key LiteLLM raises an InternalServerError that says this.
    if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)) or "Missing credentials" in str(exc):
        return f"The {service} provider needs a correct API key. Set it on the Settings page or in .env."
    if isinstance(exc, (openai.NotFoundError, openai.BadRequestError)):
        return (
            f"The {service} provider rejected the request. Check the model name on the Settings page or in .env. "
            "A very long conversation can cause it too."
        )
    if isinstance(exc, openai.RateLimitError):
        return f"The {service} provider refused the request: too many requests, or no credit left."
    return f"The {service} provider didn't answer. Try again later, or check its address on the Settings page."
