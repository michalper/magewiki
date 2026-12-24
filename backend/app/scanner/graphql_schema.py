import logging
import re
from pathlib import Path

from graphql import parse
from graphql.error import GraphQLSyntaxError
from graphql.language import (
    FieldDefinitionNode,
    ObjectTypeDefinitionNode,
    ObjectTypeExtensionNode,
    StringValueNode,
)

from app.scanner.discovery import is_safe_to_read
from app.scanner.dto import GraphQlFieldEntry

logger = logging.getLogger(__name__)

_OPERATION_TYPES = {"Query", "Mutation", "Subscription"}

# Magento accepts two old spellings, and its own modules use them, that
# graphql-core rejects together with the whole file: "implements A, B" and a type
# with an empty body. An empty default value (`= {}`) is left alone.
_IMPLEMENTS_RE = re.compile(r"\bimplements\s+&?\s*\w+(?:\s*[,&]\s*\w+)+")
_EMPTY_BODY_RE = re.compile(r"(?<![=:])(?<![=:]\s)\{(?:\s|,|#[^\n]*\n)*\}")


def _modern_syntax(schema: str) -> str:
    schema = _IMPLEMENTS_RE.sub(lambda match: re.sub(r"\s*,\s*", " & ", match.group(0)), schema)
    return _EMPTY_BODY_RE.sub("", schema)


def _resolver_class(field: FieldDefinitionNode) -> str | None:
    for directive in field.directives or ():
        if directive.name.value != "resolver":
            continue
        for arg in directive.arguments or ():
            if arg.name.value == "class" and isinstance(arg.value, StringValueNode):
                return arg.value.value
    return None


def parse_graphql_schema(path: Path) -> list[GraphQlFieldEntry]:
    """Parse a module's etc/schema.graphqls into structured facts — Query/Mutation/
    Subscription fields a module adds or extends, and custom type definitions, each
    with the backing PHP resolver class from Magento's @resolver(class: "...")
    convention when present. Same role lxml plays for di.xml/events.xml: facts come
    from the parser, not the LLM.
    """
    if not path.is_file() or not is_safe_to_read(path):
        return []

    try:
        document = parse(_modern_syntax(path.read_text(encoding="utf-8", errors="replace")))
    except GraphQLSyntaxError as exc:
        logger.warning("%s: no GraphQL facts, %s", path, exc.message)
        return []

    entries: list[GraphQlFieldEntry] = []
    for definition in document.definitions:
        if not isinstance(definition, (ObjectTypeDefinitionNode, ObjectTypeExtensionNode)):
            continue
        type_name = definition.name.value
        operation_type = type_name if type_name in _OPERATION_TYPES else "type"
        entries.extend(
            GraphQlFieldEntry(
                operation_type=operation_type,
                type_name=type_name,
                field_name=field.name.value,
                resolver_class=_resolver_class(field),
            )
            for field in definition.fields or ()
        )
    return entries
