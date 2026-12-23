from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from tree_sitter import Node

from app.scanner.discovery import walk_module_source_files
from app.scanner.dto import PhpClassEntry, PhpMethodEntry
from app.scanner.php_parser import find_all, node_text, parse_php

_DECLARATION_TYPES = {"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"}
_KIND_BY_NODE_TYPE = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "trait_declaration": "trait",
    "enum_declaration": "enum",
}


def _names_in_clause(clause: Node, source: bytes) -> list[str]:
    return [node_text(c, source) for c in clause.children if c.type in ("name", "qualified_name")]


def _namespace_name(namespace_def: Node, source: bytes) -> str | None:
    name_node = next((c for c in namespace_def.children if c.type == "namespace_name"), None)
    return node_text(name_node, source) if name_node is not None else None


def _add_use_declaration(decl: Node, source: bytes, uses: dict[str, str]) -> None:
    """Record one `use` statement's class imports into `uses` (alias -> full
    name): plain `use A\\B;`, aliased `use A\\B as C;` and grouped
    `use A\\{B, C\\D as E};`. `use function`/`use const` import functions and
    constants, not classes, so they are skipped.
    """
    if any(c.type in ("function", "const") for c in decl.children):
        return
    group = next((c for c in decl.children if c.type == "namespace_use_group"), None)
    if group is not None:
        prefix_node = next(c for c in decl.children if c.type == "namespace_name")
        prefix = node_text(prefix_node, source) + "\\"
        clauses = [c for c in group.children if c.type == "namespace_use_clause"]
    else:
        prefix = ""
        clauses = [c for c in decl.children if c.type == "namespace_use_clause"]
    for clause in clauses:
        if any(c.type in ("function", "const") for c in clause.children):
            continue
        names = [c for c in clause.children if c.type in ("qualified_name", "name")]
        full = prefix + node_text(names[0], source).lstrip("\\")
        alias = node_text(names[1], source) if len(names) > 1 else full.rsplit("\\", 1)[-1]
        uses[alias] = full


def _collect_namespaced_declarations(
    root: Node, source: bytes
) -> list[tuple[Node, str | None, dict[str, str]]]:
    """Pair each class/interface/trait declaration with the namespace actually
    in effect for it, and the `use` imports seen so far in that namespace, in
    document order. A single file-wide namespace would be wrong for a file
    with more than one `namespace X { ... }` block (each braced block's
    namespace applies only within it) or the semicolon style (`namespace X;`
    applies to every following sibling up to the next namespace_definition,
    not to the whole file). Imports follow the same scoping.
    """
    results: list[tuple[Node, str | None, dict[str, str]]] = []

    # One entry per open nesting level: (its remaining nodes, namespace, imports).
    # Not recursive for the same reason as find_all().
    levels: list[tuple[Iterator[Node], str | None, dict[str, str]]] = [(iter(root.children), None, {})]
    while levels:
        nodes, ns, uses = levels[-1]
        node = next(nodes, None)
        if node is None:
            levels.pop()
        elif node.type == "namespace_definition":
            name = _namespace_name(node, source)
            body = node.child_by_field_name("body")
            if body is not None:
                # Braced: scoped to this block only, siblings after it keep `ns`.
                levels.append((iter(body.children), name, {}))
            else:
                # Semicolon style: applies to subsequent siblings.
                levels[-1] = (nodes, name, {})
        elif node.type == "namespace_use_declaration":
            _add_use_declaration(node, source, uses)
        else:
            if node.type in _DECLARATION_TYPES:
                results.append((node, ns, uses))
            levels.append((iter(node.children), ns, uses))
    return results


_NOT_A_CLASS = {"self", "static", "parent"}


def _resolve_class_name(name: str, namespace: str | None, uses: dict[str, str]) -> str:
    """PHP's own name resolution for a class name written in code: a leading
    backslash is already absolute; otherwise the first segment is looked up in
    the file's `use` imports; otherwise it is relative to the current namespace.
    """
    if name.startswith("\\"):
        return name[1:]
    first, _, rest = name.partition("\\")
    if first in uses:
        return uses[first] + ("\\" + rest if rest else "")
    return f"{namespace}\\{name}" if namespace else name


