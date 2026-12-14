"""Sort TOML key entries while retaining parsed formatting items."""

import re
import struct
import tomllib
from collections.abc import Iterable
from datetime import datetime, time
from enum import StrEnum
from fnmatch import fnmatchcase
from functools import partial
from math import isnan
from typing import Literal, NamedTuple, cast

import tomlkit
from tomlkit.container import Container
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import (
    AoT,
    Array,
    Comment,
    Float,
    InlineTable,
    Integer,
    Item,
    Key,
    Null,
    String,
    Table,
    Whitespace,
)

type BodyEntry = tuple[Key | None, Item]
type SegmentKind = Literal["key", "table"]
type SortKey = tuple[tuple[int, str | tuple[int, str]], ...]
type ArrayScalar = String | Integer | Float

_NATURAL_PARTS = re.compile(r"(\d+)")
_VERSION_CHUNKS = re.compile(r"[0-9]+|_| |[^0-9_ ]+")
# line-width leaves an array on one line when expanding it would make it
# longer than this many times the line it occupies, so output stays linear
# in the input. A 16-column indent over one-digit values is about 8x.
_MAX_EXPANSION_RATIO = 16


class OrderMode(StrEnum):
    """Supported direct-key ordering modes."""

    NATURAL = "natural"
    ALPHA = "alpha"
    VERSION = "version"


class Scope(StrEnum):
    """Which segment kinds get sorted."""

    ALL = "all"
    TABLES = "tables"
    KEYS = "keys"


class Override(NamedTuple):
    """Ordering rules for the tables whose key path matches ``path``.

    ``path`` holds one ``fnmatch`` pattern per key segment, compared with
    ``fnmatchcase`` against the parsed logical key path, so ``*`` never
    crosses a segment boundary. ``first`` and ``last`` pin entries of the
    matched table by the leading segment of their key path; ``sort=False``
    keeps the unpinned entries of the matched table's own body in the order
    their leading key segments first appear.
    """

    path: tuple[str, ...]
    first: tuple[str, ...] = ()
    last: tuple[str, ...] = ()
    sort: bool = True


class ArrayOverride(NamedTuple):
    """Whether to sort string or number arrays matching a key-path pattern."""

    path: tuple[str, ...]
    sort: bool = True


class _ArrayElement(NamedTuple):
    """An array value and the trivia that moves with it."""

    value: ArrayScalar
    leading: list[Item]
    indent: Whitespace | None
    comma: Whitespace | None
    comment: Comment | None


class _TableMerge:
    """Track whether split declarations need a compatibility comparison."""

    def __init__(self, *, legacy: bool = False) -> None:
        self.legacy: bool = legacy
        self.changed: bool = False


def sort_toml(  # noqa: PLR0913
    source: str,
    order: OrderMode = OrderMode.NATURAL,
    scope: Scope = Scope.ALL,
    first: tuple[str, ...] = (),
    *,
    blank_lines: bool = False,
    grouped: bool = False,
    line_width: int | None = None,
    overrides: tuple[Override, ...] = (),
    array_overrides: tuple[ArrayOverride, ...] = (),
) -> str:
    """Return source with direct keys sorted recursively.

    Argument domains are the caller's responsibility; this function does not
    validate them at runtime. Pass ``source`` as a TOML string, ``order`` as an
    ``OrderMode``, ``scope`` as a ``Scope``, ``first`` as a tuple of strings,
    and ``blank_lines`` as a bool. ``line_width`` must be ``None`` or a positive
    integer excluding bool. Type annotations help typed callers, but do not
    enforce positivity or exclude bool from int. Behavior for arguments outside
    these domains is unspecified; no particular exception is guaranteed.
    The CLI validates its own flag and configuration inputs separately. TOML
    parsing errors still propagate from the parser.

    ``first`` pins top-level entries whose leading key segment matches a
    listed name, in listed order, ahead of their sorted siblings; it never
    applies inside nested tables. ``grouped`` limits direct-key sorting to
    blank-line-separated groups. ``blank_lines`` keeps one blank line before
    each table header and between groups when grouped sorting is enabled.
    ``line_width`` expands single-line arrays whose rendered line is wider
    than the given column count. ``None`` disables line-width expansion.
    ``overrides`` applies per-path ordering rules to tables and
    ``array_overrides`` does the same for array values. The last match wins
    as a whole. No override matches the document root, where ``first`` applies.
    """
    # A trailing lone "\r" is invalid TOML; appending "\n" would turn it into
    # a valid CRLF line instead of letting the parser reject it.
    if source and not source.endswith(("\n", "\r")):
        source += "\n"
    document = tomlkit.parse(source)
    sort_document = partial(
        _sort_document,
        order=order,
        scope=scope,
        first=first,
        blank_lines=blank_lines,
        grouped=grouped,
        line_width=line_width,
        overrides=overrides,
    )
    merge = _TableMerge()
    sort_document(document, table_merge=merge)
    if merge.changed:
        # Keep the prior output when it already met the round-trip contract.
        # Ordinary documents do not need any extra parsing or sorting.
        result = tomlkit.dumps(document)
        try:
            previous = tomlkit.parse(source)
            legacy = _TableMerge(legacy=True)
            sort_document(previous, table_merge=legacy)
            previous_result = tomlkit.dumps(previous)
            if previous_result != result and _same_source_data(
                source, previous_result, result
            ):
                reparsed = tomlkit.parse(previous_result)
                sort_document(reparsed, table_merge=legacy)
                if tomlkit.dumps(reparsed) == previous_result:
                    document = reparsed
        except TOMLKitError:
            pass  # The prior render can be invalid when a split declaration moves.

    if scope is not Scope.TABLES and any(rule.sort for rule in array_overrides):
        # This deliberate data reorder follows the table round-trip comparison.
        _sort_configured_arrays(document, order, array_overrides)
    return tomlkit.dumps(document)


