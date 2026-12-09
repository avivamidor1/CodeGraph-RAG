"""Pass 1: definitions, CONTAINS edges and scope tables.

Each Python file is parsed once with the Stage 1 parser, and its definitions come
from the chunker's own ``collect_definitions``, so every node's ID is exactly the
qualified name its chunks carry (``<locals>``, ``@2`` and all). Each file gets a
module node, even one with no module chunk (an empty ``__init__.py``).

CONTAINS edges go from each definition's parent (module, class or function) to
the definition, mirroring the chunker's ``parent_name``. Each node gets the IDs
of its chunks (every ``#partN``) from the chunks file.

The pass also fills a ``ScopeTable`` per module, class, function and method (see
``codegraph.graph.scopes``) and keeps each file's parse tree, for passes 2 and 3.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from tree_sitter import Node as TSNode

from codegraph.graph.schema import Node, Site
from codegraph.graph.scopes import (
    Binding,
    ScopeTable,
    collect_bindings,
    collect_parameters,
    first_parameter,
    literal_strings,
)
from codegraph.graph.store import NetworkXGraphStore
from codegraph.ingestion.chunk import Chunk, split_chunk_id
from codegraph.ingestion.files import SourceFile, is_test_path
from codegraph.ingestion.lines import split_lines
from codegraph.ingestion.parser import ParsedFile, parse_python
from codegraph.ingestion.python_chunker import (
    Definition,
    chunk_module_name,
    collect_definitions,
    is_private_name,
)

_STATIC_DECORATORS = frozenset({"staticmethod"})


@dataclass
class ModuleInfo:
    """A parsed Python file and the definitions found in it."""

    file: SourceFile
    module: str
    parsed: ParsedFile
    definitions: list[Definition]


@dataclass
class DefinitionsResult:
    """What pass 1 hands to passes 2 and 3."""

    store: NetworkXGraphStore
    modules: dict[str, ModuleInfo]  # by module name
    scopes: dict[str, ScopeTable]  # by node ID
    chunks_without_node: list[str] = field(default_factory=list)  # chunk IDs
    definitions_without_chunk: list[str] = field(default_factory=list)  # node IDs

    @property
    def complete(self) -> bool:
        """Every code chunk has a node and every definition node has chunks."""
        return not self.chunks_without_node and not self.definitions_without_chunk


def code_chunk_ids(chunks: Iterable[Chunk]) -> dict[str, tuple[str, ...]]:
    """Code chunks' IDs grouped by qualified name, parts in order."""
    grouped: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for chunk in chunks:
        if chunk.language != "python":
            continue
        _, part = split_chunk_id(chunk.chunk_id)
        grouped[chunk.qualified_name].append((part or 0, chunk.chunk_id))
    return {name: tuple(cid for _, cid in sorted(parts)) for name, parts in grouped.items()}


def build_definitions(
    files: Sequence[SourceFile],
    chunks: Iterable[Chunk],
    store: NetworkXGraphStore,
) -> DefinitionsResult:
    """Run pass 1 over the Python files, adding nodes and CONTAINS edges to ``store``."""
    chunk_ids = code_chunk_ids(chunks)
    result = DefinitionsResult(store=store, modules={}, scopes={})
    for file in files:
        if file.language != "python":
            continue
        info = _parse(file)
        if info.module in result.modules:
            other = result.modules[info.module].file.path
            raise ValueError(f"{file.path} and {other} are both module {info.module!r}")
        result.modules[info.module] = info
        _add_module(info, chunk_ids, result)

    names = {node.id for node in store.nodes()}
    result.chunks_without_node = sorted(
        cid for name, ids in chunk_ids.items() if name not in names for cid in ids
    )
    result.definitions_without_chunk = sorted(
        node.id for node in store.nodes() if node.kind != "module" and not node.chunk_ids
    )
    return result


