"""Resolves the latest stable Magento release and its exact dependency
snapshot from Magento's public GitHub repo — not Packagist. Magento's own
packages (magento/framework, magento/module-*, magento/product-community-
edition) are not on public Packagist at all (confirmed empirically: a direct
request 404s); they're distributed only through Magento's private, auth-gated
repo.magento.com Composer repository. That auth is only needed to *install*
packages, though — the public GitHub mirror of the source exposes
composer.json/composer.lock at every release tag with no authentication
needed, which is enough to answer "what does release X require." See
CLAUDE.md's Phase 13 decision note.
"""
import re
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import PackagistCache
from app.scanner.packagist_cache import get_cached, set_cached

_HEADERS = {"User-Agent": "magewiki-ai (https://github.com/michalper/magewiki)"}
# Not /releases/latest: Magento doesn't mark its alphas and betas as pre-releases on
# GitHub, so that returned 2.4.10-alpha1 while 2.4.9 was the newest stable release.
_RELEASES_URL = "https://api.github.com/repos/magento/magento2/releases?per_page=100"
_STABLE_TAG_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:-p(\d+))?")
_RAW_FILE_URL_TEMPLATE = "https://raw.githubusercontent.com/magento/magento2/{tag}/{filename}"


def _headers() -> dict[str, str]:
    """Unauthenticated api.github.com calls are capped at 60 req/hour vs.
    5000/hour authenticated -- a real ceiling for a store with ~300 core
    Magento modules checking upgrade compatibility on a cold cache. Sent to
    raw.githubusercontent.com too for simplicity (harmless there even though
    that CDN isn't where the real rate-limit pressure is). Empty
    settings.github_token (the default) means unauthenticated, same
    "empty = feature off" convention as every other optional secret here.
    """
    if settings.github_token:
        return {**_HEADERS, "Authorization": f"Bearer {settings.github_token}"}
    return _HEADERS


class GitHubUnavailableError(Exception):
    """GitHub gave no usable answer and no earlier one is stored. Not the same as
    "no such release", and callers must not present it as "no problems"."""


async def _get_json(session: AsyncSession, cache_key: str, url: str) -> Any:
    """The answer from GitHub, None on a 404, or an expired cached answer (in the
    cached form) when GitHub doesn't respond: day-old data beats none, same as
    fetch_many_with_cache."""
    try:
        async with httpx.AsyncClient(timeout=10.0, headers=_headers()) as client:
            response = await client.get(url)
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError) as exc:  # ValueError: not JSON, e.g. a proxy's error page
        expired = await session.get(PackagistCache, cache_key)
        if expired is None:
            raise GitHubUnavailableError(url) from exc
        return expired.response_json


async def resolve_latest_release(session: AsyncSession) -> str | None:
    """The tag_name of the highest stable release (2.4.9, 2.4.8-p5, never an alpha
    or beta). By version, not by date: patches for older lines come out later."""
    cache_key = "magento-github:latest-stable-release"
    cached = await get_cached(session, cache_key)
    if cached is not None:
        return cached.get("tag_name")

    releases = await _get_json(session, cache_key, _RELEASES_URL)
    if isinstance(releases, dict):
        return releases.get("tag_name")

    stable = [match for release in releases or [] if (match := _STABLE_TAG_RE.fullmatch(release.get("tag_name", "")))]
    if not stable:
        return None
    tag_name = max(stable, key=lambda match: [int(part or 0) for part in match.groups()]).group()

    await set_cached(session, cache_key, {"tag_name": tag_name})
    return tag_name


async def _fetch_raw_json(session: AsyncSession, tag: str, filename: str) -> dict[str, Any] | None:
    cache_key = f"magento-github:{tag}:{filename}"
    cached = await get_cached(session, cache_key)
    if cached is not None:
        return cached

    url = _RAW_FILE_URL_TEMPLATE.format(tag=quote(tag, safe=""), filename=filename)
    data: dict[str, Any] | None = await _get_json(session, cache_key, url)
    if data is not None:
        await set_cached(session, cache_key, data)
    return data


async def fetch_release_php_constraint(session: AsyncSession, tag: str) -> str | None:
    """The root composer.json's require.php constraint for a given release tag."""
    data = await _fetch_raw_json(session, tag, "composer.json")
    if data is None:
        return None
    require = data.get("require")
    if not isinstance(require, dict):
        return None
    php_constraint = require.get("php")
    return str(php_constraint) if php_constraint else None


async def fetch_release_component_versions(session: AsyncSession, tag: str) -> dict[str, str]:
    """package name -> exact version, for every magento/* component shipped
    in this release. Comes from composer.json's "replace" map, not
    composer.lock — the Magento monorepo's own composer.lock never lists
    magento/framework or any magento/module-* package in its "packages"
    array (confirmed empirically against a real release): those components
    are "replace"d by the monorepo project itself (self-satisfied from the
    git checkout, not resolved from Packagist), so they simply never appear
    there. "replace" is the one place a release's own composer.json states
    each component's exact version. Reuses the same cached composer.json
    fetch as fetch_release_php_constraint (no extra network call).
    """
    data = await _fetch_raw_json(session, tag, "composer.json")
    if data is None:
        return {}
    replace = data.get("replace")
    if not isinstance(replace, dict):
        return {}
    return {name: str(version) for name, version in replace.items() if name.startswith("magento/")}