def _keep_last_array_elements(container: Container, seen: set[int]) -> bool:
    """Undo early references to later elements inserted by tomlkit 0.15.0.

    A validation pass can append the exact same Table object to an earlier
    fragment while still leaving its own declaration in the parsed body.
    Walk declarations backward to keep the original occurrence.
    """
    changed = False
    for _, item in reversed(container.body):
        if isinstance(item, Table):
            changed |= _keep_last_array_elements(item.value, seen)
        elif isinstance(item, AoT):
            elements: list[Table] = []
            for table in reversed(item.body):
                if id(table) in seen:
                    continue
                seen.add(id(table))
                changed |= _keep_last_array_elements(table.value, seen)
                elements.append(table)
            if len(elements) != len(item.body):
                del item[:]
                _extend_array_of_tables(item, reversed(elements))
                changed = True
    return changed


def _same_source_data(before: str, after: str, corrected: str) -> bool:
    """Compare the data of two renders independently of their table layout."""
    try:
        original = tomllib.loads(before)
    except tomllib.TOMLDecodeError:
        # Use the formatter's parser for newer syntax. A split source's
        # proxy can fail to unwrap even though both rendered forms are valid.
        try:
            original = tomlkit.parse(before).unwrap()
        except TOMLKitError:
            original = tomlkit.parse(corrected).unwrap()
        return _same_data(original, tomlkit.parse(after).unwrap())
    try:
        return _same_data(original, tomllib.loads(after))
    except tomllib.TOMLDecodeError:
        return False


def _same_data(before: object, after: object) -> bool:
    """Compare TOML data, including ordered arrays, types, and special floats."""
    if type(before) is not type(after):
        return False
    if isinstance(before, dict) and isinstance(after, dict):
        old = cast("dict[str, object]", before)
        new = cast("dict[str, object]", after)
        return old.keys() == new.keys() and all(
            _same_data(value, new[key]) for key, value in old.items()
        )
    if isinstance(before, list) and isinstance(after, list):
        old_items = cast("list[object]", before)
        new_items = cast("list[object]", after)
        return len(old_items) == len(new_items) and all(
            _same_data(a, b) for a, b in zip(old_items, new_items, strict=True)
        )
    if isinstance(before, float) and isinstance(after, float):
        return struct.pack(">d", before) == struct.pack(">d", after)
    if isinstance(before, datetime | time) and isinstance(after, datetime | time):
        return before.isoformat() == after.isoformat()
    return before == after


def _sort_document(  # noqa: PLR0913
    container: Container,
    order: OrderMode,
    scope: Scope = Scope.ALL,
    first: tuple[str, ...] = (),
    *,
    blank_lines: bool = False,
    grouped: bool = False,
    line_width: int | None = None,
    overrides: tuple[Override, ...] = (),
    table_merge: _TableMerge | None = None,
) -> None:
    """Sort a container's tree, then restore key-to-index map consistency.

    ``_sort_container`` reorders and splices bodies throughout the tree
    (slice assignment, sibling-table merges, comment re-attachment), all of
    which bypass tomlkit's private ``_map`` bookkeeping. A mutation made
    while restoring one container's comment attachment can delete entries
    from an already-visited descendant's body, so rebuilding each
    container's map inline during the recursive sort is not safe: the
    rebuild has to run once, after every mutation in the tree is done.
    Blank-line normalization also adds and drops body entries, so it has to
    run before that rebuild for the same reason.

    Array expansion runs after spacing normalization so the measured width
    is the width the normalized array actually renders at.
    """
    merge = table_merge or _TableMerge()
    if not merge.legacy:
        merge.changed |= _keep_last_array_elements(container, set())
    _sort_container(
        container,
        order,
        scope,
        Override((), first),
        overrides=overrides,
        path=(),
        table_merge=merge,
        grouped=grouped,
    )
    _normalize_inline_array_whitespace(container)
    if line_width is not None:
        _expand_wide_arrays(container, line_width)
    if blank_lines:
        _normalize_blank_lines(
            container, separate_first=False, followed=False, grouped=grouped
        )
    _restore_maps(container)


def _normalize_inline_array_whitespace(container: Container) -> None:
    """Use one edge space in every non-empty single-line array."""
    for _, item in container.body:
        match item:
            case Array() as array:
                for value in cast("list[Item]", array):
                    _normalize_inline_array_item(value)
                _normalize_array_spacing(array)
            case InlineTable():
                _normalize_inline_array_whitespace(item.value)
            case Table():
                _normalize_inline_array_whitespace(item.value)
            case AoT():
                for table in item.body:
                    _normalize_inline_array_whitespace(table.value)
            case _:
                continue


def _sort_configured_arrays(
    container: Container,
    order: OrderMode,
    overrides: tuple[ArrayOverride, ...],
    path: tuple[str, ...] = (),
) -> None:
    """Sort matching named arrays through tables, including dotted wrappers."""
    for key, item in container.body:
        if key is None:
            continue
        child_path = (*path, key.key)
        if isinstance(item, Array) and len(item) > 1:
            rule = _match_override(overrides, child_path)
            if rule is not None and rule.sort:
                _sort_array_values(item, order)
        _visit_array_descendants(item, order, overrides, child_path)


def _visit_array_descendants(
    item: Item,
    order: OrderMode,
    overrides: tuple[ArrayOverride, ...],
    path: tuple[str, ...],
) -> None:
    """Reach named child arrays without adding path segments for array elements."""
    match item:
        case Table() | InlineTable():
            _sort_configured_arrays(item.value, order, overrides, path)
        case AoT():
            for table in item.body:
                _sort_configured_arrays(table.value, order, overrides, path)
        case Array():
            for value in cast("list[Item]", item):
                _visit_array_descendants(value, order, overrides, path)
        case _:
            pass


