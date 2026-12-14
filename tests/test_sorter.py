import tomllib

import pytest
import tomlkit
from tomlkit.exceptions import TOMLKitError

from toml_tidy import sorter
from toml_tidy.sorter import ArrayOverride, OrderMode, Override, Scope, sort_toml

_sort_document = sorter._sort_document  # pyright: ignore[reportPrivateUsage]
_sort_key = sorter._sort_key  # pyright: ignore[reportPrivateUsage]

# The Rust style guide's version-sorting example, in its required order.
# ``ZY_XW`` appears twice, so the list is sorted directly, not as a document.
_STYLE_GUIDE_VERSION_ORDER = (
    "_ZYXW",
    "_abcd",
    "A2",
    "ABCD",
    "Z_YXW",
    "ZY_XW",
    "ZY_XW",
    "ZYXW",
    "ZYXW_",
    "a1",
    "abcd",
    "u_zzz",
    "u8",
    "u16",
    "u32",
    "u64",
    "u128",
    "u256",
    "ua",
    "usize",
    "uz",
    "v000",
    "v00",
    "v0",
    "v0s",
    "v00t",
    "v0u",
    "v001",
    "v01",
    "v1",
    "v009",
    "v09",
    "v9",
    "v010",
    "v10",
)

_INVARIANT_DOCUMENTS = (
    'z = 1\na.b = 2\n"quoted key" = 3\n',
    "# zebra\n[z]\nb = 1\na = 2\n\n# apple\n[a]\nx = 3\n",
    "[[items]]\nz = 1\n[items.child]\nb = 2\na = 1\n[[items]]\ny = 2\n",
    "[a.y]\nz = 1\n[b]\nk = 2\n[a.x]\nq = 3\n",
)


def test_sort_document_keeps_document_key_lookup_consistent() -> None:
    document = tomlkit.parse("b = 1\na = 2\nc = 3\n")

    _sort_document(document, OrderMode.NATURAL)

    assert document["a"] == 2
    assert document["b"] == 1
    assert document["c"] == 3


@pytest.mark.parametrize("source", _INVARIANT_DOCUMENTS)
@pytest.mark.parametrize("order", OrderMode)
@pytest.mark.parametrize("scope", Scope)
@pytest.mark.parametrize("blank_lines", [False, True])
def test_sort_toml_preserves_semantics_and_is_idempotent(
    source: str, order: OrderMode, scope: Scope, *, blank_lines: bool
) -> None:
    result = sort_toml(source, order, scope, blank_lines=blank_lines)

    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()
    assert sort_toml(result, order, scope, blank_lines=blank_lines) == result


def test_sort_document_keeps_nested_table_key_lookup_consistent() -> None:
    document = tomlkit.parse("[table]\nb = 1\na = 2\nc = 3\n")

    _sort_document(document, OrderMode.NATURAL)

    assert document["table"]["a"] == 2
    assert document["table"]["b"] == 1
    assert document["table"]["c"] == 3


def test_sort_document_keeps_super_table_key_lookup_consistent() -> None:
    # A leading comment hoisted into a merged super table's body (via
    # sibling-table splicing) is later deleted from that body when comment
    # attachment is restored -- a mutation to an already map-rebuilt
    # descendant that a per-container inline rebuild would miss.
    document = tomlkit.parse("[a.y]\nv = 1\n# mid\n[a.x]\nv = 3\n[b]\nv = 2\n")

    _sort_document(document, OrderMode.NATURAL)

    assert document["a"]["x"]["v"] == 3
    assert document["a"]["y"]["v"] == 1
    assert document["b"]["v"] == 2


def test_sort_document_keeps_array_of_tables_lookup_consistent() -> None:
    document = tomlkit.parse("[[items]]\nb = 1\na = 2\n[[items]]\nd = 3\nc = 4\n")

    _sort_document(document, OrderMode.NATURAL)

    assert document["items"][0]["a"] == 2
    assert document["items"][1]["c"] == 4
    assert tomlkit.parse(tomlkit.dumps(document)).unwrap() == document.unwrap()


def test_sort_toml_when_natural_order_is_selected() -> None:
    source = "item10 = 10\nitem2 = 2\nitem1 = 1\n"

    result = sort_toml(source)

    assert result == "item1 = 1\nitem2 = 2\nitem10 = 10\n"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('value = ["x"]\n', 'value = [ "x" ]\n'),
        ('value = [ "x"]\n', 'value = [ "x" ]\n'),
        ('value = ["x" ]\n', 'value = [ "x" ]\n'),
        ('value = ["x"]\r\n', 'value = [ "x" ]\r\n'),
    ],
)
def test_sort_toml_normalizes_single_line_array_edge_whitespace(
    source: str, expected: str
) -> None:
    result = sort_toml(source)

    assert result == expected
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()
    assert sort_toml(result) == result


def test_sort_toml_normalizes_nested_single_line_array_edge_whitespace() -> None:
    source = 'value = [["x"]]\n'
    result = sort_toml(source)

    assert result == 'value = [ [ "x" ] ]\n'
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()
    assert sort_toml(result) == result


def test_sort_toml_preserves_multiline_array_layout() -> None:
    source = "value = [\n  { name = \"token\", pattern = '\\btoken\\b' },\n]\n"

    assert sort_toml(source) == source


def test_sort_toml_when_quoted_key_has_logical_order() -> None:
    source = '[plugins]\n"omo-kit" = 1\nomo = 2\n'

    result = sort_toml(source, order=OrderMode.ALPHA)

    assert result == '[plugins]\nomo = 2\n"omo-kit" = 1\n'


def test_sort_toml_when_quoted_table_key_has_logical_order() -> None:
    source = '[plugins]\n[plugins."omo-kit"]\nvalue = 1\n[plugins.omo]\nvalue = 2\n'

    result = sort_toml(source, order=OrderMode.ALPHA)

    assert result == (
        '[plugins]\n[plugins.omo]\nvalue = 2\n[plugins."omo-kit"]\nvalue = 1\n'
    )


def test_sort_toml_when_comments_and_child_table_exist() -> None:
    source = (
        "# package settings\nz = 1 # trailing\n\n# keep with a\na = 2\n"
        "[tool]\ny = 1\nx = 2\n[tool.child]\nb = 1\na = 2\n"
    )

    result = sort_toml(source)

    assert result == (
        "# keep with a\na = 2\n# package settings\nz = 1 # trailing\n\n"
        "[tool]\nx = 2\ny = 1\n[tool.child]\na = 2\nb = 1\n"
    )


def test_sort_toml_when_array_of_tables_exists() -> None:
    source = "[[items]]\nz = 1\na = 2\n\n[[items]]\ny = 3\nx = 4\n"

    result = sort_toml(source)

    assert result == "[[items]]\na = 2\nz = 1\n\n[[items]]\nx = 4\ny = 3\n"


