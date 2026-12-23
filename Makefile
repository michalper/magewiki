.PHONY: up up-local-ai down

# --build, so that `git pull && make up` is a complete upgrade: without it the
# migrations and the worker keep running from the images of the old version.
# The second command gives the web container the npm packages of the new image;
# Compose otherwise keeps its old node_modules volume.
up:
	cp -n .env.example .env || true
	docker compose up -d --build
	docker compose up -d --no-deps --renew-anon-volumes web

# Adds a bundled Ollama service (profile local-ai) -- see README's "Running
# fully local" section. Still needs `ollama pull llama3.1`/`ollama pull
# bge-m3` once, and OLLAMA_BASE_URL=http://ollama:11434 in .env.
up-local-ai:
	cp -n .env.example .env || true
	docker compose --profile local-ai up -d --build
	docker compose up -d --no-deps --renew-anon-volumes web

down:
	docker compose down