def _sort_array_values(array: Array, order: OrderMode) -> None:
    """Sort homogeneous scalar values while carrying their associated comments."""
    newline = _array_linesep(array)
    layout = _array_elements(array, newline)
    if layout is None:
        return
    elements, tail, trailing_comma = layout
    if all(isinstance(element.value, String) for element in elements):
        ordered = sorted(
            elements, key=lambda element: _sort_key(str(element.value), order)
        )
    elif all(not isinstance(element.value, String) for element in elements):
        ordered = sorted(elements, key=_number_array_key)
    else:
        return
    if all(before is after for before, after in zip(elements, ordered, strict=True)):
        return

    items: list[Item] = []
    last = len(ordered) - 1
    for index, element in enumerate(ordered):
        array[index] = element.value
        items.extend(
            _render_array_element(element, comma_needed=index < last or trailing_comma)
        )
    items.extend(tail)

    # The indexed assignments update the backing list. Rebuild its render groups.
    _replace_array_layout(array, _preserve_array_comment_lines(items, newline))


def _render_array_element(element: _ArrayElement, *, comma_needed: bool) -> list[Item]:
    """Carry value trivia while putting exactly one comma at each required position."""
    items = list(element.leading)
    if element.indent is not None:
        # A comma on a line after a comment can be reported as indentation.
        items.append(Whitespace(element.indent.as_string().replace(",", "")))
    items.append(element.value)
    if comma_needed:
        items.append(element.comma or Whitespace(","))
    if element.comment is not None:
        items.append(element.comment)
    if not comma_needed and element.comma is not None:
        spacing = element.comma.as_string().replace(",", "")
        if spacing:
            items.append(Whitespace(spacing))
    return items


def _number_array_key(element: _ArrayElement) -> tuple[bool, int | float]:
    """Place NaNs after all other numbers without changing their relative order."""
    number = cast("int | float", element.value)
    if isinstance(number, float) and isnan(number):
        return True, 0
    return False, number


def _array_elements(
    array: Array, newline: str
) -> tuple[list[_ArrayElement], list[Item], bool] | None:
    """Assign leading comments to the following value and retain footer trivia."""
    elements: list[_ArrayElement] = []
    trivia: list[Item] = []
    trailing_comma = False
    groups = array._value  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    for group in groups:
        value = group.value
        if isinstance(value, String | Integer | Float):
            leading = trivia
            trivia = []
            comma, comment = group.comma, group.comment
            if comma is not None and comment is not None and "\n" in comma.as_string():
                # A comment on a separate comma line leads the following value.
                trivia = [Whitespace(comma.as_string().replace(",", "")), comment]
                comma, comment = Whitespace(","), None
            elements.append(_ArrayElement(value, leading, group.indent, comma, comment))
            trailing_comma = comma is not None
        elif value is None or isinstance(value, Null):
            spacing = group.indent.as_string() if group.indent is not None else ""
            trailing_comma |= "," in spacing or group.comma is not None
            spacing = spacing.replace(",", "")
            if group.comment is not None and "\n" not in spacing:
                spacing = newline + spacing
            if spacing:
                trivia.append(Whitespace(spacing))
            if group.comment is not None:
                trivia.append(group.comment)
        else:
            return None
    return elements, trivia, trailing_comma


def _array_linesep(array: Array) -> str:
    """Reuse a line ending from the array's layout when a comment needs one."""
    items = array._iter_items()  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    for item in items:
        if isinstance(item, Whitespace) and "\n" in item.as_string():
            return "\r\n" if "\r\n" in item.as_string() else "\n"
    return _header_linesep(array, "\n")


def _preserve_array_comment_lines(items: list[Item], newline: str) -> list[Item]:
    """Keep a moved comment from consuming the next token or closing bracket."""
    rebuilt: list[Item] = []
    after_comment = False
    for item in items:
        if after_comment and not (
            isinstance(item, Whitespace) and "\n" in item.as_string()
        ):
            rebuilt.append(Whitespace(newline))
        rebuilt.append(item)
        after_comment = isinstance(item, Comment) and not item.as_string().endswith(
            "\n"
        )
    if after_comment:
        rebuilt.append(Whitespace(newline))
    return rebuilt


def _normalize_inline_array_item(item: Item) -> None:
    """Normalize an array nested inside another array."""
    match item:
        case Array() as array:
            for value in cast("list[Item]", array):
                _normalize_inline_array_item(value)
            _normalize_array_spacing(array)
        case InlineTable():
            _normalize_inline_array_whitespace(item.value)
        case _:
            pass


def _normalize_array_spacing(array: Array) -> None:
    """Set edge and separator spaces without changing an array's contents.

    Whitespace between an array's values carries the commas, so the run is
    rebuilt rather than edited: every separator renders as ``", "`` and each
    edge as one space. A trailing comma keeps its position at the end. Only
    single-line arrays qualify, which is also what keeps this safe against
    comments: a ``#`` runs to end of line, so a comment inside an array
    always forces the closing bracket onto another line.
    """
    if not array or "\n" in array.as_string():
        return

    rebuilt: list[Item] = [Whitespace(" ")]
    separator_pending = False
    items = array._iter_items()  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    for item in items:
        if isinstance(item, Whitespace):
            separator_pending = separator_pending or "," in item.s
            continue
        if separator_pending:
            rebuilt.extend((Whitespace(","), Whitespace(" ")))
            separator_pending = False
        rebuilt.append(item)
    if separator_pending:
        rebuilt.append(Whitespace(","))
    rebuilt.append(Whitespace(" "))
    _replace_array_layout(array, rebuilt)


def _replace_array_layout(array: Array, items: list[Item]) -> None:
    """Update the grouped rendering items and their index map."""
    array._value = (  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
        array._group_values(  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
            items,
        )
    )
    _ = array._reindex()  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001