def test_sort_toml_when_aot_sits_between_sibling_tables() -> None:
    source = "[z]\nk = 1\n[[items]]\nk = 2\n[a]\nk = 3\n"

    result = sort_toml(source)

    assert result == "[a]\nk = 3\n[[items]]\nk = 2\n[z]\nk = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_sibling_aots_are_out_of_order() -> None:
    source = "[[b]]\nk = 1\n[[a]]\nk = 2\n"

    result = sort_toml(source)

    assert result == "[[a]]\nk = 2\n[[b]]\nk = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_multi_element_aot_keeps_element_order() -> None:
    source = "[z]\nk = 1\n[[items]]\nk = 2\n[[items]]\nk = 3\n[a]\nk = 4\n"

    result = sort_toml(source)

    assert result == "[a]\nk = 4\n[[items]]\nk = 2\n[[items]]\nk = 3\n[z]\nk = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_aot_child_table_stays_attached() -> None:
    source = "[[items]]\nk = 1\n[items.sub]\ns = 1\n[a]\nk = 2\n"

    result = sort_toml(source)

    assert result == "[a]\nk = 2\n[[items]]\nk = 1\n[items.sub]\ns = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_comment_precedes_aot_header() -> None:
    source = "[z]\nk = 1\n# items note\n[[items]]\nk = 2\n[a]\nk = 3\n"

    result = sort_toml(source)

    assert result == "[a]\nk = 3\n# items note\n[[items]]\nk = 2\n[z]\nk = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_comment_after_aot_precedes_table_header() -> None:
    source = "[[b]]\nk = 1\n# a note\n[a]\nk = 2\n"

    result = sort_toml(source)

    assert result == "# a note\n[a]\nk = 2\n[[b]]\nk = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_dotted_keys_sort_with_sibling_keys() -> None:
    source = "b.z = 1\nb.a = 2\na = 3\n"

    result = sort_toml(source)

    assert result == "a = 3\nb.a = 2\nb.z = 1\n"
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_dotted_key_precedes_table() -> None:
    source = "m.x = 1\n[a]\nv = 1\n"

    result = sort_toml(source)

    assert result == "m.x = 1\n[a]\nv = 1\n"
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_nested_dotted_key_precedes_child_table() -> None:
    source = "[t]\nz.x = 1\n[t.a]\nv = 1\n"

    result = sort_toml(source)

    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_dotted_key_mixes_with_direct_keys() -> None:
    source = "[t]\nz = 1\na.b = 2\n"

    result = sort_toml(source)

    assert result == "[t]\na.b = 2\nz = 1\n"
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_comments_precede_table_headers() -> None:
    source = "# about zebra\n[zebra]\nk = 1\n# about apple\n[apple]\nk = 2\n"

    result = sort_toml(source)

    assert result == "# about apple\n[apple]\nk = 2\n# about zebra\n[zebra]\nk = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_sorted_input_has_header_comment_and_blank_line() -> None:
    source = "# header comment\n\na = 1\nb = 2\n"

    result = sort_toml(source)

    assert result == source
    assert sort_toml(result) == result


def test_sort_toml_when_commented_tables_also_need_key_sorting() -> None:
    source = (
        "# about zebra\n[zebra]\nb = 1\na = 2\n# about apple\n[apple]\nd = 3\nc = 4\n"
    )

    result = sort_toml(source)

    assert result == (
        "# about apple\n[apple]\nc = 4\nd = 3\n# about zebra\n[zebra]\na = 2\nb = 1\n"
    )
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_last_table_ends_with_comment() -> None:
    source = "[b]\nk = 1\n[a]\nk = 2\n# trailing note\n"

    result = sort_toml(source)

    assert result == "[a]\nk = 2\n# trailing note\n[b]\nk = 1\n"
    assert sort_toml(result) == result


def test_sort_toml_when_sibling_subtables_are_out_of_order() -> None:
    source = "[a.y]\nk = 1\n[b]\nk = 2\n[a.x]\nk = 3\n"

    result = sort_toml(source)

    assert result == "[a.x]\nk = 3\n[a.y]\nk = 1\n[b]\nk = 2\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_key_segment_tail_comment_precedes_table() -> None:
    source = "a = 1\n# about zzz\n[zzz]\nx = 1\n[aaa]\ny = 1\n"

    result = sort_toml(source)

    assert result == "a = 1\n[aaa]\ny = 1\n# about zzz\n[zzz]\nx = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_key_segment_tail_whitespace_stays_at_boundary() -> None:
    source = "a = 1\n\n[zzz]\nx = 1\n[aaa]\ny = 1\n"

    result = sort_toml(source)

    assert result == "a = 1\n\n[aaa]\ny = 1\n[zzz]\nx = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_key_segment_tail_comment_has_trailing_blank_line() -> None:
    source = "a = 1\n# about zzz\n\n[zzz]\nx = 1\n[aaa]\ny = 1\n"

    result = sort_toml(source)

    assert result == "a = 1\n[aaa]\ny = 1\n# about zzz\n\n[zzz]\nx = 1\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_super_table_last_child_ends_with_comment() -> None:
    source = "[a.y]\nk = 1\n[b]\nk = 2\n[a.x]\nk = 3\n# tail\n"

    result = sort_toml(source)

    assert result == "[a.x]\nk = 3\n# tail\n[a.y]\nk = 1\n[b]\nk = 2\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_comment_sits_at_super_table_merge_seam() -> None:
    source = "[a.y]\nk = 1\n[b]\nk = 2\n# above x\n[a.x]\nk = 3\n"

    result = sort_toml(source)

    assert result == "# above x\n[a.x]\nk = 3\n[a.y]\nk = 1\n[b]\nk = 2\n"
    assert sort_toml(result) == result
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_shuffled_documents_are_resorted() -> None:
    sources = [
        "[a.y]\nk = 1\n[b]\nk = 2\n[a.x]\nk = 3\n",
        "[a.b.z]\nk = 1\n[a.b.y]\nk = 2\n[c]\nk = 3\n[a.b.x]\nk = 4\n",
        "[t.b]\nk = 1\n[t]\nk = 2\n[t.a]\nk = 3\n",
        "[b]\nk = 1\n[a.x]\nk = 2\n[a]\nk = 3\n",
        "[a.x.q]\nk = 1\n[b]\nk = 2\n[a.x.p]\nk = 3\n[a.w]\nk = 4\n",
    ]

    for source in sources:
        result = sort_toml(source)

        assert sort_toml(result) == result, source
        assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()


def test_sort_toml_when_output_is_rendered() -> None:
    result = sort_toml("b = 1\na = 2\n")

    parsed = tomlkit.parse(result)

    assert parsed["a"] == 2


def test_sort_toml_when_source_lacks_trailing_newline() -> None:
    result = sort_toml("b = 1\na = 2")

    assert result == "a = 2\nb = 1\n"
    assert tomlkit.parse(result).unwrap() == tomlkit.parse("b = 1\na = 2").unwrap()


def test_sort_toml_when_sorted_source_lacks_trailing_newline_is_idempotent() -> None:
    result = sort_toml("a = 1\nb = 2")

    assert result == "a = 1\nb = 2\n"
    assert sort_toml(result) == result


def test_sort_toml_when_table_source_lacks_trailing_newline() -> None:
    source = "[b]\nx = 1\n[a]\ny = 2"

    result = sort_toml(source)

    parsed = tomlkit.parse(result)
    assert parsed.unwrap() == tomlkit.parse(source).unwrap()
    assert list(parsed.unwrap().keys()) == ["a", "b"]