def _extract_constructor_dependencies(
    class_body: Node, source: bytes, namespace: str | None, uses: dict[str, str]
) -> list[str]:
    """Every class/interface named in __construct's parameter types, resolved to
    its full name, in parameter order without duplicates. Covers nullable
    (`?Foo`), union (`Foo|Bar|null`) and promoted (`private Foo $foo`)
    parameters; primitive types are separate node types and never collected.
    """
    # tree-sitter-php always gives a method_declaration its "name" and
    # "parameters" children (a method missing either becomes an ERROR node --
    # see _extract_methods), so the casts only narrow the stubs' Optional.
    constructor = next(
        (
            m
            for m in class_body.children
            if m.type == "method_declaration"
            and node_text(cast(Node, m.child_by_field_name("name")), source) == "__construct"
        ),
        None,
    )
    if constructor is None:
        return []
    dependencies: list[str] = []
    for named_type in find_all(cast(Node, constructor.child_by_field_name("parameters")), {"named_type"}):
        name = node_text(named_type, source)
        if name.lower() in _NOT_A_CLASS:
            continue
        resolved = _resolve_class_name(name, namespace, uses)
        if resolved not in dependencies:
            dependencies.append(resolved)
    return dependencies


def _string_literal_value(node: Node, source: bytes) -> str | None:
    """A plain, non-interpolated string literal's text, or None for anything
    unresolvable without evaluating an expression (concatenation, a constant
    reference like `self::OTHER`, a non-string literal). Verified empirically
    against tree-sitter-php's real grammar shape: a simple string/encapsed_string
    node has exactly one "string_content" child (zero for an empty literal);
    interpolation or escape sequences would add more children, which this
    deliberately treats as "not simple" rather than guessing.
    """
    if node.type not in ("string", "encapsed_string"):
        return None
    content_children = [c for c in node.children if c.type == "string_content"]
    if len(content_children) == 0:
        return ""
    if len(content_children) != 1:
        return None
    return node_text(content_children[0], source)


def _extract_consts(class_body: Node, source: bytes) -> dict[str, str]:
    consts: dict[str, str] = {}
    for const_el in find_all(class_body, {"const_element"}):
        # A const_element always has a "name" child in tree-sitter-php's
        # grammar -- verified directly (typed consts, multi-const
        # statements like `const A = 1, B = 2;`) -- so there's no
        # "no name" case to guard against here.
        name_node = next(c for c in const_el.children if c.type == "name")
        value_node = next((c for c in const_el.children if c.type in ("string", "encapsed_string")), None)
        if value_node is None:
            continue
        value = _string_literal_value(value_node, source)
        if value is not None:
            consts[node_text(name_node, source)] = value
    return consts


def _extract_methods(class_body: Node, source: bytes) -> list[PhpMethodEntry]:
    methods = []
    for method_node in find_all(class_body, {"method_declaration"}):
        name_node = method_node.child_by_field_name("name")
        if name_node is None:  # pragma: no cover - defensive; verified tree-sitter-php never emits
            # a "method_declaration" node with no name — a malformed method (e.g. missing the name
            # entirely) is demoted to a generic ERROR node by the grammar instead, confirmed directly
            # against several malformed inputs.
            continue
        methods.append(
            PhpMethodEntry(
                name=node_text(name_node, source),
                start_line=method_node.start_point[0] + 1,
                end_line=method_node.end_point[0] + 1,
            )
        )
    return methods