def _parse(file: SourceFile) -> ModuleInfo:
    parsed = parse_python(file.read_bytes(), file.path)
    module = chunk_module_name(file)
    definitions = collect_definitions(parsed, module, test_file=is_test_path(file.path))
    return ModuleInfo(file=file, module=module, parsed=parsed, definitions=definitions)


def _add_module(
    info: ModuleInfo, chunk_ids: dict[str, tuple[str, ...]], result: DefinitionsResult
) -> None:
    file, module, store = info.file, info.module, result.store
    line_count = max(1, len(split_lines(info.parsed.source)))
    store.add_node(
        Node(
            id=module,
            kind="module",
            name=module.rsplit(".", 1)[-1],
            file_path=file.path,
            start_line=1,
            end_line=line_count,
            module=module,
            source_kind=file.source_kind,
            is_test=is_test_path(file.path),
            is_private=is_private_name(module.rsplit(".", 1)[-1]),
            chunk_ids=chunk_ids.get(module, ()),
        )
    )
    for definition in info.definitions:
        store.add_node(
            Node(
                id=definition.qualified_name,
                kind=definition.kind,
                name=definition.name,
                file_path=file.path,
                start_line=definition.start_line,
                end_line=definition.end_line,
                module=module,
                source_kind=file.source_kind,
                is_test=definition.is_test,
                is_private=definition.is_private,
                chunk_ids=chunk_ids.get(definition.qualified_name, ()),
            )
        )
        store.add_site(
            definition.parent_name,
            definition.qualified_name,
            "CONTAINS",
            Site(line=definition.start_line, rule="definition"),
        )
    _add_scopes(info, result.scopes)


def _add_scopes(info: ModuleInfo, scopes: dict[str, ScopeTable]) -> None:
    file, module = info.file, info.module
    definition_ids = {d.node.id: d.qualified_name for d in info.definitions}
    root = info.parsed.root
    module_table = ScopeTable(
        id=module, kind="module", module=module, file_path=file.path, parent=None, node=root
    )
    collect_bindings(root, module_table, definition_ids)
    module_table.all_names = _all_names(module_table)
    scopes[module] = module_table

    # Parents come before children, so a method's class table already exists.
    for definition in info.definitions:
        table = ScopeTable(
            id=definition.qualified_name,
            kind=definition.kind,
            module=module,
            file_path=file.path,
            parent=definition.parent_name,
            node=definition.node,
        )
        body = definition.node.child_by_field_name("body")
        if definition.kind == "class":
            if body is not None:
                collect_bindings(body, table, definition_ids)
        else:
            collect_parameters(definition.node, table)
            class_table = scopes.get(definition.parent_class or "")
            if definition.kind == "method" and not _is_static(definition):
                table.receiver = first_parameter(definition.node)
            on_attribute = None
            if class_table is not None and table.receiver is not None:
                on_attribute = _instance_attribute_recorder(class_table, table.receiver, table.id)
            if body is not None:
                collect_bindings(body, table, definition_ids, on_attribute=on_attribute)
        scopes[definition.qualified_name] = table


def _instance_attribute_recorder(
    class_table: ScopeTable, receiver: str, method: str
) -> Callable[[Binding, TSNode], None]:
    """Record ``self.x = ...`` in the class's table, noting the method it is in."""

    def record(binding: Binding, obj: TSNode) -> None:
        if obj.type == "identifier" and (obj.text or b"").decode() == receiver:
            binding.data["scope"] = method
            class_table.bind_attribute(binding)

    return record


def _is_static(definition: Definition) -> bool:
    return any(d.lstrip("@").strip() in _STATIC_DECORATORS for d in definition.decorators)


def _all_names(table: ScopeTable) -> tuple[str, ...] | None:
    """A module's ``__all__`` from literal assignments and ``+=``; None if absent or not literal."""
    names: tuple[str, ...] | None = None
    for binding in table.lookup("__all__"):
        if binding.kind != "assign":
            return None
        values = literal_strings(binding.value)
        if values is None:
            return None
        names = (names or ()) + values if binding.data.get("augmented") else values
    return names
