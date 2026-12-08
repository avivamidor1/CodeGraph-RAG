from codegraph.ingestion.parser import node_lines, parse_python, python_language


def test_valid_source_has_no_issues() -> None:
    parsed = parse_python(b"def f(x):\n    return x\n\n\nclass A:\n    pass\n", path="ok.py")
    assert parsed.path == "ok.py"
    assert not parsed.has_errors
    assert parsed.root.type == "module"
    assert [child.type for child in parsed.root.children] == [
        "function_definition",
        "class_definition",
    ]


def test_language_is_loaded_once() -> None:
    assert python_language() is python_language()


def test_missing_token_is_reported_with_its_position() -> None:
    parsed = parse_python(b"x = 1\ndef f(:\n    pass\n")
    assert parsed.has_errors
    missing = [issue for issue in parsed.issues if issue.kind == "missing"]
    assert [(issue.line, issue.column, issue.detail) for issue in missing] == [(2, 7, ")")]


def test_unparseable_text_is_reported_and_the_rest_still_parses() -> None:
    source = b"def good():\n    return 1\n\n\nx = = 2\n\n\ndef also_good():\n    pass\n"
    parsed = parse_python(source)
    errors = [issue for issue in parsed.issues if issue.kind == "error"]
    assert errors and all(issue.line == 5 for issue in errors)
    names = [
        child.child_by_field_name("name").text
        for child in parsed.root.children
        if child.type == "function_definition"
    ]
    assert names == [b"good", b"also_good"]


def test_issue_str_is_readable() -> None:
    issue = parse_python(b"def f(:\n    pass\n").issues[0]
    assert str(issue) == "1:7: missing ')'"


def test_node_lines_are_one_based_and_inclusive() -> None:
    parsed = parse_python(b"import os\n\n@dec\ndef f():\n    pass\n")
    decorated = parsed.root.children[1]
    assert decorated.type == "decorated_definition"
    assert node_lines(decorated) == (3, 5)
    assert node_lines(parsed.root) == (1, 5)  # ends at column 0 of line 6, so line 5
