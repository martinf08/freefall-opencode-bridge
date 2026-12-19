from __future__ import annotations

import pytest

from freefall_opencode_bridge import jsonc

SAMPLE = """{
  // Leading comment about the model.
  "model": "opencode-go/deepseek-v4.1-flash#max", /* inline block */
  "mcp": {
    "servers": {
      // GitHub MCP server.
      "github": {
        "type": "remote",
        "url": "https://api.githubcopilot.com/mcp/",
      },
      "todoist": {
        "type": "remote",
        "url": "https://ai.todoist.net/mcp",
        "disabled": false
      }
    }
  },
}
"""


class TestParsing:
    def test_comments_trailing_commas_and_all_scalar_types(self) -> None:
        text = """
        // line
        {
          /* block */
          "string": "value // not a comment /* neither */ { }",
          "escaped": "quote: \\" backslash: \\\\ unicode: \\u00e9",
          "int": -12,
          "float": 3.5e2,
          "exp": 1e-3,
          "yes": true,
          "no": false,
          "nothing": null,
          "array": [1, "two", false, null,],
          "nested": { "a": [ { "b": 2 }, ], },
        }
        """
        value = jsonc.loads_jsonc(text)
        assert value == {
            "string": "value // not a comment /* neither */ { }",
            "escaped": 'quote: " backslash: \\ unicode: é',
            "int": -12,
            "float": 350.0,
            "exp": 0.001,
            "yes": True,
            "no": False,
            "nothing": None,
            "array": [1, "two", False, None],
            "nested": {"a": [{"b": 2}]},
        }

    def test_empty_containers(self) -> None:
        assert jsonc.loads_jsonc("{}") == {}
        assert jsonc.loads_jsonc("[ /* nothing */ ]") == []
        assert jsonc.loads_jsonc('{"a": {}, "b": []}') == {"a": {}, "b": []}

    def test_root_scalar_and_array(self) -> None:
        assert jsonc.loads_jsonc('"hello"') == "hello"
        assert jsonc.loads_jsonc("[1, 2,]") == [1, 2]

    @pytest.mark.parametrize(
        ("text", "fragment"),
        [
            ("", "empty document"),
            ("// only a comment\n", "empty document"),
            ("{", "unterminated object"),
            ("[1, 2", "unterminated array"),
            ('{"a": 1} trailing', "unexpected trailing content"),
            ('{"a" 1}', "expected ':'"),
            ("{a: 1}", "expected a double-quoted property name"),
            ('{"a": "unterminated}', "unterminated string"),
            ('{"a": "\\q"}', "invalid escape"),
            ('{"a": "\\u12zz"}', "invalid unicode escape"),
            ('{"a": "line\nbreak"}', "control character"),
            ("/* unterminated", "unterminated block comment"),
            ('{"a": 01}', "expected ',' or '}'"),
            ("[1 2]", "expected ',' or ']'"),
            ('{"a": 1 "b": 2}', "expected ',' or '}'"),
            ("@", "unexpected character"),
            ("[1,,2]", "unexpected character"),
            ('{"a": }', "unexpected character"),
        ],
    )
    def test_invalid_documents(self, text: str, fragment: str) -> None:
        with pytest.raises(jsonc.JsoncError) as info:
            jsonc.parse_jsonc(text)
        assert fragment in str(info.value)

    def test_error_reports_line_and_column(self) -> None:
        with pytest.raises(jsonc.JsoncError) as info:
            jsonc.parse_jsonc('{\n  "a": @\n}')
        assert "line 2" in str(info.value)
        assert "column 8" in str(info.value)

    def test_duplicate_keys_last_wins_when_reading(self) -> None:
        assert jsonc.get_value('{"a": 1, "a": 2}', ["a"]) == 2

    def test_get_value_and_find_node(self) -> None:
        assert jsonc.get_value(SAMPLE, ["mcp", "servers", "todoist", "disabled"]) is False
        assert jsonc.get_value(SAMPLE, ["mcp", "servers", "missing"]) is None
        assert jsonc.get_value(SAMPLE, ["model", "extra"]) is None
        node = jsonc.find_node(SAMPLE, ["model"])
        assert isinstance(node, jsonc.JsonScalar)
        assert SAMPLE[node.start : node.end] == '"opencode-go/deepseek-v4.1-flash#max"'


