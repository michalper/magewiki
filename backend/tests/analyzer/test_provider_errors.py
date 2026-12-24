import litellm
import pytest

from app.analyzer.provider_errors import explain_provider_error

_ARGS = {"message": "Incorrect API key provided: sk-secret", "llm_provider": "openai", "model": "m"}


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (litellm.AuthenticationError(**_ARGS), "The AI provider needs a correct API key"),
        (litellm.InternalServerError(**_ARGS | {"message": "Missing credentials. sk-secret"}), "a correct API key"),
        (litellm.NotFoundError(**_ARGS), "Check the model name"),
        (litellm.BadRequestError(**_ARGS), "Check the model name"),
        (litellm.RateLimitError(**_ARGS), "no credit left"),
        (litellm.APIConnectionError(**_ARGS), "didn't answer"),
        (litellm.Timeout(**_ARGS), "didn't answer"),
    ],
)
def test_says_what_to_do_without_the_providers_own_text(exc, expected):
    message = explain_provider_error(exc, "AI")
    assert expected in message
    assert "sk-secret" not in message


def test_other_errors_are_not_explained():
    assert explain_provider_error(RuntimeError("boom"), "AI") is None