def test_sort_toml_when_empty_source() -> None:
    assert sort_toml("") == ""


def test_sort_toml_when_split_aot_source_lacks_trailing_newline() -> None:
    # tomlkit coalesces the two [[b]] declarations into one AoT body entry
    # positioned at the first declaration, so the textually-last line
    # ("a = 1") actually lives inside the AoT's last element -- a container
    # the structural walk in `_sort_container` reaches, unlike a walk that
    # only follows the last *structural* body entry ([z]).
    source = "[[b]]\nk = 1\n[z]\nx = 1\n[[b]]\nz = 2\na = 1"

    result = sort_toml(source)

    reparsed = tomlkit.parse(result)
    assert reparsed.unwrap() == tomlkit.parse(source).unwrap()
    assert sort_toml(result) == result


def test_sort_toml_when_split_aot_source_has_sorted_keys_already() -> None:
    source = "[[b]]\nk = 1\n[z]\nx = 1\n[[b]]\na = 1\nz = 2"

    result = sort_toml(source)

    assert sort_toml(result) == result


def test_sort_toml_when_case_only_tie_spans_dotted_segments() -> None:
    source = "[A.z]\nk = 1\n[a.a]\nk = 2\n"
    expected = "[a.a]\nk = 2\n[A.z]\nk = 1\n"

    for order in (OrderMode.NATURAL, OrderMode.ALPHA):
        result = sort_toml(source, order)

        assert result == expected
        assert sort_toml(result, order) == result


def test_sort_toml_when_keys_differ_only_by_case() -> None:
    source = "a = 1\nA = 2\n"

    result = sort_toml(source, OrderMode.ALPHA)

    assert result == "A = 2\na = 1\n"
    assert sort_toml(result, OrderMode.ALPHA) == result


def test_sort_toml_when_numeric_key_exceeds_int_conversion_limit() -> None:
    big = "9" * 5000
    source = f"b = 1\n{big} = 2\n"

    result = sort_toml(source)

    assert result == f"{big} = 2\nb = 1\n"
    assert sort_toml(result) == result


def test_sort_toml_when_numeric_runs_have_leading_zeros() -> None:
    source = "item010 = 1\nitem9 = 2\nitem0 = 3\n"

    result = sort_toml(source)

    assert result == "item0 = 3\nitem9 = 2\nitem010 = 1\n"
    assert sort_toml(result) == result


def _version_sorted(keys: list[str]) -> list[str]:
    return sorted(keys, key=lambda key: _sort_key(key, OrderMode.VERSION))


def test_version_order_matches_style_guide_example() -> None:
    expected = list(_STYLE_GUIDE_VERSION_ORDER)
    shuffled = [*reversed(expected[::2]), *expected[1::2]]
    assert shuffled != expected

    assert _version_sorted(shuffled) == expected


@pytest.mark.parametrize(
    "expected",
    [
        # Vectors from rustfmt's own ``version_sort`` tests (src/sort.rs).
        ["", "a", "b"],
        ["x7x", "xxx"],
        ["x0x", "xéx", "x๙x"],
        ["apple", "applesauce"],
        ["aaa_a", "aaaaa"],
        ["AAA1A", "AAAAA", "BB_BB", "BBBBB", "C3CCC"],
        ["1_000_000", "1_010_001"],
        [
            "5",
            "5_000",
            "5_005",
            "5_050",
            "5_500",
            "50",
            "50_000",
            "50_005",
            "50_050",
            "50_500",
            "500",
        ],
        ["X86_64", "X86_128", "x86_64", "x86_128"],
        ["_", "__"],
        ["foo", "foo_"],
        ["A", "AA", "B", "a", "aA", "aa", "b"],
        ["w005s09t", "w5s009t"],
        # Only the first leading-zero mismatch counts, not the total zeros.
        ["v01_1", "v1_001"],
        # A number against text at the same chunk compares source text, so
        # text starting below "0" precedes a number and letters follow it.
        ["_1v", "_v1"],
        ["-a", "1", "a"],
    ],
)
def test_version_order_matches_rustfmt_vectors(expected: list[str]) -> None:
    assert _version_sorted(list(reversed(expected))) == expected


@pytest.mark.parametrize(
    "expected",
    [
        # The style guide puts "_" immediately after " ", where rustfmt
        # (which never sees a space in an identifier) puts "_" first.
        [" a", "_a"],
        ["a b", "a_b"],
        # A control character is "any other character", so it follows "_".
        [" ", "_", "\x01", "!", "1", "a"],
        [" a", "_a", "\ta"],
        ["a b", "a_b", "a\tb"],
    ],
)
def test_version_order_sorts_underscore_right_after_space(
    expected: list[str],
) -> None:
    assert _version_sorted(list(reversed(expected))) == expected


def test_sort_toml_when_version_order_sorts_space_before_underscore() -> None:
    source = 'a_b = 2\n"a b" = 1\n'

    result = sort_toml(source, OrderMode.VERSION)

    assert result == '"a b" = 1\na_b = 2\n'
    assert sort_toml(result, OrderMode.VERSION) == result


def test_version_order_compares_huge_numeric_runs_without_int_conversion() -> None:
    big = "9" * 5000

    assert _version_sorted([f"v{big}0", f"v{big}", "v1"]) == [
        "v1",
        f"v{big}",
        f"v{big}0",
    ]


def test_sort_toml_when_version_order_sorts_direct_keys() -> None:
    source = "b = 1\nv0 = 2\na1 = 3\nB = 4\nv00 = 5\na_z = 6\n"

    result = sort_toml(source, OrderMode.VERSION)

    assert result == "B = 4\na_z = 6\na1 = 3\nb = 1\nv00 = 5\nv0 = 2\n"
    assert sort_toml(source) == "a1 = 3\na_z = 6\nB = 4\nb = 1\nv0 = 2\nv00 = 5\n"
    assert sort_toml(result, OrderMode.VERSION) == result


def test_sort_toml_when_version_order_sorts_sibling_tables() -> None:
    source = "[item1]\nx = 1\n[item_a]\nx = 2\n[Item]\nx = 3\n"

    result = sort_toml(source, OrderMode.VERSION)

    assert result == "[Item]\nx = 3\n[item_a]\nx = 2\n[item1]\nx = 1\n"
    assert sort_toml(result, OrderMode.VERSION) == result


def test_sort_toml_when_version_order_sorts_dotted_keys_by_segment() -> None:
    source = "a.v0 = 1\nB.x = 2\na.v00 = 3\n"

    result = sort_toml(source, OrderMode.VERSION)

    assert result == "B.x = 2\na.v00 = 3\na.v0 = 1\n"
    assert sort_toml(result, OrderMode.VERSION) == result


def test_sort_toml_when_source_ends_with_lone_carriage_return() -> None:
    with pytest.raises(TOMLKitError):
        _ = sort_toml("a = 1\r")