def _expand_wide_arrays(
    container: Container, line_width: int, prefix: str = ""
) -> None:
    """Expand every single-line array whose own line exceeds ``line_width``.

    Only an array that is the direct value of a key gets measured, because
    only that array occupies a line of its own. Arrays nested inside another
    array or an inline table share their parent's line and are left alone,
    and an array already spanning several lines is never rejoined, so a
    single expanding pass reaches a fixed point. An empty array is skipped
    because expanding it cannot make its line any shorter.

    ``prefix`` carries the leading segments of a dotted key. A dotted
    key-value parses as a ``Table`` wrapper that renders no header of its
    own, so ``a.b = [...]`` reaches this walk as key ``b`` one level down and
    would otherwise be measured two columns short.
    """
    for key, item in container.body:
        match item:
            case Array() as array if key is not None and array:
                width = _rendered_width(prefix, key, array)
                if width <= line_width:
                    continue
                # The line's lead (indent, key, separator) stays as it is.
                expanded = width - len(array.as_string()) + _expanded_length(array)
                if expanded <= _MAX_EXPANSION_RATIO * width:
                    _expand_array(array)
            case Table() if key is not None and key.is_dotted():
                _expand_wide_arrays(
                    item.value, line_width, f"{prefix}{key.as_string()}."
                )
            case Table():
                _expand_wide_arrays(item.value, line_width)
            case AoT():
                for table in item.body:
                    _expand_wide_arrays(table.value, line_width)
            case _:
                continue


def _expand_array(array: Array) -> None:
    r"""Lay an array out one value per line, in that line's own ending.

    tomlkit's ``Array.multiline(True)`` is not usable here: its renderer
    hard-codes "\n", so a CRLF document comes back with bare LF inside every
    expanded array, and the CLI's mixed-ending path hands such a document
    straight through. Building the whitespace run instead reproduces exactly
    what tomlkit parses a multi-line array into, with the ending the source
    actually uses. The ending comes from the array's own trivia rather than
    an enclosing wrapper, which is what keeps a dotted key-value correct:
    the wrapper's trail is a bare newline while the value carries the CRLF.
    """
    newline = "\r\n" if array.trivia.trail.endswith("\r\n") else "\n"
    indent = array.trivia.indent
    rebuilt: list[Item] = []
    items = array._iter_items()  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    for item in items:
        if isinstance(item, Whitespace):
            continue
        rebuilt.extend((Whitespace(f"{newline}{indent}    "), item, Whitespace(",")))
    rebuilt.append(Whitespace(f"{newline}{indent}"))
    _replace_array_layout(array, rebuilt)


def _expanded_length(array: Array) -> int:
    """Return the length of the text ``_expand_array`` would give ``array``.

    Every value gains a line break, the array's indent plus four spaces, and
    a comma, so a deep indent over many short values multiplies the array's
    size. The caller compares this with the line the array occupies now.
    """
    newline = 2 if array.trivia.trail.endswith("\r\n") else 1
    indent = len(array.trivia.indent)
    items = array._iter_items()  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    values = [item for item in items if not isinstance(item, Whitespace)]
    per_value = newline + indent + len("    ,")
    brackets = len("[]")
    return (
        brackets
        + sum(len(value.as_string()) + per_value for value in values)
        + newline
        + indent
    )


def _rendered_width(prefix: str, key: Key, array: Array) -> int:
    """Measure an array's line, excluding any comment trailing the value.

    The trailing comment is excluded deliberately: expanding the array moves
    the comment but cannot shorten it, so counting it would expand arrays
    that the expansion could not bring under the limit. The indent sits on
    the innermost item even for a dotted key, so it leads the whole line.
    """
    rendered = array.as_string()
    if "\n" in rendered:
        return 0
    return len(array.trivia.indent + prefix + key.as_string() + key.sep + rendered)


def _normalize_blank_lines(
    container: Container,
    *,
    separate_first: bool,
    followed: bool,
    linesep: str = "\n",
    grouped: bool = False,
) -> None:
    """Normalize blank lines around table declarations and key groups.

    Each boundary's blank line has exactly one owner, so no boundary can end
    up doubled or empty. A separator before a table header belongs to this
    body when the preceding entry is a key here; otherwise the preceding
    declaration's own deepest body tail supplies it -- which is where tomlkit
    parses it, and what ``followed`` reports since the local body cannot see
    its successors. ``separate_first`` covers the one boundary a body's first
    entry can own: the header line this container renders directly above it. A
    super table renders no header and the document has nothing above its first
    line, so neither owns that boundary.

    Comments keep their order and attachment; only ``Whitespace`` entries are
    rewritten, so blank lines inside multi-line string values (parsed as part
    of the value, not as trivia) are untouched.

    ``linesep`` is the ending to write when a boundary has no trivia of its own
    to copy: an empty table's body holds nothing, so the ending of the header
    that declared it is the only nearby evidence.
    """
    body = container.body
    last = max(
        (index for index, (key, _) in enumerate(body) if key is not None), default=-1
    )
    result: list[BodyEntry] = []
    run: list[BodyEntry] = []
    after_declaration = False

    for index, entry in enumerate(body):
        key, item = entry
        if key is None:
            run.append(entry)
            continue
        # A dotted key parses as a Table but renders as one key line, so it
        # separates like a key, not like a header.
        declaration = isinstance(item, Table | AoT) and not key.is_dotted()
        separate = (
            declaration and not after_declaration and (bool(result) or separate_first)
        )
        if grouped and result and not declaration and not after_declaration:
            boundary = _key_group_boundary(run)
            if boundary is not None:
                result.extend(
                    _rebuild_run(
                        run[:boundary],
                        separate=False,
                        previous=result,
                        fallback=linesep,
                    )
                )
                run = run[boundary:]
                separate = True
        result.extend(
            _rebuild_run(run, separate=separate, previous=result, fallback=linesep)
        )
        run = []
        result.append(entry)
        if declaration:
            _normalize_children(
                item,
                followed=index < last or followed,
                linesep=linesep,
                grouped=grouped,
            )
        after_declaration = declaration

    result.extend(
        _rebuild_run(
            run,
            separate=followed and not after_declaration,
            previous=result,
            fallback=linesep,
        )
    )
    body[:] = result


def _normalize_children(
    item: Item, *, followed: bool, linesep: str, grouped: bool
) -> None:
    """Normalize the bodies a declaration owns, tracking rendered neighbours."""
    match item:
        case Table():
            _normalize_blank_lines(
                item.value,
                separate_first=not item.is_super_table(),
                followed=followed,
                linesep=_header_linesep(item, linesep),
                grouped=grouped,
            )
        case AoT():
            for index, table in enumerate(item.body):
                _normalize_blank_lines(
                    table.value,
                    separate_first=True,
                    followed=index < len(item.body) - 1 or followed,
                    linesep=_header_linesep(table, linesep),
                    grouped=grouped,
                )
        case _:
            pass


