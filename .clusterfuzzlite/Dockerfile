# ClusterFuzzLite builder for the Python fuzz harnesses in this directory.
# Only backend/app's own real runtime parsers are exercised (lxml,
# tree-sitter-php, graphql-core) — fastapi/sqlalchemy/litellm etc. are never
# imported by app.scanner.*, so they're deliberately not installed here.
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:1947f3209728b76f2fdc47c51ced3a7655ad4f8fe084130693de7b18548d1a13

COPY . $SRC/magewiki
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/magewiki
