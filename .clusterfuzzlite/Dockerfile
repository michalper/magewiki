# ClusterFuzzLite builder for the Python fuzz harnesses in this directory.
# Only backend/app's own real runtime parsers are exercised (lxml,
# tree-sitter-php, graphql-core) — fastapi/sqlalchemy/litellm etc. are never
# imported by app.scanner.*, so they're deliberately not installed here.
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:cf91ac02d2834df5c3d83f6bd90df052603a8bdbb3520702851eecad26d0c7b5

COPY . $SRC/magewiki
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/magewiki