def _header_linesep(item: Item, fallback: str) -> str:
    """Return the line ending of a declaration's own header line."""
    trail = item.trivia.trail
    if trail.endswith("\r\n"):
        return "\r\n"
    if trail.endswith("\n"):
        return "\n"
    return fallback


def _rebuild_run(
    run: list[BodyEntry], *, separate: bool, previous: list[BodyEntry], fallback: str
) -> list[BodyEntry]:
    """Drop a trivia run's whitespace, optionally re-adding one leading blank line."""
    comments = [entry for entry in run if not isinstance(entry[1], Whitespace)]
    if not separate:
        return comments
    return [(None, Whitespace(_run_linesep(run, previous, fallback))), *comments]


def _run_linesep(run: list[BodyEntry], previous: list[BodyEntry], fallback: str) -> str:
    """Reuse a neighbouring line ending so a CRLF source keeps CRLF blank lines."""
    endings = [item.as_string() for _, item in run if isinstance(item, Whitespace)]
    if previous:
        endings.append(_entry_trail(previous[-1][1]))
    if any("\r\n" in ending for ending in endings):
        return "\r\n"
    # An empty body offers no evidence at all; fall back to the enclosing
    # declaration's header ending rather than assuming LF.
    return "\n" if any(ending.endswith("\n") for ending in endings) else fallback


def _entry_trail(item: Item) -> str:
    """Return the trail of the last line an entry renders.

    A dotted key-value parses as a ``Table`` wrapper whose own trail is a bare
    newline, while the ending that actually renders belongs to the value nested
    inside it -- reading the wrapper would report LF for a CRLF line.
    """
    if isinstance(item, Whitespace):
        return item.as_string()
    if isinstance(item, Table):
        container = _trailing_container(item.value)
        if container is not None and container.body:
            return _entry_trail(container.body[-1][1])
    return item.trivia.trail


def _restore_maps(container: Container) -> None:
    """Rebuild this container's map and recurse into every descendant table."""
    _rebuild_map(container)
    for _, item in container.body:
        match item:
            case Table():
                _restore_maps(item.value)
            case AoT():
                for table in item.body:
                    _restore_maps(table.value)
            case _:
                continue


def _sort_container(  # noqa: PLR0913
    container: Container,
    order: OrderMode,
    scope: Scope,
    rules: Override,
    *,
    overrides: tuple[Override, ...],
    path: tuple[str, ...],
    table_merge: _TableMerge,
    grouped: bool,
) -> None:
    """Sort direct key segments and then visit descendant table containers.

    ``rules`` orders this container's own body; each child table at
    ``(*path, key)`` gets the last override matching that path, or none.
    """
    container.body[:] = _sort_segments(
        container.body, order, scope, rules, table_merge, grouped=grouped
    )

    for key, item in container.body:
        if key is None or not isinstance(item, Table | AoT):
            continue
        child_path = (*path, key.key)
        child_rules = _match_override(overrides, child_path) or Override(child_path)
        children = [item] if isinstance(item, Table) else item.body
        for child in children:
            _sort_container(
                child.value,
                order,
                scope,
                child_rules,
                overrides=overrides,
                path=child_path,
                table_merge=table_merge,
                grouped=grouped,
            )

    container.body[:] = _restore_comment_attachment(container.body)


def _match_override[Rule: Override | ArrayOverride](
    overrides: tuple[Rule, ...], path: tuple[str, ...]
) -> Rule | None:
    """Return the last override whose segment patterns match ``path``."""
    for override in reversed(overrides):
        if len(override.path) == len(path) and all(
            fnmatchcase(segment, pattern)
            for segment, pattern in zip(path, override.path, strict=True)
        ):
            return override
    return None


def _rebuild_map(container: Container) -> None:
    """Rebuild a container's key-to-index map to match its current body.

    Sorting reorders ``body`` via direct slice assignment and splicing,
    which bypasses tomlkit's ``append``/``_raw_append`` bookkeeping that
    keeps the private ``_map`` in sync. Left stale, key lookups on the live
    document (e.g. ``doc['a']``) resolve through the old index and return
    whatever entry now occupies that slot. This mirrors ``_raw_append``'s
    map bookkeeping: a repeated key (out-of-order tables) collects a tuple
    of every index it occupies instead of a single int.
    """
    new_map: dict[Key, int | tuple[int, ...]] = {}
    for index, (key, _) in enumerate(container.body):
        if key is None:
            continue
        existing = new_map.get(key)
        if existing is None:
            new_map[key] = index
        elif isinstance(existing, tuple):
            new_map[key] = (*existing, index)
        else:
            new_map[key] = (existing, index)
    container._map = new_map  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001


def _sort_segments(  # noqa: PLR0913
    entries: list[BodyEntry],
    order: OrderMode,
    scope: Scope,
    rules: Override,
    table_merge: _TableMerge,
    *,
    grouped: bool,
) -> list[BodyEntry]:
    """Sort direct keys and sibling tables without crossing their boundaries."""
    sorted_entries: list[BodyEntry] = []
    segment: list[BodyEntry] = []
    segment_kind: SegmentKind | None = None

    def flush(segment: list[BodyEntry], kind: SegmentKind | None) -> list[BodyEntry]:
        skip = (kind == "key" and scope is Scope.TABLES) or (
            kind == "table" and scope is Scope.KEYS
        )
        if skip:
            return segment
        if grouped and kind == "key":
            return _sort_key_groups(segment, order, rules, table_merge)
        return _sort_segment(segment, order, rules, table_merge)

    for entry in entries:
        key, item = entry
        match item:
            case Table() | AoT() if key is None or not key.is_dotted():
                if segment_kind == "key":
                    # The key segment's trailing comment run annotates the
                    # upcoming table header; carry it into the table segment
                    # so it travels as that table's leading-comment group.
                    tail = len(segment)
                    while tail and segment[tail - 1][0] is None:
                        tail -= 1
                    kept, carried = _split_before_first_comment(segment[tail:])
                    segment = [*segment[:tail], *kept]
                    sorted_entries.extend(flush(segment, segment_kind))
                    segment = carried
                segment.append(entry)
                segment_kind = "table"
            case _:
                if key is not None and segment_kind == "table":
                    sorted_entries.extend(flush(segment, segment_kind))
                    segment = []
                segment.append(entry)
                if key is not None:
                    segment_kind = "key"

    sorted_entries.extend(flush(segment, segment_kind))
    return sorted_entries


