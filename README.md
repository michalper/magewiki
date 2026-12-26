# MageWiki-AI

![CI](https://github.com/michalper/magewiki/actions/workflows/ci.yml/badge.svg)
[![codecov](https://codecov.io/gh/michalper/magewiki/branch/main/graph/badge.svg)](https://codecov.io/gh/michalper/magewiki)
[![Quality Gate](https://sonarcloud.io/api/project_badges/measure?project=michalper_magewiki&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=michalper_magewiki)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/michalper/magewiki/badge)](https://scorecard.dev/viewer/?uri=github.com/michalper/magewiki)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/17038/badge)](https://www.bestpractices.dev/projects/17038)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.13-blue?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.162-009688?logo=fastapi&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-5.9-3178C6?logo=typescript&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-16-black?logo=next.js&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-pgvector-336791?logo=postgresql&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-Kustomize-326CE5?logo=kubernetes&logoColor=white)

An AI-powered catalog and chat agent for Magento 2 codebases. MageWiki-AI scans Magento modules (`module.xml`, `composer.json`, `di.xml`, `events.xml`, `Plugin/` classes), builds a knowledge base in PostgreSQL, and lets developers and PMs ask natural-language questions about the architecture — with every answer citing the module and file it came from. It also runs a battery of quality, security, and Magento-upgrade-readiness checks on every scanned module and surfaces the results as badges, a stats dashboard, and a multi-repo fleet view — including **cross-module conflict detection**: two modules fighting over the same plugin hook, a Composer package version range, or a REST route don't fail quietly until someone hits the bug in production; MageWiki flags the exact pair and why.

Project status: **all planned phases done** — the MVP (v1.0, Phases 0–5) plus cron/webhook automation, BYOK in the UI, Ollama support, a per-module dependency graph, an evaluation suite, CI/CD, a local Kubernetes deployment, parser-only quality checks, CVE/dependency intelligence, a multi-repo fleet view, a real PHP static-analysis toolchain (PHPStan/PHPMD/phpcs/Rector), Magento-upgrade-readiness checking, deeper structural facts (webapi/crontab/db_schema/system.xml), a second round of cross-module conflict detection (`di.xml` preferences, `crontab.xml` jobs, GraphQL fields), per-module change history, opt-in RAG query rewriting, webhook alerting on new secrets/CVEs, a third round of conflict detection on `acl.xml` admin-ACL resources plus an unprotected-admin-controller check, a fourth round on `indexer.xml`/`mview.xml` ids, semantic duplicate-module detection plus a side-by-side module comparison page, a fifth conflict-detection round on `routes.xml` route ids/frontNames, a sixth on `widget.xml` ids, a lightweight access gate on write/cost-incurring endpoints, a seventh conflict-detection round on `menu.xml`/`cache.xml` ids, a PR-gate GitHub Action that fails a pull request touching a module with an existing blocking finding, an on-demand "what if I upgrade to Magento X" impact query, a one-click shareable Markdown health report per repo, chat-agent tools recommending which modules to deprecate or merge and finding version drift between stores, a weekly digest, and facts from layout XML, `extension_attributes.xml` and class constructors. See **[`docs/roadmap.md`](docs/roadmap.md)** for the per-phase changelog and `CLAUDE.md` for the full design/decision behind each one.

**[See the full Wiki](https://github.com/michalper/magewiki/wiki)** for a screen-by-screen walkthrough — every screenshot there is a real scan of [Ordo_Automation](https://github.com/michalper/ordo) and Magento core, not a synthetic demo. **[See `docs/architecture.md`](docs/architecture.md)** for the reasoning behind the retrieval design, the anti-hallucination guarantees, and how LLM cost is kept bounded — the "why", not just the "what".

## Screenshots

| Modules | Stats |
|---|---|
| ![Modules list](docs/screenshots/modules.jpg) | ![Stats dashboard](docs/screenshots/stats.jpg) |

| Dependency graph | Chat |
|---|---|
| ![Dependency graph](docs/screenshots/graph.jpg) | ![Chat](docs/screenshots/chat.jpg) |

**Module detail** — composer facts, dependencies, and a real PHPUnit run (tests/failures/coverage) against the module's own test suite, not a synthetic count:

![Module detail](docs/screenshots/module-detail.jpg)

## Stack

- Backend: Python, FastAPI, async SQLAlchemy, Alembic
- Database: PostgreSQL + pgvector, tsvector, pg_trgm
- Frontend: Next.js (App Router), TypeScript, Tailwind, shadcn/ui, TanStack Query
- Queue: ARQ + Redis (nightly rescan cron + a daily Magento-release-cache refresh cron)
- LLM: LiteLLM (BYOK — Anthropic Claude for now, DeepSeek/Ollama supported; see `CLAUDE.md`)
- PHP static analysis: a dedicated `php-analyzer` sidecar (plain PHP, no framework) running PHPStan, PHPMD, phpcs, Rector, and PhpMetrics against scanned modules, reachable only on the internal Docker network
- Real test execution: the same sidecar actually runs a module's own `Test/Unit/` suite via its own `vendor/bin/phpunit` (when the module ships one) — pass/fail counts and code coverage, sandboxed (no network egress for the container, disabled shell/process functions, a wall-clock timeout)

Full architecture and phase plan: see `CLAUDE.md`.

## What the AI is for, what it costs, and why you need an API key

MageWiki-AI's **scanner is 100% free and local** — module discovery, every
XML/composer/PHP parser, the dependency graph, and the entire PHPStan/PHPMD/
phpcs/Rector + CVE/abandoned-dependency/Magento-upgrade-readiness quality
toolchain run with no AI involved and no API key at all. You can `docker
compose up` with every key left blank and still get a fully populated
Modules/Stats/Repos UI, a dependency graph, and every quality badge — the AI
only adds two things on top of that:

1. **Per-module documentation** (the README tab on a module's page: summary,
   features, integrations, risks, PM/dev write-ups) — an LLM call per
   changed file, plus one per module to synthesize them together.
2. **The chat agent** (natural-language Q&A with citations) — an LLM call
   per message, plus a one-time embeddings call per analyzed file/chunk so
   the agent's hybrid search has something to retrieve from.

Both call a real, paid third-party API via [LiteLLM](https://docs.litellm.ai/)
(BYOK — bring your own key, no shared/free tier bundled with this project),
which is why `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` exist in `.env.example`:
Anthropic Claude for the two write-ups above and the chat agent, OpenAI for
embeddings. Leave both blank to run the free, AI-less half of the product;
add them (and optionally lower `LLM_MONTHLY_BUDGET_USD`, default $20) when
you want generated docs and chat. DeepSeek/Ollama are wired as dormant,
cheaper/local BYOK alternatives to Anthropic — see `CLAUDE.md`.

Measured against a real 760-module Magento store (not a synthetic benchmark):

| Step | Model | Cost |
|---|---|---|
| Per-file summary | `anthropic/claude-haiku-5-5` | ~$0.002/file |
| Module synthesis | `anthropic/claude-haiku-5-5` | ~$0.002/module |
| Module synthesis | `anthropic/claude-sonnet-5-5` (optional `SYNTHESIS_MODEL` override) | ~$0.08/module |
| Embeddings | `openai/text-embedding-3-small` | ~$0.02/million tokens (negligible per module) |
| Chat | whatever `LLM_MODEL` is configured | one LLM call per message, same budget pool as the above — no separate figure measured yet |

Haiku is the default everywhere — cheap, and reliable enough for per-file summaries.
At real fleet scale it fails module-level synthesis validation on a meaningful
share of modules (a much larger, stricter JSON object than a file summary); the
optional `SYNTHESIS_MODEL` override trades ~40x the per-module cost for
materially higher reliability on that one step only. For the full 760-module
store, a one-time full-fleet synthesis backfill on Sonnet cost roughly **$30**
total — budget accordingly if you enable the override on a large existing
store rather than a fresh/incremental scan (which only re-synthesizes modules
whose files actually changed, so ongoing cost is far lower than a backfill).

`LLM_MONTHLY_BUDGET_USD` is a safety cap, not just an estimate: every AI
call checks spend-so-far first, and once the cap is hit, affected modules move
to a `paused_budget` state (visible on the Modules page) instead of silently
continuing to spend. They continue by themselves within 10 minutes once there is
budget again: at the start of the next month, or after you raise the limit in
`.env` and run `make up`. See `CLAUDE.md`'s "Scan, cron, and cost control" for
how the cap is enforced. Calls that are already running when the cap is hit still
finish, so the total can end up slightly above it. A model whose price isn't known is
counted at an assumed $3 per million tokens; if you run it yourself, set
`LLM_UNPRICED_MODEL_USD_PER_MTOK=0`.

## Running fully local — $0, no subscription, no Claude

The scanner (module discovery, every XML/composer/PHP parser, the dependency
graph, the whole PHPStan/PHPMD/phpcs/Rector + CVE/abandoned-dependency/
Magento-upgrade-readiness toolchain) is **always** free and local — no AI, no
API key, nothing in this section needed. This section is only for the two AI
features (per-module documentation, the chat agent) if you want those without
paying anyone: point both the LLM and the embedding model at a local
[Ollama](https://ollama.com) instance instead of Anthropic/OpenAI/DeepSeek.
This exact path (`ollama/llama3.1` for analysis+chat, `ollama/bge-m3` for
embeddings) has been run and verified end-to-end in this project, including a
real tool-calling bug found and fixed against a local model (see
`app/agent/loop.py`).

Two paths — pick one, both end up at the same four `.env`/Settings-page
values, just with a different `OLLAMA_BASE_URL`:

### Path A: bundled in Docker (simplest, no host install)

```bash
make up-local-ai
# or: docker compose --profile local-ai up -d --build
```

This starts an extra `ollama` container alongside the usual stack — nothing
to install on the host. Pull the two models into it once:

```bash
docker compose exec ollama ollama pull llama3.1   # analysis + chat (tool calling)
docker compose exec ollama ollama pull bge-m3      # embeddings
```

Not the default `up` target, since bundling multi-GB model weights into
every first `docker compose up` would make the normal, AI-less-by-default
path slow and heavy for no reason. On Mac/Windows this runs CPU-only (Docker
containers can't reach Apple Metal) — fine for trying it out, but see Path B
below if you want real speed.

### Path B: Ollama installed natively on the host (keeps GPU acceleration)

```bash
ollama pull llama3.1
ollama pull bge-m3
```

Run the daemon the normal way (`ollama serve`, or however your install
starts it) — not inside a container, so Mac/Windows keeps GPU acceleration
and Linux keeps whatever GPU passthrough you've already set up.

### Either way: point the config at it

In `.env` before `docker compose up` (server-wide default):

```env
LLM_MODEL=ollama/llama3.1
ANTHROPIC_API_KEY=
OLLAMA_BASE_URL=http://ollama:11434        # Path A (bundled container)
# OLLAMA_BASE_URL=http://host.docker.internal:11434  # Path B (native host)

EMBEDDING_MODEL=ollama/bge-m3
EMBEDDING_DIMENSIONS=1024
OPENAI_API_KEY=
```

or in the Settings page (`/settings`) in the running app — the same four
fields (LLM model / API base, embedding model / API base) as a per-
deployment override, no restart needed. The API-base field's placeholder
already hints at the Ollama URL.

**`EMBEDDING_DIMENSIONS` must match the embedding model:** `bge-m3` is 1024,
OpenAI's `text-embedding-3-small` is 1536. It can only be changed in `.env`, not
in Settings. To change it later, set it together with `EMBEDDING_MODEL` and run
`make up`: everything already analyzed is then embedded again with the new
model, in the background. The descriptions are kept.

**Path B on native Linux Docker (not Docker Desktop):**
`host.docker.internal` doesn't resolve by default — `docker-compose.yml` has
no `extra_hosts` entry for it (works out of the box on Docker Desktop for
Mac/Windows only). If `docker compose logs api` shows connection errors to
`OLLAMA_BASE_URL`, either add this to the `api`/`worker` services in
`docker-compose.yml`:

```yaml
extra_hosts:
  - "host.docker.internal:host-gateway"
```

or set `OLLAMA_BASE_URL` to the host's real IP on the Docker bridge network
instead.

**Scan a module and confirm it worked**: open `/modules`, scan something,
and check that a module's README tab fills in (AI analysis ran) and that
the chat agent answers a question with real citations (embeddings +
tool-calling both ran) — with no `ANTHROPIC_API_KEY`/`OPENAI_API_KEY`/
`DEEPSEEK_API_KEY` set anywhere, confirming zero calls left your machine.

## Cross-module conflict detection

Every quality check above looks at one module at a time. These look
across the whole scanned fleet for a pair of modules that silently fight over
the same thing — all free, parser-derived, zero AI involved:

- **Plugin conflicts** — two modules each hooking the same class/method with an
  `around` plugin (execution order isn't guaranteed), or colliding on the exact
  same `sortOrder`. Switched-off plugins, and a `before` next to an `after`
  (always run in that order), are left out.
- **Composer version conflicts** — two modules requiring incompatible version
  ranges of the same package (including `magento/module-*` packages between
  extensions targeting different Magento versions) — `composer install` can only
  resolve one version for the whole store. `require-dev` packages don't count.
- **webapi.xml route conflicts** — two modules declaring the exact same REST
  route (`url` + HTTP method); Magento merges every module's route table, and an
  exact duplicate means one module's service silently wins.
- **db_schema.xml column conflicts** — two modules declaring the same database
  column with a different type or nullability; Magento's declarative schema
  merges modules by sequence order, so one definition silently wins.
- **Circular module dependencies** — module A sequenced after B, after C, after
  A in `module.xml`. Unlike the others, this one is a guaranteed break:
  Magento's own `setup:upgrade` fails outright on a circular sequence.
- **di.xml preference conflicts** — two modules declaring a different
  implementation for the same interface; Magento resolves each interface to
  exactly one preference by module-sequence order, so one module's
  implementation silently wins and the other's is never actually used.
- **di.xml virtualType conflicts** — two modules declaring the same
  virtualType name with a different backing type; the same silent-override
  risk as a preference conflict, just for a composed virtual class instead
  of an interface.
- **crontab.xml job conflicts** — two modules registering the same cron job
  name with a different backing class.
- **GraphQL field conflicts** — two modules extending the same GraphQL type
  with the same field name, backed by a different resolver class.
- **acl.xml resource conflicts** — two modules giving the same admin ACL
  resource id a different title; Magento merges every module's ACL tree by
  id, so one declaration silently wins. Repeating another module's id just
  to nest a resource under it is normal and not flagged.
- **indexer.xml conflicts** — two modules giving the same indexer id a
  different class; Magento merges every module's indexer table by id, so one
  declaration silently wins.
- **mview.xml conflicts** — two modules giving the same materialized view id
  a different class, the same silent-override risk as the indexer case above.
- **routes.xml route id conflicts** — two modules giving the same URL route
  id a different frontName in the same area (frontend or adminhtml); Magento
  resolves a route id to a URL by reverse lookup (`getUrl()`), so the result
  is ambiguous. A module joining another module's route is not flagged.
- **routes.xml frontName conflicts** — two modules using the same frontName
  (the literal URL segment Magento dispatches on) for different route ids in
  the same area, a genuine URL-routing ambiguity distinct from the route id
  case above.
- **widget.xml id conflicts** — two modules declaring a widget with the same
  id; Magento merges every module's widget table into one global namespace
  by id, the same silent-override risk as the indexer case above.
- **menu.xml id conflicts** — two modules declaring the same admin menu item
  id. Unlike every other check here, this one is a confirmed hard Magento
  error ("Two 'add' commands cannot have equal id"), not a silent override —
  kept the same severity as the rest of this family for consistency.
- **cache.xml type conflicts** — two modules declaring the same cache type
  name with a different backing `instance`; a module that only overrides
  cosmetic attributes (label/description) without setting `instance` isn't
  flagged, since that's a real, intentional override pattern.
- **email_templates.xml id conflicts** — two modules declaring an email
  template with the same id; one declaration silently wins.
- **Layout conflicts** — one module's layout XML removes a block or container
  that another module changes, or two modules move the same one to different
  places.
- **Extension attribute conflicts** — two modules adding the same field to the
  same data interface with different types.

A separate **undeclared dependency** check flags a module that uses another
module's class without declaring it in `module.xml` or `composer.json`: it breaks
in a store where the other module isn't installed.

A separate, per-module **missing ACL** check flags a `Controller/Adminhtml/*`
class with no resolvable `ADMIN_RESOURCE` constant — that admin action is
reachable by any logged-in admin, not just one with a specific permission.

Each scanned repo also exports a standard **CycloneDX SBOM** (`GET /repos/sbom` or
the "Download SBOM" button on the Repos page) — one component per module, with its
composer name, resolved version, license, and purl — ready to feed into
Dependency-Track or any other SBOM-consuming tool.

A separate per-module **license-risk** check flags a composer.json declaring a
strong-copyleft license (GPL/AGPL/SSPL) — a real redistribution obligation worth
reviewing before bundling it into a commercial store.

## PR gate

Every check above shows up on a dashboard someone has to go look at. **PR gate**
closes that loop: drop a GitHub Action into your *own* Magento store's CI, and
a pull request touching a module MageWiki already knows has a blocking finding
(a hardcoded secret, a CVE, a Magento-upgrade blocker) gets a sticky PR comment
listing exactly which findings, with citations — and the check fails, instead of
the finding sitting unread on a dashboard until the next person happens to look.

It reads the target repo's *already-scanned* state (whatever commit the nightly
cron or webhook last scanned) — it does not scan the PR's branch itself.

```yaml
# .github/workflows/magewiki-pr-gate.yml, in your Magento store's own repo
name: MageWiki PR gate
on: pull_request
jobs:
  pr-gate:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: michalper/magewiki/.github/actions/pr-gate@main
        with:
          base-ref: origin/${{ github.base_ref }}
          api-url: ${{ secrets.MAGEWIKI_API_URL }}
          repo-root: /path/to/this/store # exactly the repo_root MageWiki scanned it under
```

## Upgrade impact

Phase 12b's Magento-upgrade-readiness check only ever answers "is this module ready for
*the latest* Magento release." The **Repos** page's "Check upgrade impact" button answers a
different question: pick *any* Magento version, and see exactly which already-scanned
modules in that repo would break and why — before actually starting an upgrade. It's a
read-only, on-demand query against the last scan's data (the module's own `require.php` and
`magento/*` composer constraints vs. that release's real `composer.json`, fetched from
Magento's public GitHub mirror and cached) — it never triggers a rescan and never writes to
a real quality finding, so checking a hypothetical version never pollutes the dashboard.

## Removing a store

The "Remove" button on the Repos page makes MageWiki forget a store: its modules, findings, and
history. The store's own files aren't touched. This also cleans up after deployments through
a link such as `current -> releases/12`, where each release shows up as a new store.

## Health report

A "Download health report" button on each repo card produces a plain Markdown file — module
counts and enabled/README/test/AI-doc percentages, every nonzero quality-finding category
grouped the same critical/warning way the Stats page's own KPI tiles are, and the top 5
riskiest modules by finding count — ready to paste into a Slack message or email. Built
entirely client-side from data the app already has; no extra scan, no new backend call beyond
the existing module list.

## Real-world results

Every number below is from a real scan — a full `magento/magento2` checkout
(the actual Adobe/Magento core, not a synthetic fixture) plus
[Ordo_Automation](https://github.com/michalper/ordo), reproducible by anyone
cloning the same repos:

| | |
|---|---|
| Modules scanned | 223 (magento/magento2 `app/code`) + Ordo_Automation (standalone) |
| PHP classes catalogued | 17,331 |
| `di.xml` plugins / event observers | 613 / 423 |
| Real CVEs found (`security_advisory`) | 15 — via live Packagist advisory data, not a static list |
| PHPStan findings | 24,360 |
| phpcs violations (project's own ruleset, not a generic default) | 10,828 |

The one worth calling out specifically: **MageWiki found 69 real plugin conflicts
inside Magento's own core codebase** (162 findings, because each conflict is shown on
every module involved; `app/code` of the development branch, December 2026) — e.g. `Magento_CatalogSearch`'s
`around` plugin on `Catalog\Model\ResourceModel\Product::save` and
`Magento_Quote`'s `after` plugin on the same method both default to
`sortOrder` 0, making their relative execution order genuinely ambiguous. This
isn't a contrived example; it's Magento's shipped core, and anyone can verify
it by scanning the same checkout.

The hardcoded-secret scanner stays quiet on clean code: no finding on the whole
of Magento core. Passwords and keys in
the usual shapes (constants, properties, array keys, defaults in `config.xml`)
are reported.

Ordo_Automation's own real PHPUnit suite (1,514 classes, 3,013 tests) runs
inside the sandboxed `php-analyzer` sidecar end to end — 0 failures, 96.99%
line coverage, confirmed against a real `pcov`-instrumented run. See
the [decision log](.claude/skills/project-decision-log/SKILL.md) for the full sandboxing
writeup: wall-clock kill timeout, disabled shell-spawning functions,
network-isolated container.

## Evaluation

Retrieval quality measured against a real third-party module (`Ordo_Automation`,
B2B/B2C marketing automation, 840 files), with a real Anthropic synthesis pass and
real local Ollama embeddings (`bge-m3`) — not a synthetic fixture. hit_rate@k = "at
least one correct chunk appeared in the top k results" (not literal set recall —
undercounts the miss rate on a question with more than one correct chunk, which is
why it's named hit_rate@k and not recall@k); MRR = mean reciprocal rank of the first
correct hit. See `backend/app/evaluation/` for the question set, metrics, and runner.

The suite is built and wired into CI (Phase 7b's check on every PR); the numbers below are
from a real run against this fixture. Regenerate them with:

```bash
docker compose exec api python -m app.evaluation.run_eval
```

This makes real Anthropic (synthesis) + embedding API calls — OpenAI
`text-embedding-3-small` by default (not free), or point `EMBEDDING_MODEL` at a local
Ollama model instead (`.env`, or the Settings page's BYOK override) to run at $0. The
$0 Ollama path has now been run end-to-end successfully (the table below is from that
run, `EMBEDDING_MODEL=ollama/bge-m3`, `EMBEDDING_DIMENSIONS=1024` — the embedding
vector's dimension is configurable per deployment) — one honest caveat remains: these numbers measure
`bge-m3`, not OpenAI's embedding model, so they aren't directly comparable to a run
with `EMBEDDING_MODEL` left at its OpenAI default.

The runner also now scores two more rows unconditionally — `Hybrid + rerank` and
`Hybrid + query rewrite` — regardless of whether `RERANK_ENABLED`/
`QUERY_REWRITE_ENABLED` are actually on, so turning either one on in production is
backed by a real measurement instead of an assumption that an LLM reordering/
rewriting step can only help. The table below predates that addition; regenerating it
(`run_eval`, above) will add both rows.

| Mode | hit_rate@1 | hit_rate@3 | hit_rate@5 | hit_rate@10 | MRR |
|---|---|---|---|---|---|
| Vector-only | 0.50 | 0.80 | 0.90 | 0.90 | 0.68 |
| FTS-only | 0.10 | 0.20 | 0.20 | 0.20 | 0.13 |
| Hybrid (RRF) | 0.50 | 0.90 | 0.90 | 0.90 | 0.68 |

Hybrid clearly beats FTS-only (which alone misses most relevant chunks on these
natural-language questions) and matches-or-beats vector-only at every k, confirming
the RRF fusion is pulling its weight rather than just adding complexity. Enumeration
questions (5/5) and negative/"not found" questions (3/3) also passed in full — the
agent correctly used SQL-backed tools for "how many" questions instead of relying on
lossy top-k retrieval, and correctly said "not found" rather than hallucinating when
asked about an integration (Klaviyo) the module doesn't have.

## Quickstart

```bash
make up
```

(or, without `make`: `cp .env.example .env && docker compose up -d --build`)

To upgrade, run `git pull && make up`. Your data and settings are kept, and
files that didn't change are not analyzed again. Without `make`, keep the
`--build`: a plain `docker compose up -d` starts the old images again, so the
new migrations don't run and the worker stays on the old version.

Migrations run automatically on every `up` — a dedicated `migrate` container
runs `alembic upgrade head` once and exits before `api`/`worker` start, so a
new version with a schema change can never run against a stale database.
`GET /health` reports `schema: "stale"` if a container ever does end up
running against an unmigrated database, instead of failing only on the
first real query.

- API health check: <http://localhost:8000/health>
- Web UI: <http://localhost:3000> — a first-visit onboarding wizard walks through all of this in-app (reopen anytime from the **?** button in the header)

### Scan your own Magento store

1. On a fresh server/clone, set at least one `MAGEWIKI_SCAN_ROOT_1` (and
   optionally `_2`/`_3`) in `.env` to a host directory that contains the
   store(s)/module(s) you want to scan, then `docker compose up -d` again so
   the new bind mount takes effect. The Modules page's Scan box shows what's
   currently configured ("Scannable under: ...").
2. Open <http://localhost:3000/modules>, paste the absolute path to a Magento
   store or a single module (must be under a configured scan root) into the
   Scan box, and click **Scan**.
3. If something fails, check the warnings shown under the scan result first —
   every per-module failure is reported there, not just a silent module
   count — before checking `docker compose logs api`.

### Rescan on every push

Every known store is rescanned at 03:00 (UTC in the Docker setup). To see changes
right after a deploy, set `WEBHOOK_HMAC_SECRET` in `.env` (at least 16 characters),
recreate the containers and call the webhook from your CI once the new code is on
the machine MageWiki reads it from:

```bash
BODY='{"path": "/sites/my-store"}'   # as the MageWiki containers see it
SIGNATURE=$(printf %s "$BODY" | openssl dgst -sha256 -hmac "$WEBHOOK_HMAC_SECRET" | sed 's/^.*= //')
curl --fail -H "X-Signature-256: sha256=$SIGNATURE" --data-raw "$BODY" https://magewiki.example.com/webhooks/scan
```

`path` can be one store or a folder with several. The answer comes at once and the
scan runs in the background.

### Running tests

```bash
docker compose exec api pytest tests/ -v
```

Tests run against their own `magewiki_test` database, dropped and recreated
fresh every run, and their own Redis logical database (index 15) flushed fresh
every run — never the ones the running `api`/`worker` containers use, so
running tests never affects an environment you're also actively scanning
with, and a real queued job never races against a test's own ARQ queue
assertions. This is set up automatically (`tests/conftest.py` redirects
`DATABASE_URL`/`REDIS_URL`); no separate migration or setup step is needed
just for tests.

## Kubernetes (local)

Plain Kustomize manifests (no Helm) in `k8s/`: `base/` has the full workload set
(Postgres, Redis, api, worker, web, php-analyzer, and a `CronJob` that scans the committed `tests/fixtures/demo-store` fixture nightly —
additive to the app's own internal ARQ cron in the worker process);
`overlays/kind/` patches the api/web Services to `NodePort` for local access
and provides the `kind` cluster's port mapping.

```bash
brew install kind   # if not already installed
kind create cluster --name magewiki --config k8s/overlays/kind/kind-config.yaml

docker build -t magewiki-backend:dev ./backend
docker build -t magewiki-frontend:dev ./frontend
docker build -t magewiki-php-analyzer:dev -f php-analyzer/Dockerfile .
kind load docker-image magewiki-backend:dev --name magewiki
kind load docker-image magewiki-frontend:dev --name magewiki
kind load docker-image magewiki-php-analyzer:dev --name magewiki

cp k8s/base/.env.k8s.example k8s/base/.env.k8s   # fill in; gitignored

kubectl apply -k k8s/overlays/kind
kubectl wait --for=condition=available deployment/api deployment/worker deployment/web deployment/php-analyzer -n magewiki --timeout=120s
```

- API: <http://localhost:8080/health> — Web UI: <http://localhost:3080>
- Trigger the scan CronJob on demand: `kubectl create job --from=cronjob/scan-demo-store manual-test -n magewiki`
- Upgrade: build and load the images again, then `kubectl apply -k k8s/overlays/kind` and
  `kubectl rollout restart deployment/api deployment/worker deployment/web deployment/php-analyzer -n magewiki`.
  The api pod migrates the
  database before it starts.
- Teardown: `kind delete cluster --name magewiki`

## Author

Built by Michał Per — [perskie.it](https://perskie.it).

## License

MIT — see `LICENSE`.