def parse_php_source(source: bytes, relative_file_path: str) -> list[PhpClassEntry]:
    tree = parse_php(source)

    entries: list[PhpClassEntry] = []
    for decl, namespace, uses in _collect_namespaced_declarations(tree.root_node, source):
        name_node = decl.child_by_field_name("name")
        if name_node is None:  # pragma: no cover - defensive; same verified non-case as _extract_methods
            # above — a malformed/anonymous class/interface/trait declaration either becomes a
            # different node type entirely (e.g. PHP's own "anonymous_class" for `new class {...}`,
            # which _DECLARATION_TYPES doesn't even match) or an ERROR node, never a properly-typed
            # declaration node with a null name.
            continue
        class_name = node_text(name_node, source)

        extends: list[str] = []
        implements: list[str] = []
        for child in decl.children:
            if child.type == "base_clause":
                extends.extend(_names_in_clause(child, source))
            elif child.type == "class_interface_clause":
                implements.extend(_names_in_clause(child, source))

        body = decl.child_by_field_name("body")
        methods = _extract_methods(body, source) if body is not None else []
        consts = _extract_consts(body, source) if body is not None else {}
        constructor_dependencies = (
            _extract_constructor_dependencies(body, source, namespace, uses) if body is not None else []
        )
        is_abstract = any(c.type == "abstract_modifier" for c in decl.children)

        entries.append(
            PhpClassEntry(
                fqcn=f"{namespace}\\{class_name}" if namespace else class_name,
                namespace=namespace,
                class_name=class_name,
                kind=_KIND_BY_NODE_TYPE[decl.type],
                extends=extends,
                implements=implements,
                file_path=relative_file_path,
                start_line=decl.start_point[0] + 1,
                end_line=decl.end_point[0] + 1,
                methods=methods,
                is_abstract=is_abstract,
                consts=consts,
                constructor_dependencies=constructor_dependencies,
            )
        )

    return entries


def parse_php_file(path: Path, relative_file_path: str) -> list[PhpClassEntry]:
    return parse_php_source(path.read_bytes(), relative_file_path)


def catalog_module_classes(module_root: Path, sources: dict[str, bytes] | None = None) -> list[PhpClassEntry]:
    """Parses every .php/.phtml file into its PhpClassEntry list.

    `sources` lets a caller that already read every file's bytes once
    (orchestrator.py's read_module_source_files(), shared with hashing.py's
    compute_module_file_hashes) parse from that same in-memory content
    instead of reading each file from disk again here. Omitting it (every
    existing direct caller/test) falls back to reading the files here,
    unchanged.
    """
    entries: list[PhpClassEntry] = []
    if sources is not None:
        # No try/except here, unlike the disk-reading branch below: tree-sitter
        # is error-tolerant by construction (malformed syntax becomes an ERROR
        # node, never an exception) and node_text() decodes with
        # errors="replace", so parse_php_source() has nothing to catch for
        # already-in-memory content -- verified empirically against garbage
        # bytes (see tests/scanner/test_php_classes.py).
        for relative_file_path, content in sources.items():
            entries.extend(parse_php_source(content, relative_file_path))
        return entries

    for php_file in walk_module_source_files(module_root):
        relative_file_path = str(php_file.relative_to(module_root))
        try:
            entries.extend(parse_php_file(php_file, relative_file_path))
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
    return entries


def entry_to_dict(entry: PhpClassEntry) -> dict[str, Any]:
    """JSON-serializable form of one parsed class, for php_parse_cache.py's
    content-hash-keyed cache. Plain asdict() -- PhpClassEntry/PhpMethodEntry
    are both simple dataclasses, no custom types to handle."""
    return asdict(entry)


def entry_from_dict(data: dict[str, Any]) -> PhpClassEntry:
    """Inverse of entry_to_dict() -- reconstructs a PhpClassEntry (with its
    nested PhpMethodEntry list) from a cached row's JSON."""
    return PhpClassEntry(
        fqcn=data["fqcn"],
        namespace=data["namespace"],
        class_name=data["class_name"],
        kind=data["kind"],
        extends=data["extends"],
        implements=data["implements"],
        file_path=data["file_path"],
        start_line=data["start_line"],
        end_line=data["end_line"],
        methods=[PhpMethodEntry(**m) for m in data["methods"]],
        is_abstract=data["is_abstract"],
        consts=data["consts"],
        # Absent from entries cached before constructor dependencies were
        # parsed (migration 0056 clears the cache, this keeps an old row safe).
        constructor_dependencies=data.get("constructor_dependencies", []),
    )