def _key_group_boundary(trivia: list[BodyEntry]) -> int | None:
    """Find the last blank run separating one key from the next key's heading."""
    start = 0
    boundary = None
    for index, (_, item) in enumerate(trivia):
        if not isinstance(item, Whitespace):
            start = index + 1
        elif "\n" in item.as_string():
            boundary = start
    return boundary


def _sort_key_groups(
    entries: list[BodyEntry],
    order: OrderMode,
    rules: Override,
    table_merge: _TableMerge,
) -> list[BodyEntry]:
    """Sort each key group and keep its leading trivia in place."""
    result: list[BodyEntry] = []
    start = 0
    previous_key: int | None = None

    def emit(end: int) -> None:
        group = entries[start:end]
        first_key = next(
            (index for index, (key, _) in enumerate(group) if key is not None),
            len(group),
        )
        result.extend(group[:first_key])
        result.extend(_sort_segment(group[first_key:], order, rules, table_merge))

    for index, (key, _) in enumerate(entries):
        if key is None:
            continue
        if previous_key is not None:
            boundary = _key_group_boundary(entries[previous_key + 1 : index])
            if boundary is not None:
                end = previous_key + 1 + boundary
                emit(end)
                start = end
        previous_key = index
    emit(len(entries))
    return result


def _sort_segment(
    entries: list[BodyEntry],
    order: OrderMode,
    rules: Override,
    table_merge: _TableMerge,
) -> list[BodyEntry]:
    """Move leading comments with keys while keeping whitespace after prior keys.

    ``rules.first`` names rank ahead of unpinned entries and ``rules.last``
    names behind them. With ``rules.sort`` false, entries order by where
    their leading key segment first appears in ``entries``, after the
    parent's table merge. Entries that share a leading segment are pieces of one child
    table, so they stay adjacent and keep the order sorting gives them:
    tomlkit reparses separated or reordered pieces into a different shape.
    Merging and comment hoisting run as they do for a sorted body.
    """
    entries = _hoist_header_comments(entries)
    leading: list[BodyEntry] = []
    pending: list[BodyEntry] = []
    groups: list[tuple[tuple[str, ...], list[BodyEntry]]] = []

    for entry in entries:
        key, item = entry
        if key is None:
            pending.append(entry)
            continue

        whitespace, comments = _split_before_first_comment(pending)
        pending = []
        if groups:
            groups[-1][1].extend(whitespace)
        else:
            leading.extend(whitespace)
        groups.append((_key_path(key, item), [*comments, entry]))

    groups = _merge_sibling_tables(groups, table_merge)
    unpinned = len(rules.first)
    pin_rank = {name: unpinned + 1 + rank for rank, name in enumerate(rules.last)}
    pin_rank.update({name: rank for rank, name in enumerate(rules.first)})
    appearance: dict[str, int] = {}
    for path, _ in groups:
        if path[0] not in appearance:
            appearance[path[0]] = len(appearance)
    sorted_groups = sorted(
        groups,
        key=lambda group: (
            pin_rank.get(group[0][0], unpinned),
            0 if rules.sort else appearance[group[0][0]],
            _path_sort_key(group[0], order),
        ),
    )
    return [
        *leading,
        *(entry for _, group in sorted_groups for entry in group),
        *pending,
    ]


def _merge_sibling_tables(
    groups: list[tuple[tuple[str, ...], list[BodyEntry]]],
    table_merge: _TableMerge,
) -> list[tuple[tuple[str, ...], list[BodyEntry]]]:
    """Fold duplicate-key sibling table entries into a single body entry.

    ``[a.y] … [b] … [a.x]`` parses as two body entries keyed ``a``. Sorting
    them as separate entries is never idempotent: reparsing the output merges
    them into one super table whose children then sort together, so pass 2
    could interleave children across the pass-1 entry boundary. Merging here
    makes pass 1 produce the shape a reparse would.
    """
    merged: list[tuple[tuple[str, ...], list[BodyEntry]]] = []
    indexes: dict[str, int] = {}

    for path, entries in groups:
        key, item = entries[-1]
        if key is None or key.is_dotted() or not isinstance(item, Table | AoT):
            merged.append((path, entries))
            continue

        if table_merge.legacy and isinstance(item, AoT):
            merged.append((path, entries))
            continue

        index = indexes.get(key.key)
        if index is not None:
            _, dest_item = merged[index][1][-1]
            if isinstance(dest_item, AoT) and _merge_array_of_tables_piece(
                dest_item, item, entries[:-1], table_merge
            ):
                continue
            if (
                isinstance(dest_item, Table)
                and isinstance(item, Table)
                and (dest_item.is_super_table() or item.is_super_table())
            ):
                if item.is_super_table():
                    dest_entries = merged[index][1]
                    if (
                        not table_merge.legacy
                        and dest_item.is_super_table()
                        and len(dest_entries) > 1
                    ):
                        _attach_to_first_declaration(dest_item.value, dest_entries[:-1])
                        del dest_entries[:-1]
                        table_merge.changed = True
                    _splice_super_table(dest_item, item, entries[:-1], table_merge)
                else:
                    # The concrete table owns the header; fold the super in.
                    _splice_super_table(
                        item,
                        dest_item,
                        merged[index][1][:-1],
                        table_merge,
                        earlier=True,
                    )
                    merged[index] = (path, entries)
                surviving = merged[index][1]
                merged[index] = (_key_path(key, surviving[-1][1]), surviving)
                continue

        indexes[key.key] = len(merged)
        merged.append((path, entries))
    return merged