class TestPatchSet:
    def test_replace_existing_value_preserves_comments_and_layout(self) -> None:
        updated = jsonc.patch_set(SAMPLE, ["model"], "opencode-go/deepseek-v4.1-flash")
        assert jsonc.get_value(updated, ["model"]) == "opencode-go/deepseek-v4.1-flash"
        assert "// Leading comment about the model." in updated
        assert "/* inline block */" in updated
        assert "// GitHub MCP server." in updated
        assert '"github"' in updated and '"todoist"' in updated
        # Replaced value fits on the same line instead of breaking the layout.
        assert '  "model": "opencode-go/deepseek-v4.1-flash", /* inline block */' in updated
        assert updated.count("\n") == SAMPLE.count("\n")

    def test_insert_nested_path_creates_missing_objects(self) -> None:
        text = '{\n  "model": "x"\n}\n'
        entry = {"type": "local", "command": ["C:\\\\freefall.exe", "mcp"], "codemode": False}
        updated = jsonc.patch_set(text, ["mcp", "servers", "freefall"], entry)
        assert jsonc.get_value(updated, ["mcp", "servers", "freefall"]) == entry
        assert jsonc.get_value(updated, ["model"]) == "x"
        reparsed = jsonc.loads_jsonc(updated)
        assert reparsed == {"model": "x", "mcp": {"servers": {"freefall": entry}}}
        assert updated.startswith('{\n  "model": "x",\n  "mcp": {\n    "servers": {\n')
        assert "      }\n    }\n  }\n}" in updated

    def test_insert_inside_existing_object_without_trailing_comma(self) -> None:
        updated = jsonc.patch_set(SAMPLE, ["mcp", "servers", "freefall"], {"type": "local"})
        assert jsonc.get_value(updated, ["mcp", "servers", "freefall"]) == {"type": "local"}
        assert '"disabled": false\n      },\n      "freefall": {' in updated
        assert "// GitHub MCP server." in updated
        reparsed = jsonc.loads_jsonc(updated)
        assert list(reparsed["mcp"]["servers"]) == ["github", "todoist", "freefall"]
        assert reparsed["mcp"]["servers"]["todoist"]["disabled"] is False

    def test_insert_inside_existing_object_with_trailing_comma_and_comment(self) -> None:
        text = (
            '{\n  "servers": {\n    "github": { "type": "remote" }, // keep this comment\n  }\n}\n'
        )
        updated = jsonc.patch_set(text, ["servers", "freefall"], {"type": "local"})
        reparsed = jsonc.loads_jsonc(updated)
        assert set(reparsed["servers"]) == {"github", "freefall"}
        assert "// keep this comment" in updated
        lines = updated.splitlines()
        assert any(line.strip().startswith('"freefall"') for line in lines)
        # The new property is inserted after the comment, not before it.
        github_line = next(i for i, line in enumerate(lines) if '"github"' in line)
        assert "// keep this comment" in lines[github_line]
        assert lines[github_line + 1].strip().startswith('"freefall"')

    def test_insert_flat_objects(self) -> None:
        assert jsonc.loads_jsonc(jsonc.patch_set("{}", ["a"], 1)) == {"a": 1}
        assert jsonc.loads_jsonc(jsonc.patch_set('{"a": 1}', ["b"], 2)) == {"a": 1, "b": 2}
        assert jsonc.loads_jsonc(jsonc.patch_set('{"a": 1,}', ["b"], 2)) == {"a": 1, "b": 2}
        assert jsonc.loads_jsonc(jsonc.patch_set("{ }", ["a"], {"b": [1, 2]})) == {
            "a": {"b": [1, 2]}
        }

    def test_empty_object_with_existing_comment(self) -> None:
        updated = jsonc.patch_set("{\n  // TODO\n}", ["a"], 1)
        assert jsonc.loads_jsonc(updated) == {"a": 1}
        assert "// TODO" in updated

    def test_crlf_line_endings_preserved(self) -> None:
        text = '{\r\n  "a": 1\r\n}\r\n'
        updated = jsonc.patch_set(text, ["b"], {"c": 2})
        assert "\r\n" in updated
        assert updated.replace("\r\n", "").find("\n") == -1
        assert jsonc.loads_jsonc(updated) == {"a": 1, "b": {"c": 2}}

    def test_tab_indentation_preserved(self) -> None:
        text = '{\n\t"a": 1\n}\n'
        updated = jsonc.patch_set(text, ["b"], {"c": 2})
        assert '\n\t"b": {\n\t\t"c": 2\n\t}\n' in updated
        assert jsonc.loads_jsonc(updated) == {"a": 1, "b": {"c": 2}}

    def test_four_space_indentation_detected(self) -> None:
        text = '{\n    "a": 1\n}\n'
        updated = jsonc.patch_set(text, ["b"], {"c": 2})
        assert '\n    "b": {\n        "c": 2\n    }\n' in updated

    def test_unicode_values_are_not_escaped(self) -> None:
        updated = jsonc.patch_set("{}", ["label"], "Actualités")
        assert "Actualités" in updated
        assert jsonc.get_value(updated, ["label"]) == "Actualités"

    def test_idempotent(self) -> None:
        once = jsonc.patch_set(SAMPLE, ["mcp", "servers", "freefall"], {"type": "local"})
        twice = jsonc.patch_set(once, ["mcp", "servers", "freefall"], {"type": "local"})
        assert once == twice

    def test_replaces_last_duplicate_key(self) -> None:
        updated = jsonc.patch_set('{"a": 1, "a": 2}', ["a"], 3)
        assert jsonc.get_value(updated, ["a"]) == 3

    def test_errors(self) -> None:
        with pytest.raises(jsonc.JsoncError):
            jsonc.patch_set("[]", ["a"], 1)
        with pytest.raises(jsonc.JsoncError):
            jsonc.patch_set('{"a": "text"}', ["a", "b"], 1)
        with pytest.raises(jsonc.JsoncError):
            jsonc.patch_set("{}", [], 1)
        with pytest.raises(jsonc.JsoncError):
            jsonc.patch_set("{bad", ["a"], 1)


