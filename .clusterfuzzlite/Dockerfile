# ClusterFuzzLite builder for the Python fuzz harnesses in this directory.
# Only backend/app's own real runtime parsers are exercised (lxml,
# tree-sitter-php, graphql-core) — fastapi/sqlalchemy/litellm etc. are never
# imported by app.scanner.*, so they're deliberately not installed here.
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:9916fa3d1ec93eec1b84decf5532027126e7c43db0d983d4d46bd84e323e4f79

COPY . $SRC/magewiki
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/magewiki