def test_scope_tables_sorts_tables_but_not_keys() -> None:
    source = "b = 1\na = 2\n\n[z]\nx = 2\nw = 1\n\n[y]\nk = 1\n"

    result = sort_toml(source, scope=Scope.TABLES)

    assert result == "b = 1\na = 2\n\n[y]\nk = 1\n[z]\nx = 2\nw = 1\n\n"


def test_scope_keys_sorts_keys_but_not_tables() -> None:
    source = "b = 1\na = 2\n\n[z]\nx = 2\nw = 1\n\n[y]\nk = 1\n"

    result = sort_toml(source, scope=Scope.KEYS)

    assert result == "a = 2\nb = 1\n\n[z]\nw = 1\nx = 2\n\n[y]\nk = 1\n"


def test_scope_tables_is_idempotent() -> None:
    source = "b = 1\na = 2\n\n[z]\nx = 2\nw = 1\n\n[y]\nk = 1\n"

    once = sort_toml(source, scope=Scope.TABLES)

    assert sort_toml(once, scope=Scope.TABLES) == once


def test_first_pins_listed_tables_before_sorted_rest() -> None:
    source = "[b]\nn = 1\n[project]\nm = 1\n[a]\nk = 1\n"

    result = sort_toml(source, first=("project",))

    assert result == "[project]\nm = 1\n[a]\nk = 1\n[b]\nn = 1\n"


def test_first_preserves_listed_order_over_sort_order() -> None:
    source = "[a]\n[build-system]\n[project]\n"

    result = sort_toml(source, first=("project", "build-system"))

    assert result == "[project]\n[build-system]\n[a]\n"


def test_first_does_not_pin_nested_tables() -> None:
    source = "[z]\n[z.project]\nm = 1\n[z.a]\nk = 1\n"

    result = sort_toml(source, first=("project",))

    assert result == "[z]\n[z.a]\nk = 1\n[z.project]\nm = 1\n"


_CARGO = (
    '[package]\ndescription = "d"\nauthors = []\nversion = "1"\nname = "x"\n'
    "[dependencies]\nz = 1\na = 2\n"
)
_CARGO_OVERRIDE = (Override(("package",), ("name", "version"), ("description",)),)


def test_override_pins_first_and_last_in_matched_table() -> None:
    result = sort_toml(_CARGO, overrides=_CARGO_OVERRIDE)

    assert result == (
        "[dependencies]\na = 2\nz = 1\n"
        '[package]\nname = "x"\nversion = "1"\nauthors = []\ndescription = "d"\n'
    )
    assert sort_toml(result, overrides=_CARGO_OVERRIDE) == result


def test_override_reaches_a_table_declared_under_super_tables() -> None:
    source = (
        '[tool.poetry.dependencies]\nrequests = "*"\npython = "^3.13"\nattrs = "*"\n'
    )
    overrides = (Override(("tool", "poetry", "dependencies"), ("python",)),)

    result = sort_toml(source, overrides=overrides)

    assert result == (
        '[tool.poetry.dependencies]\npython = "^3.13"\nattrs = "*"\nrequests = "*"\n'
    )
    assert sort_toml(result, overrides=overrides) == result


def test_override_matches_parsed_keys_not_spelling() -> None:
    source = '[plugins."omo-kit"]\nb = 1\na = 2\n[plugins.other]\nb = 1\na = 2\n'
    overrides = (Override(("plugins", "omo-kit"), ("b",)),)

    result = sort_toml(source, overrides=overrides)

    assert result == (
        '[plugins."omo-kit"]\nb = 1\na = 2\n[plugins.other]\na = 2\nb = 1\n'
    )


def test_override_pins_dotted_keys_by_leading_segment() -> None:
    source = "[t]\na = 1\nz.y = 2\nz.x = 3\n"

    result = sort_toml(source, overrides=(Override(("t",), ("z",)),))

    assert result == "[t]\nz.x = 3\nz.y = 2\na = 1\n"


def test_override_glob_stays_within_one_segment() -> None:
    source = "[a.b]\nz = 1\ny = 2\n[a.b.c]\nz = 1\ny = 2\n"

    result = sort_toml(source, overrides=(Override(("a", "*"), ("z",)),))

    assert result == "[a.b]\nz = 1\ny = 2\n[a.b.c]\ny = 2\nz = 1\n"


def test_last_matching_override_wins_without_merging() -> None:
    source = "[a]\nc = 1\nb = 2\na = 3\n"
    overrides = (Override(("a",), ("c",)), Override(("*",), (), ("a",)))

    result = sort_toml(source, overrides=overrides)

    assert result == "[a]\nb = 2\nc = 1\na = 3\n"


def test_override_applies_to_every_aot_element() -> None:
    source = "[[bin]]\npath = 'a'\nname = 'a'\n[[bin]]\npath = 'b'\nname = 'b'\n"

    result = sort_toml(source, overrides=(Override(("bin",), (), ("path",)),))

    assert result == (
        "[[bin]]\nname = 'a'\npath = 'a'\n[[bin]]\nname = 'b'\npath = 'b'\n"
    )


@pytest.mark.parametrize("blank_lines", [False, True])
def test_unsorted_override_keeps_own_body_but_sorts_children(
    *, blank_lines: bool
) -> None:
    source = "[b]\nz = 1\n# y\n[b.y]\nq = 2\np = 1\n# x\n[b.x]\nk = 1\n[a]\nk = 1\n"
    overrides = (Override(("b",), sort=False),)

    result = sort_toml(source, overrides=overrides, blank_lines=blank_lines)

    assert result.replace("\n\n", "\n") == (
        "[a]\nk = 1\n[b]\nz = 1\n# y\n[b.y]\np = 1\nq = 2\n# x\n[b.x]\nk = 1\n"
    )
    assert sort_toml(result, overrides=overrides, blank_lines=blank_lines) == result


def test_unsorted_override_keeps_pieces_of_one_table_together() -> None:
    # Left apart, the two [[a.x]] pieces would reparse into a different shape.
    source = "[a]\n[[a.x]]\nv=1\n[a.a.z]\nv=2\n[[a.x]]\nv=3\n"
    overrides = (Override(("a",), sort=False),)

    result = sort_toml(source, overrides=overrides)

    assert result == "[a]\n[[a.x]]\nv=1\n[[a.x]]\nv=3\n[a.a.z]\nv=2\n"
    assert tomllib.loads(result) == tomllib.loads(source)
    assert sort_toml(result, overrides=overrides) == result


def test_unsorted_override_orders_pieces_of_one_table_by_path() -> None:
    # The root folds [x] into the [[x.z]] piece, which puts [[x.z.b.x]] ahead
    # of the array; it must follow the element it extends.
    source = "[[x.z]]\nv=1\n[x]\n[[x.z.b.x]]\nv=2\n"
    overrides = (Override(("x",), sort=False),)

    result = sort_toml(source, overrides=overrides)

    assert result == "[x]\n[[x.z]]\nv=1\n[[x.z.b.x]]\nv=2\n"
    assert tomllib.loads(result) == tomllib.loads(source)
    assert sort_toml(result, overrides=overrides) == result