def _merge_array_of_tables_piece(
    dest: AoT, src: Table | AoT, comments: list[BodyEntry], table_merge: _TableMerge
) -> bool:
    """Append elements or attach a later child to the preceding element."""
    if isinstance(src, AoT):
        if dest.body:
            # Sink this trivia only after the previous element's child sort.
            dest.body[-1].value.body.extend(comments)
        _extend_array_of_tables(dest, src.body)
    elif src.is_super_table() and dest.body:
        _splice_super_table(dest.body[-1], src, comments, table_merge)
    else:
        return False
    table_merge.changed = True
    return True


def _extend_array_of_tables(dest: AoT, tables: Iterable[Table]) -> None:
    """Keep both tomlkit lists in sync without changing existing indentation."""
    for table in tables:
        indent = table.trivia.indent
        dest.insert(len(dest), table)
        table.trivia.indent = indent


def _splice_super_table(
    dest: Table,
    src: Table,
    comments: list[BodyEntry],
    table_merge: _TableMerge,
    *,
    earlier: bool = False,
) -> None:
    """Move src's body (with its hoisted leading comments) under dest.

    Descends the shared single-child super-table chain so the splice happens
    at the first level where the chains diverge, keeping each comment
    directly above the concrete header it annotates. Duplicates created at a
    deeper level are folded when that container's segment is sorted.
    """
    if earlier and not table_merge.legacy:
        table_merge.changed = True
        _prepend_declarations(dest.value, src.value, comments)
        return

    while True:
        children = [entry for entry in src.value.body if entry[0] is not None]
        if len(children) != 1:
            break
        child_key, child_item = children[0]
        if not isinstance(child_item, Table) or not child_item.is_super_table():
            break
        existing = _splice_target(dest.value, child_key, table_merge)
        if not isinstance(existing, Table) or not existing.is_super_table():
            break
        dest, src = existing, child_item
    if comments and not table_merge.legacy:
        _attach_to_first_declaration(src.value, comments)
        table_merge.changed = True
        comments = []
    dest.value.body.extend([*comments, *src.value.body])


def _splice_target(
    dest: Container, child_key: Key | None, table_merge: _TableMerge
) -> Item | None:
    """Find a splice target in source order, outside dotted key wrappers."""
    previous = None
    latest = None
    latest_index = last_header = -1
    for index, (key, child) in enumerate(dest.body):
        if key is None:
            continue
        if not key.is_dotted() and isinstance(child, Table | AoT):
            last_header = index
            if key == child_key:
                latest = child
                latest_index = index
        if previous is None and key == child_key and isinstance(child, Table):
            previous = child
    table_merge.changed |= previous is not latest
    if table_merge.legacy:
        return previous
    if (
        isinstance(latest, Table)
        and latest.is_super_table()
        and latest_index < last_header
    ):
        # Hold the next sibling's comment at this level before extending the tail.
        run = _pop_trailing_comment_run(latest.value)
        table_merge.changed |= bool(run)
        dest.body[latest_index + 1 : latest_index + 1] = run
    return latest


def _prepend_declarations(
    dest: Container, src: Container, comments: list[BodyEntry]
) -> None:
    """Keep declarations from an earlier piece ahead of later ones."""
    body = dest.body
    start = next(
        (
            index
            for index, (key, item) in enumerate(body)
            if key is not None and not key.is_dotted() and isinstance(item, Table | AoT)
        ),
        len(body),
    )
    if start < len(body):
        # Leave the next header's comments with it.
        trivia_start = start
        while trivia_start and body[trivia_start - 1][0] is None:
            trivia_start -= 1
        spaces, _ = _split_before_first_comment(body[trivia_start:start])
        start = trivia_start + len(spaces)
    if comments:
        _attach_to_first_declaration(src, comments)
    body[start:start] = src.body


def _attach_to_first_declaration(
    container: Container, comments: list[BodyEntry]
) -> None:
    """Put comments next to the first header inside implicit table wrappers."""
    while True:
        first = next((item for key, item in container.body if key is not None), None)
        if not isinstance(first, Table) or not first.is_super_table():
            container.body[:0] = comments
            return
        container = first.value


def _split_before_first_comment(
    trivia: list[BodyEntry],
) -> tuple[list[BodyEntry], list[BodyEntry]]:
    """Split a trivia run at its first comment, keeping the interleaved order."""
    first_comment = next(
        (i for i, (_, item) in enumerate(trivia) if not isinstance(item, Whitespace)),
        len(trivia),
    )
    return trivia[:first_comment], trivia[first_comment:]


def _hoist_header_comments(entries: list[BodyEntry]) -> list[BodyEntry]:
    """Splice each table's trailing comment run in front of the next sibling.

    A standalone comment written directly above a ``[table]`` or ``[[aot]]``
    header is parsed into the tail of the previous declaration's body, so
    reordering siblings would strand it. Hoisting it to the segment level lets
    it travel as the next declaration's leading-comment group. The last
    declaration keeps its tail; an AoT's tail lives in its last element.
    """
    table_indexes = [
        index
        for index, (key, item) in enumerate(entries)
        if isinstance(item, Table | AoT) and (key is None or not key.is_dotted())
    ]
    if not table_indexes:
        return entries

    # Built once: rebuilding the slice per entry made this pass quadratic.
    hoist_after = set(table_indexes[:-1])
    hoisted: list[BodyEntry] = []
    for index, entry in enumerate(entries):
        hoisted.append(entry)
        if index in hoist_after:
            match entry[1]:
                case Table() as table:
                    hoisted.extend(_pop_trailing_comment_run(table.value))
                case AoT() as aot if aot.body:
                    hoisted.extend(_pop_trailing_comment_run(aot.body[-1].value))
                case _:
                    pass
    return hoisted


