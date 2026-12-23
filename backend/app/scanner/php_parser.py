import tree_sitter_php
from tree_sitter import Language, Node, Parser, Tree

_language = Language(tree_sitter_php.language_php())
_parser = Parser(_language)


def parse_php(source: bytes) -> Tree:
    return _parser.parse(source)


def node_text(node: Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", "replace")


def find_all(node: Node, types: set[str]) -> list[Node]:
    """Every node of the given types, in document order. A stack instead of
    recursion: generated code can nest an expression deeper than Python's
    recursion limit, which used to drop the whole module."""
    acc: list[Node] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in types:
            acc.append(current)
        stack.extend(reversed(current.children))
    return acc