@pytest.mark.parametrize(
    ("source", "overrides", "scope"),
    [
        (
            "[a.x.a]\n[c]\n[a]\nk=1\n[[a.z]]\n[a.x.x]\n[a.a]\n",
            (Override(("a",), sort=False),),
            Scope.ALL,
        ),
        (
            "[a.z]\nv=1\n[c]\nv=2\n[a]\nk=1\n# b\n[a.b]\nv=3\n",
            (Override(("a",), sort=False),),
            Scope.ALL,
        ),
        (
            "[[x.a.b]]\nv=1\n# c\n[[x.a.c]]\nv=2\n[y]\nk=1\n[[x.a.b]]\nv=3\n",
            (Override(("x", "a"), sort=False),),
            Scope.ALL,
        ),
        (
            "[[x.a.b]]\nv=1\n[x.b.a]\nk=1\n[[x.a.c]]\nv=2\n[[x.a.b]]\nv=3\n",
            (Override(("x",), sort=False),),
            Scope.KEYS,
        ),
        (
            "[[a.x.z]]\nv=1\n[a.x]\nv=2\n[[a.x.t]]\nv=3\n[a.y.z]\nv=4\n[[a.x.t]]\nv=5\n",
            (Override(("a",), sort=False),),
            Scope.KEYS,
        ),
        (
            "".join(
                f"{header}\nv={i}\n"
                for i, header in enumerate(
                    ("[[x.a.z]]", "[y.a]", "[x.b]", "[[x.a.z]]", "[y]", "[x.a.z.k]")
                )
            ),
            (Override(("x", "a", "z"), first=("k",)),),
            Scope.ALL,
        ),
        (
            "[[x.a.z]]\nv=0\n[x.a]\nv=1\n[y.a]\nv=2\n[x.a.z.k]\nv=3\n",
            (Override(("x",), sort=False),),
            Scope.ALL,
        ),
    ],
)
@pytest.mark.parametrize("blank_lines", [False, True])
def test_override_output_keeps_data_and_is_idempotent(
    *,
    source: str,
    overrides: tuple[Override, ...],
    scope: Scope,
    blank_lines: bool,
) -> None:
    # tomlkit 0.15.0, the supported floor, rejects some of these valid split
    # declarations as duplicate keys; 0.15.1 parses them.
    try:
        _ = tomlkit.parse(source)
    except TOMLKitError:
        pytest.skip("this tomlkit cannot parse the split-table source")

    result = sort_toml(
        source, scope=scope, overrides=overrides, blank_lines=blank_lines
    )

    assert tomlkit.parse(result).unwrap() == tomllib.loads(source)
    assert tomllib.loads(result) == tomllib.loads(source)
    again = sort_toml(result, scope=scope, overrides=overrides, blank_lines=blank_lines)
    assert again == result


@pytest.mark.parametrize(
    "source",
    [
        "[t.x.x]\n[t]\nz = 3\nx.q = 3\n",
        "[[a.z]]\n[[a.z.y]]\n[b]\n[a.z.x]\n",
        "[[x.y.z]]\n[x]\ny.k = 1\n",
        "[y.a]\nv=0\n[x.a.b]\nv=1\n[x.b]\nv=2\n[[x.a.b.z]]\nv=3\n[[x.a.z]]\nv=4\n[y]\nv=5\n[[x.a.z]]\nv=6\n",
        "[x.a]\nv=1\n[[x.z]]\nv=2\n[x]\nv=3\n[[x.z]]\nv=4\n[x.z.y]\nv=5\n",
        "[[a.b.z]]\n[a]\n'b'.q = 1\n[['a'.b.'z']]\n",
    ],
    ids=[
        "dotted-key",
        "aot-child",
        "dotted-aot-prefix",
        "aot-element-order",
        "aot-before-concrete-parent",
        "split-aot-quoting",
    ],
)
def test_split_table_sort_keeps_data_and_reaches_a_fixed_point(source: str) -> None:
    expected = tomllib.loads(source)
    try:
        _ = tomlkit.parse(source)
    except TOMLKitError:
        pytest.skip("this tomlkit cannot parse the split-table source")

    result = sort_toml(source)

    assert tomllib.loads(result) == expected
    assert sort_toml(result) == result


@pytest.mark.parametrize("prefix", ["", "time=07:32\n"], ids=["toml-1.0", "toml-1.1"])
def test_split_table_with_stable_output_preserves_existing_format(prefix: str) -> None:
    source = (
        prefix
        + "[[a.z]]\nv0=0\n\n[b]\nv1=1\n\n# y\n[[a.z.y]]\nv2=2\n# x\n[a.z.x]\nv3=3\n"
    )
    expected = (
        prefix
        + "[[a.z]]\nv0=0\n\n# y\n# x\n[a.z.x]\nv3=3\n[[a.z.y]]\nv2=2\n[b]\nv1=1\n\n"
    )
    try:
        _ = tomlkit.parse(source)
    except TOMLKitError:
        pytest.skip("this tomlkit cannot parse the split-table source")

    result = sort_toml(source)

    assert result == expected
    assert sort_toml(result) == result


@pytest.mark.parametrize(
    ("source", "after_comment"),
    [
        (
            "[[x.a.b.z]]\n[y.a]\n[[x.a.z]]\n# keep\n[x.b]\n[y]\n[[x.a.z]]\nv=6\n",
            "[x.b]",
        ),
        ("# keep\n[[a.b.z]]\n[a]\nb.q = 1\n[a.b.d]\n", "[[a.b.z]]"),
        (
            "[[a.b]]\n[a.b.y]\n[d.a]\n[a.b.w]\n[d]\n# keep\n[[a.b]]\nv=6\n",
            "[[a.b]]\nv=6",
        ),
        ("[a]\nb.q = 1\n[z]\n# keep\n[[a.b.z]]\n[a.b.d]\n", "[[a.b.z]]"),
        (
            "[a.c]\n# keep\n[[a.b.z]]\n[a]\nb.q = 1\n[[a.b.z]]\nv=4\n[a.b.d]\n",
            "[[a.b.z]]",
        ),
    ],
)
def test_split_table_splice_keeps_the_next_header_comment(
    source: str, after_comment: str
) -> None:
    try:
        _ = tomlkit.parse(source)
    except TOMLKitError:
        pytest.skip("this tomlkit cannot parse the split-table source")

    result = sort_toml(source)

    assert tomllib.loads(result) == tomllib.loads(source)
    assert f"# keep\n{after_comment}\n" in result
    assert sort_toml(result) == result


@pytest.mark.parametrize(
    ("first", "second"),
    [("2000-01-01T00:00:00Z", "2000-01-01T01:00:00+01:00"), ("-nan", "+nan")],
)
def test_split_table_keeps_element_order_for_values_that_compare_equal(
    first: str, second: str
) -> None:
    source = (
        "[y.a]\n[x.a.b]\n[x.b]\n[[x.a.b.z]]\n"
        f"[[x.a.z]]\nv={first}\n[y]\n[[x.a.z]]\nv={second}\n"
    )

    result = sort_toml(source)

    assert f"[[x.a.z]]\nv={first}\n[[x.a.z]]\nv={second}\n" in result
    assert sort_toml(result) == result