def _restore_comment_attachment(entries: list[BodyEntry]) -> list[BodyEntry]:
    """Re-nest container-level comment runs the way a reparse would attach them.

    tomlkit renders a super table's implicit header as soon as a comment
    entry sits directly in its body, so a comment left at container level by
    hoisting or splicing would materialize an ``[a]`` line on the next pass.
    Sinking each trivia run that follows a table into that table's deepest
    tail, and lifting a comment run that leads a super table's body up to the
    parent, reproduces the shape the parser builds — keeping repeated sorts
    byte-identical.
    """
    result: list[BodyEntry] = []
    target: Container | None = None

    for entry in entries:
        key, item = entry
        if key is None and target is not None:
            target.body.append(entry)
            continue
        if isinstance(item, Table) and item.is_super_table():
            body = item.value.body
            end = 0
            while end < len(body) and body[end][0] is None:
                end += 1
            whitespace, comments = _split_before_first_comment(body[:end])
            if comments:
                del body[len(whitespace) : end]
                if target is not None:
                    target.body.extend(comments)
                else:
                    result.extend(comments)
        result.append(entry)
        match item:
            case Table() if key is None or not key.is_dotted():
                target = _trailing_container(item.value)
            case AoT() if item.body:
                target = _trailing_container(item.body[-1].value)
            case _:
                target = None
    return result


def _trailing_container(container: Container) -> Container | None:
    """Return the deepest container a reparse would attach trailing trivia to."""
    while container.body:
        key, item = container.body[-1]
        match item:
            case Table() if key is None or not key.is_dotted():
                container = item.value
            case AoT():
                if not item.body:
                    return None
                container = item.body[-1].value
            case _:
                break
    return container


def _pop_trailing_comment_run(container: Container) -> list[BodyEntry]:
    """Remove and return the trailing comment run of the deepest last body.

    The run starts at the first comment of the body's trailing trivia; pure
    whitespace before it stays at the table boundary, while whitespace
    interleaved with the comments moves along in its original order.
    """
    target = _trailing_container(container)
    if target is None:
        return []

    body = target.body
    start = len(body)
    for index in range(len(body) - 1, -1, -1):
        key, item = body[index]
        if key is not None or not isinstance(item, Comment | Whitespace):
            break
        if isinstance(item, Comment):
            start = index

    run = body[start:]
    del body[start:]
    return run


def _key_path(key: Key, item: Item) -> tuple[str, ...]:
    """Return a key's logical segments, expanding dotted keys and super tables.

    ``[a.y]`` at root parses as a super-table entry keyed ``a``; two such
    siblings would otherwise compare equal, keep their original order, and
    only sort after a reparse merges them — breaking idempotence. Walking
    single-child super tables recovers the effective header path instead.
    """
    path = [key.key]
    while isinstance(item, Table) and item.is_super_table():
        children = [
            (child_key, child_item)
            for child_key, child_item in item.value.body
            if child_key is not None
        ]
        if len(children) != 1:
            break
        child_key, item = children[0]
        path.append(child_key.key)
    return tuple(path)


def _path_sort_key(
    path: tuple[str, ...], order: OrderMode
) -> tuple[tuple[SortKey, ...], tuple[str, ...]]:
    """Compare normalized segments first; raw spelling breaks full-path ties only.

    Folding the raw key into each segment would let a case-only difference in
    an early segment (``A`` vs ``a``) decide the order before later segments
    are compared, misplacing ``A.z`` after ``a.a``.
    """
    return tuple(_sort_key(segment, order) for segment in path), path


def _sort_key(key: str, order: OrderMode) -> SortKey:
    """Produce a comparable key from a TOML key's parsed logical value."""
    match order:
        case OrderMode.NATURAL:
            return _natural_key(key)
        case OrderMode.ALPHA:
            return ((0, key.casefold()),)
        case OrderMode.VERSION:
            return _version_key(key)


def _natural_key(key: str) -> SortKey:
    """Return case-insensitive text and numeric runs in natural comparison order."""
    parts: list[tuple[int, str | tuple[int, str]]] = []

    for part in _NATURAL_PARTS.split(key):
        if part.isdecimal():
            # (digit count, digits) compares numerically without materializing
            # an int, which would raise past sys.get_int_max_str_digits().
            digits = part.lstrip("0")
            parts.append((1, (len(digits), digits)))
        else:
            parts.append((0, part.casefold()))

    return tuple(parts)


def _version_key(key: str) -> SortKey:
    """Return a key in the Rust style guide's version-sorting order.

    Follows rustfmt's ``version_sort``: a key splits into ASCII digit runs,
    single underscores, and runs of anything else, compared chunk by chunk
    with case-sensitive code points. As the style guide states, an
    underscore sorts immediately after a space and before every other
    character, so a single space is also its own chunk, ranked just below
    the underscore; rustfmt instead puts the underscore lowest, which only
    matters for quoted keys. A text chunk never starts with a digit, so text
    against a number is decided by the text's first character, which the
    tags below encode. Numbers compare by value; when every chunk ties, the
    first numeric chunk with more leading zeros sorts first. Those zero
    counts trail the chunks under a tag below every chunk tag, so a key that
    is a chunk prefix of another still sorts first.
    """
    parts: list[tuple[int, str | tuple[int, str]]] = []
    zeros: list[tuple[int, str | tuple[int, str]]] = []

    for chunk in cast("list[str]", _VERSION_CHUNKS.findall(key)):
        if chunk == " ":
            parts.append((1, ""))
        elif chunk == "_":
            parts.append((2, ""))
        elif chunk[0] < "0":
            parts.append((3, chunk))
        elif chunk[0] <= "9":
            # (digit count, digits) compares numerically without materializing
            # an int, which would raise past sys.get_int_max_str_digits().
            digits = chunk.lstrip("0")
            parts.append((4, (len(digits), digits)))
            zeros.append((-1, (len(digits) - len(chunk), "")))
        else:
            parts.append((5, chunk))

    return (*parts, *zeros)
