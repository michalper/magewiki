from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import RuntimeLlmConfig

_OLLAMA_PREFIXES = ("ollama/", "ollama_chat/")


@dataclass
class ResolvedModel:
    model: str
    api_key: str | None
    api_base: str | None


def _resolve_api_base(override: str | None, model: str) -> str | None:
    """BYOK override first, falling back to the configured Ollama base URL when
    the model is routed to Ollama, else None. Shared by resolve_llm_config and
    resolve_embedding_config below, which otherwise duplicate this exact rule.
    """
    return override or (settings.ollama_base_url if model.startswith(_OLLAMA_PREFIXES) else None) or None


# Sent instead of a key. Without any key LiteLLM falls back to the provider's one
# from the environment.
_NO_KEY = "no-key-configured"


def _resolve_api_key(key: str | None, base_override: str | None) -> str | None:
    """The .env key goes only to the provider's own address, never to one set
    through PATCH /settings/llm: whoever can reach the API could otherwise have
    the key sent to a server of theirs."""
    return key or (_NO_KEY if base_override else None)


async def resolve_llm_config(session: AsyncSession) -> ResolvedModel:
    row = await session.get(RuntimeLlmConfig, 1)
    model = (row.llm_model if row else None) or settings.llm_model
    api_base = _resolve_api_base(row.llm_api_base if row else None, model)
    api_key = _resolve_api_key(row.llm_api_key, row.llm_api_base) if row else None
    return ResolvedModel(model=model, api_key=api_key, api_base=api_base)


async def resolve_synthesis_llm_config(session: AsyncSession) -> ResolvedModel:
    """Same provider credentials as resolve_llm_config (same BYOK key/base) — only
    the model name differs, when settings.synthesis_model opts into a stronger model
    for the module-synthesis step specifically. See config.py's synthesis_model.
    """
    base = await resolve_llm_config(session)
    return ResolvedModel(model=settings.synthesis_model or base.model, api_key=base.api_key, api_base=base.api_base)


async def resolve_embedding_config(session: AsyncSession) -> ResolvedModel:
    row = await session.get(RuntimeLlmConfig, 1)
    model = (row.embedding_model if row else None) or settings.embedding_model
    api_base = _resolve_api_base(row.embedding_api_base if row else None, model)
    api_key = _resolve_api_key(row.embedding_api_key, row.embedding_api_base) if row else None
    return ResolvedModel(model=model, api_key=api_key, api_base=api_base)