@pytest.mark.parametrize(
    ("order", "ordered"),
    [(OrderMode.NATURAL, ["item2", "item10"]), (OrderMode.ALPHA, ["item10", "item2"])],
)
def test_array_override_sorts_only_matching_homogeneous_arrays(
    order: OrderMode, ordered: list[str]
) -> None:
    source = (
        '[features]\nchosen = ["item10", "item2"]\n'
        'mixed = ["item2", 1, "item10"]\n'
        '[other]\nunchosen = ["item10", "item2"]\n'
    )
    overrides = (ArrayOverride(("features", "*")),)

    output = sort_toml(source, order, array_overrides=overrides)

    assert tomllib.loads(output) == {
        "features": {"chosen": ordered, "mixed": ["item2", 1, "item10"]},
        "other": {"unchosen": ["item10", "item2"]},
    }
    assert sort_toml(output, order, array_overrides=overrides) == output


@pytest.mark.parametrize("linesep", ["\n", "\r\n"])
def test_configured_array_sort_keeps_per_value_comments(linesep: str) -> None:
    source = (
        'items = [\n  # zebra\n  "z", # z-tail\n'
        '  # apple\n  "a" # a-tail\n  # footer\n]\n'
    ).replace("\n", linesep)
    expected = (
        'items = [\n  # apple\n  "a", # a-tail\n'
        '  # zebra\n  "z" # z-tail\n  # footer\n]\n'
    ).replace("\n", linesep)
    overrides = (ArrayOverride(("items",)),)

    output = sort_toml(source, array_overrides=overrides)

    assert output == expected
    assert tomllib.loads(output) == {"items": ["a", "z"]}
    assert sort_toml(output, array_overrides=overrides) == output


def test_configured_number_arrays_use_numeric_order() -> None:
    source = "numbers = [10, -inf, 2.5, 2, +inf, nan]\n"
    overrides = (ArrayOverride(("numbers",)),)

    output = sort_toml(source, OrderMode.ALPHA, array_overrides=overrides)

    assert output == "numbers = [ -inf, 2, 2.5, 10, +inf, nan ]\n"
    assert sort_toml(output, OrderMode.ALPHA, array_overrides=overrides) == output


def test_array_override_matches_logical_paths_and_last_override() -> None:
    source = (
        'dotted.key = ["b", "a"]\n'
        '"literal.key" = ["b", "a"]\n'
        'inline = { child = ["b", "a"] }\n'
        '[[target]]\ninclude = ["b", "a"]\nexclude = ["b", "a"]\n'
    )
    overrides = (
        ArrayOverride(("dotted", "key")),
        ArrayOverride(("literal.key",)),
        ArrayOverride(("inline", "child")),
        ArrayOverride(("target", "*")),
        ArrayOverride(("target", "exclude"), sort=False),
    )

    output = sort_toml(source, array_overrides=overrides)

    assert tomllib.loads(output) == {
        "dotted": {"key": ["a", "b"]},
        "literal.key": ["a", "b"],
        "inline": {"child": ["a", "b"]},
        "target": [{"include": ["a", "b"], "exclude": ["b", "a"]}],
    }
    assert tomllib.loads(
        sort_toml(source, scope=Scope.TABLES, array_overrides=overrides)
    ) == (tomllib.loads(source))
    assert sort_toml(output, array_overrides=overrides) == output


def test_array_override_visits_inline_tables_inside_arrays() -> None:
    source = (
        'targets = [{ name = "z", tags = ["b", "a"] },'
        ' [{ name = "a", tags = ["d", "c"] }]]\n'
    )
    overrides = (ArrayOverride(("targets", "tags")),)

    output = sort_toml(source, array_overrides=overrides)

    assert tomllib.loads(output) == {
        "targets": [
            {"name": "z", "tags": ["a", "b"]},
            [{"name": "a", "tags": ["c", "d"]}],
        ]
    }
    assert sort_toml(output, array_overrides=overrides) == output


@pytest.mark.parametrize(
    "source",
    [
        'items = [ "b", "c", # c\n "a"]\n',
        'items = [ "c" # c\n, "a", "b"]\n',
        'items = [ # c\n "c", "a", "b"]\n',
    ],
    ids=["move-inline-to-last", "comma-after-comment", "move-opening-comment"],
)
def test_configured_array_reordering_keeps_comment_on_its_value(source: str) -> None:
    overrides = (ArrayOverride(("items",)),)

    output = sort_toml(source, array_overrides=overrides)

    assert tomllib.loads(output) == {"items": ["a", "b", "c"]}
    assert output.count("# c") == 1
    comment_at = output.index("# c")
    c_at = output.index('"c"')
    assert comment_at > output.index('"b"')
    if source.startswith("items = [ # c"):
        assert not output[comment_at + len("# c") : c_at].strip()
        assert comment_at < c_at
    else:
        assert c_at < comment_at
        assert output[c_at + len('"c"') : comment_at].strip() in ("", ",")
    assert sort_toml(output, array_overrides=overrides) == output


@pytest.mark.parametrize(
    ("source", "ordered"),
    [
        (
            'items = [\n"d",\n\t"c" # inline-c\r\n \t,\n\r\n"a" # inline-a\r\n,"b" ]\n',
            ["a", "b", "c", "d"],
        ),
        ('items = ["b"\n , "a" ]\n', ["a", "b"]),
    ],
)
def test_configured_array_sort_handles_commas_in_layout(
    source: str, ordered: list[str]
) -> None:
    overrides = (ArrayOverride(("items",)),)

    output = sort_toml(source, array_overrides=overrides)

    assert tomllib.loads(output) == {"items": ordered}
    assert "\n" in output.removesuffix("\n")
    assert sort_toml(output, array_overrides=overrides) == output


def test_array_comment_after_comma_on_its_own_line_moves_with_next_value() -> None:
    source = 'items = ["b"\n,# lead-a\n"a"]\n'
    overrides = (ArrayOverride(("items",)),)

    output = sort_toml(source, array_overrides=overrides)

    assert tomllib.loads(output) == {"items": ["a", "b"]}
    assert '# lead-a\n"a"' in output
    assert sort_toml(output, array_overrides=overrides) == output


def test_superseded_unsorted_override_has_no_effect() -> None:
    source = "[t]\nb = 1\na = 2\n"
    superseded = (Override(("t",), sort=False), Override(("t",)))

    result = sort_toml(source, overrides=superseded)

    assert result == "[t]\na = 2\nb = 1\n"


def test_overrides_never_match_the_root() -> None:
    result = sort_toml("b = 1\na = 2\n", overrides=(Override(("*",), sort=False),))

    assert result == "a = 2\nb = 1\n"


def test_override_name_in_first_and_last_is_pinned_first() -> None:
    result = sort_toml(
        "[t]\nb = 1\nc = 2\na = 3\n", overrides=(Override(("t",), ("a",), ("a",)),)
    )

    assert result == "[t]\na = 3\nb = 1\nc = 2\n"


def test_unsorted_override_still_applies_its_pins() -> None:
    source = "[t]\nb = 1\nd = 2\nc = 3\na = 4\n"

    result = sort_toml(
        source, overrides=(Override(("t",), ("a",), ("b",), sort=False),)
    )

    assert result == "[t]\na = 4\nd = 2\nc = 3\nb = 1\n"