class TestPatchUnset:
    def test_remove_last_property(self) -> None:
        updated, changed = jsonc.patch_unset(SAMPLE, ["mcp", "servers", "todoist"])
        assert changed is True
        assert jsonc.get_value(updated, ["mcp", "servers", "todoist"]) is None
        assert jsonc.get_value(updated, ["mcp", "servers", "github", "type"]) == "remote"
        assert "// GitHub MCP server." in updated
        assert '"todoist"' not in updated
        reparsed = jsonc.loads_jsonc(updated)
        assert list(reparsed["mcp"]["servers"]) == ["github"]

    def test_remove_middle_property_keeps_valid_commas(self) -> None:
        text = '{\n  "a": 1,\n  "b": 2,\n  "c": 3\n}\n'
        updated, changed = jsonc.patch_unset(text, ["b"])
        assert changed is True
        assert jsonc.loads_jsonc(updated) == {"a": 1, "c": 3}
        assert updated == '{\n  "a": 1,\n  "c": 3\n}\n'

    def test_remove_first_property(self) -> None:
        text = '{\n  "a": 1,\n  "b": 2\n}\n'
        updated, changed = jsonc.patch_unset(text, ["a"])
        assert changed is True
        assert jsonc.loads_jsonc(updated) == {"b": 2}
        assert updated == '{\n  "b": 2\n}\n'

    def test_remove_only_property(self) -> None:
        updated, changed = jsonc.patch_unset('{\n  "only": true\n}\n', ["only"])
        assert changed is True
        assert jsonc.loads_jsonc(updated) == {}

    def test_nested_remove_and_absent_path(self) -> None:
        updated, changed = jsonc.patch_unset(SAMPLE, ["mcp", "servers", "github"])
        assert changed is True
        assert "github" not in jsonc.loads_jsonc(updated)["mcp"]["servers"]
        assert jsonc.get_value(updated, ["model"]) == "opencode-go/deepseek-v4.1-flash#max"

        same, changed = jsonc.patch_unset(updated, ["mcp", "servers", "github"])
        assert changed is False and same == updated
        same, changed = jsonc.patch_unset(SAMPLE, ["missing", "deep"])
        assert changed is False and same == SAMPLE
        same, changed = jsonc.patch_unset(SAMPLE, ["model", "deep"])
        assert changed is False and same == SAMPLE
        same, changed = jsonc.patch_unset("[]", ["a"])
        assert changed is False and same == "[]"
        with pytest.raises(jsonc.JsoncError):
            jsonc.patch_unset(SAMPLE, [])

    def test_remove_all_duplicate_keys(self) -> None:
        updated, changed = jsonc.patch_unset('{"a": 1, "a": 2, "b": 3}', ["a"])
        assert changed is True
        assert jsonc.loads_jsonc(updated) == {"b": 3}
        same, changed = jsonc.patch_unset(updated, ["a"])
        assert changed is False and same == updated

    def test_inline_object_removal(self) -> None:
        updated, changed = jsonc.patch_unset('{"a": 1, "b": 2}', ["a"])
        assert changed is True and jsonc.loads_jsonc(updated) == {"b": 2}
        updated, changed = jsonc.patch_unset('{"a": 1, "b": 2}', ["b"])
        assert changed is True and jsonc.loads_jsonc(updated) == {"a": 1}

    def test_property_sharing_line_with_previous_is_removed_cleanly(self) -> None:
        text = '{\n  "a": 1, "b": 2,\n  "c": 3\n}\n'
        updated, changed = jsonc.patch_unset(text, ["b"])
        assert changed is True
        assert jsonc.loads_jsonc(updated) == {"a": 1, "c": 3}

    def test_crlf_preserved_on_remove(self) -> None:
        text = '{\r\n  "a": 1,\r\n  "b": 2\r\n}\r\n'
        updated, changed = jsonc.patch_unset(text, ["b"])
        assert changed is True
        assert "\r\n" in updated
        assert updated.replace("\r\n", "").find("\n") == -1
        assert jsonc.loads_jsonc(updated) == {"a": 1}

    def test_comment_before_removed_property_is_kept(self) -> None:
        text = '{\n  // about a\n  "a": 1,\n  // about b\n  "b": 2\n}\n'
        updated, changed = jsonc.patch_unset(text, ["b"])
        assert changed is True
        assert "// about a" in updated
        assert jsonc.loads_jsonc(updated) == {"a": 1}