def test_unsorted_override_keeps_dotted_keys_of_one_prefix_adjacent() -> None:
    source = "[t]\nz.y = 2\nb = 1\nz.x = 1\n"

    result = sort_toml(source, overrides=(Override(("t",), sort=False),))

    assert result == "[t]\nz.x = 1\nz.y = 2\nb = 1\n"


def test_unsorted_override_places_pieces_above_the_header_after_its_entries() -> None:
    # The root merge appends [x.z] after [x]'s own body; the contract counts
    # that as where z first appears.
    source = "[x.z]\nv=1\n[y]\nv=2\n[x]\nk=1\n[x.b]\nv=3\n"
    overrides = (Override(("x",), sort=False),)

    result = sort_toml(source, overrides=overrides)

    assert result == "[x]\nk=1\n[x.b]\nv=3\n[x.z]\nv=1\n[y]\nv=2\n"
    assert sort_toml(result, overrides=overrides) == result


def test_scope_keys_split_aot_matches_tomlkit_roundtrip() -> None:
    # tomlkit itself coalesces split AoT declarations at parse time
    # (dumps(parse(src)) != src), so the scope-skipped path preserves
    # tomlkit's round-trip form, not the raw source bytes.
    source = "[[a]]\nx = 1\n[b]\ny = 1\n[[a]]\nz = 1\n"

    result = sort_toml(source, scope=Scope.KEYS)

    assert result == tomlkit.dumps(tomlkit.parse(source))
    assert sort_toml(result, scope=Scope.KEYS) == result


_BLANK_LINE_SOURCE = (
    "b = 1\n\n\na = 2\n"
    "[y]\nq = 1\n\n\n\n# note for x\n[x]\np = 1\n"
    "[[z]]\nr = 1\n\n\n[[z]]\nr = 2\n"
)


def test_blank_lines_normalizes_one_before_headers_and_none_elsewhere() -> None:
    result = sort_toml(_BLANK_LINE_SOURCE, blank_lines=True)

    assert result == (
        "a = 2\nb = 1\n\n"
        "# note for x\n[x]\np = 1\n\n"
        "[y]\nq = 1\n\n"
        "[[z]]\nr = 1\n\n"
        "[[z]]\nr = 2\n"
    )


@pytest.mark.parametrize("blank_lines", [False, True])
def test_grouped_keys_keep_their_heading_and_group_order(*, blank_lines: bool) -> None:
    source = (
        "[dependencies]\n# internal\nzeta = 1\nalpha = 2\n"
        "\n# external\nyak = 3\nbee = 4\n"
    )
    expected = (
        "[dependencies]\n# internal\nalpha = 2\nzeta = 1\n"
        "\n# external\nbee = 4\nyak = 3\n"
    )

    result = sort_toml(source, grouped=True, blank_lines=blank_lines)

    assert result == expected
    assert tomllib.loads(result) == tomllib.loads(source)
    assert sort_toml(result, grouped=True, blank_lines=blank_lines) == result


def test_grouped_blank_line_normalization_keeps_comment_sides_and_crlf() -> None:
    source = (
        "[deps]\n# first\nz.q = 1\n# attached\na = 2\n# end of first\n"
        "\n \n# second\ny = 3\nb = 4\n"
    ).replace("\n", "\r\n")
    expected = (
        "[deps]\n# first\n# attached\na = 2\nz.q = 1\n# end of first\n"
        "\n# second\nb = 4\ny = 3\n"
    ).replace("\n", "\r\n")

    result = sort_toml(source, blank_lines=True, grouped=True)

    assert result == expected
    assert tomllib.loads(result) == tomllib.loads(source)
    assert sort_toml(result, blank_lines=True, grouped=True) == result


def test_grouped_ignores_blank_lines_inside_values_and_keeps_table_ordering() -> None:
    source = "[z]\nz = '''first\n\nsecond'''\na = 1\n\n[a]\nz = 3\na = 4\n"
    expected = "[a]\na = 4\nz = 3\n[z]\na = 1\nz = '''first\n\nsecond'''\n\n"

    result = sort_toml(source, grouped=True)

    assert result == expected
    assert tomllib.loads(result) == tomllib.loads(source)
    assert sort_toml(result, grouped=True) == result


def test_blank_lines_is_idempotent() -> None:
    result = sort_toml(_BLANK_LINE_SOURCE, blank_lines=True)

    assert sort_toml(result, blank_lines=True) == result


def test_blank_lines_is_off_by_default() -> None:
    result = sort_toml("[y]\np = 1\n\n\n[x]\nq = 1\n")

    assert result == "[x]\nq = 1\n[y]\np = 1\n\n\n"


def test_blank_lines_separates_tables_that_had_none() -> None:
    result = sort_toml("[x]\np = 1\n[x.b]\nq = 1\n[x.a]\nr = 1\n", blank_lines=True)

    assert result == "[x]\np = 1\n\n[x.a]\nr = 1\n\n[x.b]\nq = 1\n"


def test_blank_lines_never_indents_the_first_rendered_line() -> None:
    # A leading blank line lives in the document body, ahead of the super
    # table entry whose child header renders first.
    result = sort_toml("\n[a.b]\nx = 1\n", blank_lines=True)

    assert result == "[a.b]\nx = 1\n"


def test_blank_lines_strips_trailing_blank_lines() -> None:
    result = sort_toml("[x]\np = 1\n\n\n", blank_lines=True)

    assert result == "[x]\np = 1\n"


def test_blank_lines_leaves_multiline_string_values_untouched() -> None:
    source = 'b = """\nline\n\n\nline\n"""\na = 1\n'

    result = sort_toml(source, blank_lines=True)

    assert result == 'a = 1\nb = """\nline\n\n\nline\n"""\n'


def test_blank_lines_reuses_crlf_line_endings() -> None:
    # Mixed-ending sources reach the sorter unnormalized, so an inserted
    # blank line has to match the endings already in the file.
    source = "[x]\r\np = 1\r\n[y]\r\nq = 1\r\n"

    result = sort_toml(source, blank_lines=True)

    assert result == "[x]\r\np = 1\r\n\r\n[y]\r\nq = 1\r\n"


def test_blank_lines_does_not_double_before_a_super_table_sibling() -> None:
    # The separator after [a.z] belongs to that table's tail; the super table
    # [b] renders no header, so its first child must not add a second one.
    source = "[a.z]\nx = 1\n[b.c]\ny = 2\n"

    result = sort_toml(source, blank_lines=True)

    assert result == "[a.z]\nx = 1\n\n[b.c]\ny = 2\n"


def test_blank_lines_separates_a_super_table_that_follows_a_key() -> None:
    source = "a = 1\n[b.c]\ny = 2\n"

    result = sort_toml(source, blank_lines=True)

    assert result == "a = 1\n\n[b.c]\ny = 2\n"


def test_blank_lines_normalizes_segments_that_scope_leaves_unsorted() -> None:
    source = "[y]\nb = 1\n\n\na = 2\n\n\n[x]\np = 1\n"

    result = sort_toml(source, scope=Scope.KEYS, blank_lines=True)

    assert result == "[y]\na = 2\nb = 1\n\n[x]\np = 1\n"


def test_blank_lines_with_source_lacking_a_trailing_newline() -> None:
    result = sort_toml("[y]\nq = 1\n\n\n[x]\np = 1", blank_lines=True)

    assert result == "[x]\np = 1\n\n[y]\nq = 1\n"


def test_blank_lines_in_a_comment_only_document() -> None:
    result = sort_toml("# one\n\n\n# two\n", blank_lines=True)

    assert result == "# one\n# two\n"


def test_blank_lines_reuses_crlf_when_separating_empty_tables() -> None:
    # An empty table's body holds no trivia to copy an ending from, so it has
    # to come from the header that declared it.
    result = sort_toml("[x]\r\n[y]\r\n", blank_lines=True)

    assert result == "[x]\r\n\r\n[y]\r\n"


def test_blank_lines_reuses_crlf_when_separating_empty_aot_elements() -> None:
    result = sort_toml("[[z]]\r\n[[z]]\r\n", blank_lines=True)

    assert result == "[[z]]\r\n\r\n[[z]]\r\n"


def test_blank_lines_reuses_crlf_after_a_dotted_key() -> None:
    # A dotted key-value parses as a Table wrapper whose own trail is a bare
    # newline; the CRLF lives on the value nested inside it.
    result = sort_toml("z.y = 1\r\n[t]\r\nq = 1\r\n", blank_lines=True)

    assert result == "z.y = 1\r\n\r\n[t]\r\nq = 1\r\n"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("value = [1,2]\n", "value = [ 1, 2 ]\n"),
        ("value = [1 ,  2]\n", "value = [ 1, 2 ]\n"),
        ("value = [ 1, 2 ]\n", "value = [ 1, 2 ]\n"),
        ("value = [1, 2,]\n", "value = [ 1, 2, ]\n"),
        ("value = [1,2]\r\n", "value = [ 1, 2 ]\r\n"),
        ("value = [[1,2],[3,4]]\n", "value = [ [ 1, 2 ], [ 3, 4 ] ]\n"),
    ],
)
def test_sort_toml_normalizes_single_line_array_separators(
    source: str, expected: str
) -> None:
    result = sort_toml(source)

    assert result == expected
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()
    assert sort_toml(result) == result


def test_sort_toml_keeps_empty_array_untouched() -> None:
    assert sort_toml("value = []\n") == "value = []\n"


def test_sort_toml_without_line_width_keeps_long_array_on_one_line() -> None:
    source = 'value = [ "aaaa", "bbbb", "cccc" ]\n'

    assert sort_toml(source) == source


def test_sort_toml_expands_array_wider_than_line_width() -> None:
    source = 'value = [ "aaaa", "bbbb", "cccc" ]\n'

    result = sort_toml(source, line_width=20)

    assert result == 'value = [\n    "aaaa",\n    "bbbb",\n    "cccc",\n]\n'
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()
    assert sort_toml(result, line_width=20) == result


def test_sort_toml_leaves_an_array_on_one_line_when_expanding_multiplies_it() -> None:
    # Each element would repeat the 200-column indent: about 82x the line.
    source = " " * 200 + "value = [" + ", ".join("1" * 400) + "]\n"

    result = sort_toml(source, line_width=10)

    assert "\n" not in result.rstrip("\n")
    assert tomllib.loads(result) == tomllib.loads(source)
    assert sort_toml(result, line_width=10) == result


def test_sort_toml_output_stays_linear_in_the_input_under_line_width() -> None:
    sizes: list[float] = []
    for scale in (1, 2, 4):
        source = " " * (100 * scale) + "a = [" + ",".join("1" * (1000 * scale)) + "]\n"
        sizes.append(len(sort_toml(source, line_width=10)) / len(source))

    assert max(sizes) <= 16


@pytest.mark.parametrize("values", range(10, 20))
def test_sort_toml_never_expands_a_line_past_the_ratio(values: int) -> None:
    # Around 15 one-digit values under a 1,000-column indent the expanded
    # array alone stays under 16x the line while line + lead goes over.
    source = " " * 1000 + "value = [" + ", ".join("1" * values) + "]\n"

    result = sort_toml(source, line_width=10)

    assert len(result) <= 16 * len(source)


def test_sort_toml_still_expands_an_ordinary_indented_array() -> None:
    source = "[t]\n" + " " * 16 + "value = [" + ", ".join("1" * 30) + "]\n"

    result = sort_toml(source, line_width=40)

    assert result.count("\n") == 33
    assert tomllib.loads(result) == tomllib.loads(source)


def test_sort_toml_keeps_array_at_exactly_line_width() -> None:
    source = "value = [ 1, 2 ]\n"
    assert len(source.rstrip("\n")) == 16

    assert sort_toml(source, line_width=16) == source
    assert sort_toml(source, line_width=15) != source


def test_sort_toml_counts_indent_toward_line_width() -> None:
    source = "[t]\n  value = [ 1, 2 ]\n"

    assert sort_toml(source, line_width=18) == source
    assert sort_toml(source, line_width=17) != source


def test_sort_toml_leaves_multiline_array_untouched_under_line_width() -> None:
    source = "value = [\n    1,\n    2,\n]\n"

    assert sort_toml(source, line_width=80) == source


def test_sort_toml_ignores_trailing_comment_for_line_width() -> None:
    source = "value = [ 1, 2 ]  # a very long trailing comment goes here\n"

    assert sort_toml(source, line_width=30) == source


@pytest.mark.parametrize(
    "source",
    [
        "a.b = [ 1, 2 ]\n",
        "[t]\n  a.b = [ 1, 2 ]\n",
        "a . b = [ 1, 2 ]\n",
    ],
)
def test_sort_toml_counts_dotted_key_prefix_toward_line_width(source: str) -> None:
    width = len(source.splitlines()[-1])

    assert sort_toml(source, line_width=width) == source
    assert sort_toml(source, line_width=width - 1) != source


def test_sort_toml_never_expands_empty_array() -> None:  # trufflehog:ignore
    source = "value = []\n"

    assert sort_toml(source, line_width=1) == source


@pytest.mark.parametrize(
    "source",
    [
        "value = [1,2]\r\n",
        "[t]\r\n  value = [1,2]\r\n",
        "a.value = [1,2]\r\n",
        "[[u]]\r\nvalue = [1,2]\r\n",
    ],
)
def test_sort_toml_expands_arrays_in_the_source_line_ending(source: str) -> None:
    result = sort_toml(source, line_width=1)

    assert "\n" not in result.replace("\r\n", ""), "expansion inserted a bare LF"
    assert tomlkit.parse(result).unwrap() == tomlkit.parse(source).unwrap()
    assert sort_toml(result, line_width=1) == result


def test_sort_toml_expands_a_mixed_ending_document_per_line() -> None:
    # The CLI hands mixed sources through unnormalized, so each array has to
    # take the ending of the line it sits on.
    result = sort_toml("a = 1\nvalue = [1,2]\r\n", line_width=1)

    assert result == "a = 1\nvalue = [\r\n    1,\r\n    2,\r\n]\r\n"
