from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import unicodedata
from dataclasses import replace
from pathlib import Path
from typing import Optional
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import automover  # noqa: E402


class TtyIO(io.StringIO):
    def isatty(self) -> bool:
        return True


SAMPLE = """\
# sample automover config
photos:
  target_path: pictures
  move_targets:
    files: true
    folders: false
  keywords:
    - IMG
    - photo
docs:
  target_path: documents
  move_targets:
    files: true
    folders: true
  keywords:
    - invoice
    - report
"""

METADATA_SAMPLE = """\
kelly:
  target_path: sorted/Kelly
  move_targets:
    files: false
    folders: true
  metadata:
    file: metadata.json
    fields:
      - 作者ID
    keywords:
      - author-123
    match: exact
"""


def write_tree(files: dict[str, str | None]) -> tempfile.TemporaryDirectory:
    """Create a temp dir. Value None means a directory; str means file contents."""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    for rel, content in files.items():
        path = root / rel
        if content is None:
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    return tmp


def run(
    cwd: Path,
    argv: list[str],
    stdin_text: str = "",
    tty: bool = False,
    config_dir: Optional[Path] = None,
) -> tuple[int, str, str]:
    stdin: io.StringIO = TtyIO(stdin_text) if tty else io.StringIO(stdin_text)
    stdout = TtyIO() if tty else io.StringIO()
    stderr = io.StringIO()
    original_cwd = Path.cwd()
    try:
        os.chdir(config_dir if config_dir is not None else cwd)
        code = automover.main(
            ["--scan-path", str(cwd), *argv],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )
    finally:
        os.chdir(original_cwd)
    return code, stdout.getvalue(), stderr.getvalue()


class YamlLoaderTests(unittest.TestCase):
    def test_parses_comments_and_booleans(self):
        data = automover.load_simple_yaml(SAMPLE)
        self.assertEqual(set(data), {"photos", "docs"})
        self.assertTrue(data["photos"]["move_targets"]["files"])
        self.assertFalse(data["photos"]["move_targets"]["folders"])
        self.assertEqual(data["docs"]["keywords"], ["invoice", "report"])

    def test_quoted_strings_and_inline_comments(self):
        text = """\
group:
  target_path: "my folder"  # comment
  move_targets:
    files: true
    folders: false
  keywords:
    - "hello world"
    - plain
"""
        data = automover.load_simple_yaml(text)
        self.assertEqual(data["group"]["target_path"], "my folder")
        self.assertEqual(data["group"]["keywords"][0], "hello world")

    def test_rejects_tabs(self):
        with self.assertRaises(automover.ConfigError) as ctx:
            automover.load_simple_yaml("group:\n\ttarget_path: x\n")
        self.assertIn("tabs", str(ctx.exception))

    def test_rejects_duplicate_keys(self):
        with self.assertRaises(automover.ConfigError):
            automover.load_simple_yaml("a: 1\na: 2\n")

    def test_same_indent_lists(self):
        text = """\
group:
  target_path: out
  keywords:
  - first
  - second
"""
        data = automover.load_simple_yaml(text)
        self.assertEqual(data["group"]["keywords"], ["first", "second"])

    def test_empty_file(self):
        with self.assertRaises(automover.ConfigError):
            automover.load_simple_yaml("\n# only comments\n")


class MoveTargetTemplateTests(unittest.TestCase):
    CONFIG = """\
move_target_templates:
  documents:
    files: true
    folders: false
    types:
      - documents
    extensions:
      - eml
invoices:
  target_path: invoices
  move_targets: documents
  keywords:
    - invoice
reports:
  target_path: reports
  move_targets: documents
  keywords:
    - report
"""

    def test_matches_inline_groups_and_preserves_order(self):
        inline = self.CONFIG.split("invoices:", 1)[1]
        inline = "invoices:" + inline
        inline = inline.replace(
            "  move_targets: documents",
            "  move_targets:\n    files: true\n    folders: false\n"
            "    types:\n      - documents\n    extensions:\n      - eml",
        )
        with tempfile.TemporaryDirectory() as name:
            cwd = Path(name)
            expected = automover.validate_groups(automover.load_simple_yaml(inline), cwd)
            actual = automover.validate_groups(automover.load_simple_yaml(self.CONFIG), cwd)
            self.assertEqual(actual, expected)
            # Definitions can follow their users without affecting group order.
            section, groups = self.CONFIG.split("invoices:", 1)
            reordered = "invoices:" + groups + section
            self.assertEqual(
                automover.validate_groups(automover.load_simple_yaml(reordered), cwd),
                expected,
            )

    def test_validate_dry_run_and_apply(self):
        with write_tree({
            "automover.yaml": self.CONFIG,
            "invoice.pdf": "invoice",
            "report.eml": "report",
            "invoice.jpg": "unmatched",
            "invoice_folder": None,
        }) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--validate"])
            self.assertEqual(code, 0, err)
            self.assertIn("(2 group(s))", out)
            code, out, err = run(cwd, [])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "invoice.pdf").exists())
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "invoices/invoice.pdf").is_file())
            self.assertTrue((cwd / "reports/report.eml").is_file())
            self.assertTrue((cwd / "invoice.jpg").is_file())
            self.assertTrue((cwd / "invoice_folder").is_dir())

    def test_rejects_unknown_template(self):
        text = self.CONFIG.replace("move_targets: documents", "move_targets: missing")
        with tempfile.TemporaryDirectory() as name:
            with self.assertRaisesRegex(automover.ConfigError, "unknown move_targets template 'missing'"):
                automover.validate_groups(automover.load_simple_yaml(text), Path(name))

    def test_rejects_invalid_templates_even_when_unused(self):
        invalid = [
            "move_target_templates: nope\n",
            "move_target_templates:\n",
            "move_target_templates:\n  unused: other\n",
            "move_target_templates:\n  unused:\n    files: true\n",
            "move_target_templates:\n  unused:\n    files: true\n    folders: false\n    typo: true\n",
            "move_target_templates:\n  unused:\n    files: false\n    folders: false\n",
            "move_target_templates:\n  unused:\n    files: false\n    folders: true\n    types:\n      - image\n",
            "move_target_templates:\n  unused:\n    files: true\n    folders: false\n    types:\n      - unknown\n",
        ]
        for section in invalid:
            with self.subTest(section=section), tempfile.TemporaryDirectory() as name:
                with self.assertRaises(automover.ConfigError):
                    automover.validate_groups(automover.load_simple_yaml(section + SAMPLE), Path(name))

    def test_templates_alone_are_not_a_valid_config(self):
        section = self.CONFIG.split("invoices:", 1)[0]
        with tempfile.TemporaryDirectory() as name:
            with self.assertRaisesRegex(automover.ConfigError, "at least one group"):
                automover.validate_groups(automover.load_simple_yaml(section), Path(name))

    def test_folder_template_still_requires_group_name_matchers(self):
        text = """\
move_target_templates:
  folders:
    files: false
    folders: true
albums:
  target_path: albums
  move_targets: folders
"""
        with tempfile.TemporaryDirectory() as name:
            with self.assertRaisesRegex(automover.ConfigError, "requires keywords or globs"):
                automover.validate_groups(automover.load_simple_yaml(text), Path(name))

    def test_template_names_can_match_group_fields(self):
        text = """\
move_target_templates:
  target_path:
    files: true
    folders: false
  move_targets:
    files: true
    folders: false
photos:
  target_path: pictures
  move_targets: target_path
  keywords:
    - photo
"""
        with tempfile.TemporaryDirectory() as name:
            groups = automover.validate_groups(automover.load_simple_yaml(text), Path(name))
            self.assertEqual([g.name for g in groups], ["photos"])

    def test_legacy_group_named_move_target_templates(self):
        text = SAMPLE.replace("photos:", "move_target_templates:")
        with tempfile.TemporaryDirectory() as name:
            groups = automover.validate_groups(automover.load_simple_yaml(text), Path(name))
            self.assertEqual([g.name for g in groups], ["move_target_templates", "docs"])


class SchemaTests(unittest.TestCase):
    def test_validate_ok(self):
        with write_tree({"automover.yaml": SAMPLE}) as name:
            cwd = Path(name)
            groups = automover.load_config(cwd / "automover.yaml", cwd)
            self.assertEqual([g.name for g in groups], ["photos", "docs"])
            self.assertEqual(groups[0].target, (cwd / "pictures").resolve())

    def test_shipped_example_loads(self):
        example = ROOT / "examples" / "automover.yaml"
        with tempfile.TemporaryDirectory() as name:
            cwd = Path(name)
            groups = automover.load_config(example, cwd)
        self.assertEqual(
            [g.name for g in groups],
            ["photos", "media", "documents", "archives"],
        )
        photos = groups[0]
        self.assertEqual(photos.globs, ("IMG_*", "DSC*"))
        self.assertEqual(photos.types, ("image",))
        self.assertEqual(photos.target, (example.parent / "pictures").resolve())

    def test_unknown_key(self):
        text = SAMPLE.replace("  keywords:", "  extra: 1\n  keywords:")
        with write_tree({"automover.yaml": text}) as name:
            cwd = Path(name)
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(cwd / "automover.yaml", cwd)
            self.assertIn("unknown keys", str(ctx.exception))

    def test_both_move_targets_false(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: false
    folders: false
  keywords:
    - x
"""
        with write_tree({"automover.yaml": text}) as name:
            cwd = Path(name)
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(cwd / "automover.yaml", cwd)
            self.assertIn("cannot both be false", str(ctx.exception))

    def test_empty_keywords(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: true
  keywords: []
"""
        with write_tree({"automover.yaml": text}) as name:
            cwd = Path(name)
            with self.assertRaises(automover.ConfigError):
                automover.load_config(cwd / "automover.yaml", cwd)

    def test_unknown_type(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
    types:
      - photos
"""
        with write_tree({"automover.yaml": text}) as name:
            cwd = Path(name)
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(cwd / "automover.yaml", cwd)
            self.assertIn("unknown type", str(ctx.exception))
            self.assertIn("documents", str(ctx.exception))

    def test_document_singular_rejected(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
    types:
      - document
"""
        with write_tree({"automover.yaml": text}) as name:
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(Path(name) / "automover.yaml", Path(name))
            self.assertIn("unknown type", str(ctx.exception))

    def test_types_require_files(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: false
    folders: true
    types:
      - image
  keywords:
    - foo
"""
        with write_tree({"automover.yaml": text}) as name:
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(Path(name) / "automover.yaml", Path(name))
            self.assertIn("require files: true", str(ctx.exception))

    def test_folders_require_keywords(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: true
    types:
      - image
"""
        with write_tree({"automover.yaml": text}) as name:
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(Path(name) / "automover.yaml", Path(name))
            self.assertIn("folders: true requires keywords or globs", str(ctx.exception))

    def test_files_require_some_matcher(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
"""
        with write_tree({"automover.yaml": text}) as name:
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(Path(name) / "automover.yaml", Path(name))
            self.assertIn("requires keywords, globs, types, or extensions", str(ctx.exception))

    def test_duplicate_extension_with_and_without_dot(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
    extensions:
      - jpg
      - .JPG
"""
        with write_tree({"automover.yaml": text}) as name:
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(Path(name) / "automover.yaml", Path(name))
            self.assertIn("duplicate extension", str(ctx.exception))

    def test_external_target_is_allowed_and_warned(self):
        text = """\
g:
  target_path: ../outside
  move_targets:
    files: true
    folders: true
  keywords:
    - x
"""
        with write_tree({"automover.yaml": text}) as name:
            cwd = Path(name)
            warnings: list[str] = []
            groups = automover.load_config(cwd / "automover.yaml", cwd, warnings.append)
            self.assertEqual(groups[0].target, (cwd / "../outside").resolve())
            self.assertIn("outside the scan path", warnings[0])

    def test_target_is_cwd(self):
        text = """\
g:
  target_path: .
  move_targets:
    files: true
    folders: true
  keywords:
    - x
"""
        with write_tree({"automover.yaml": text}) as name:
            cwd = Path(name)
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(cwd / "automover.yaml", cwd)
            self.assertIn("scan path", str(ctx.exception))

    def test_absolute_target(self):
        text = """\
g:
  target_path: /tmp/out
  move_targets:
    files: true
    folders: true
  keywords:
    - x
"""
        with write_tree({"automover.yaml": text}) as name:
            cwd = Path(name)
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(cwd / "automover.yaml", cwd)
            self.assertIn("relative", str(ctx.exception))

    def test_target_exists_as_file(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: true
  keywords:
    - x
"""
        with write_tree({"automover.yaml": text, "out": "not a dir"}) as name:
            cwd = Path(name)
            with self.assertRaises(automover.ConfigError) as ctx:
                automover.load_config(cwd / "automover.yaml", cwd)
            self.assertIn("not a directory", str(ctx.exception))


class FindConfigTests(unittest.TestCase):
    def test_prefers_yaml_when_both_exist(self):
        with write_tree(
            {"automover.yaml": SAMPLE, "automover.yml": SAMPLE}
        ) as name:
            warnings: list[str] = []
            path = automover.find_config(Path(name), None, warnings.append)
            self.assertTrue(path.name.endswith("automover.yaml"))
            self.assertTrue(warnings)

    def test_accepts_yml(self):
        with write_tree({"automover.yml": SAMPLE}) as name:
            path = automover.find_config(Path(name), None, lambda m: None)
            self.assertTrue(path.name.endswith("automover.yml"))

    def test_missing(self):
        with write_tree({}) as name:
            with self.assertRaises(automover.ConfigError):
                automover.find_config(Path(name), None, lambda m: None)


class MetadataTests(unittest.TestCase):
    def test_folders_require_both_name_and_metadata_through_cli(self):
        config = METADATA_SAMPLE.replace(
            "  metadata:\n",
            "  keywords:\n    - special\n"
            "  globs:\n    - 'xhslink.com_*'\n    - 'xiaohongshu.com_*'\n"
            "    - 'rednote.com_*'\n  metadata:\n",
        )
        matching = ("xhslink.com_good", "xiaohongshu.com_good", "rednote.com_good", "special")
        excluded = ("rednote.com_missing", "rednote.com_wrong", "other-platform_post")
        valid_metadata = '{"作者ID": "author-123"}'
        files = {
            "automover.yaml": config,
            "rednote.com_missing/image.jpeg": "image",
            "rednote.com_wrong/metadata.json": '{"作者ID": "other-author"}',
            "other-platform_post/metadata.json": valid_metadata,
            "rednote.com_standalone.jpeg": "standalone",
        }
        for folder in matching:
            files[f"{folder}/metadata.json"] = valid_metadata
            files[f"{folder}/image.jpeg"] = "image"
        with write_tree(files) as name:
            cwd = Path(name)
            code, out, err = run(cwd, [])
            self.assertEqual(code, 0, err)
            self.assertFalse((cwd / "sorted").exists())
            for folder in matching:
                self.assertIn(f"{folder} -> sorted/Kelly/{folder}", out)
                self.assertTrue((cwd / folder / "metadata.json").is_file())
            self.assertIn("glob: rednote.com_*, metadata: metadata.json record 1", out)
            self.assertIn("keyword: special, metadata: metadata.json record 1", out)
            for folder in excluded:
                self.assertNotIn(f"{folder} ->", out)
            code, out, err = run(cwd, ["--apply", "--verbose"])
            self.assertEqual(code, 0, err)
            self.assertEqual(
                sorted(p.name for p in (cwd / "sorted/Kelly").iterdir()), sorted(matching)
            )
            for folder in matching:
                self.assertEqual((cwd / "sorted/Kelly" / folder / "image.jpeg").read_text(), "image")
                self.assertFalse((cwd / folder).exists())
            for folder in excluded:
                self.assertTrue((cwd / folder).is_dir())
            self.assertTrue((cwd / "rednote.com_standalone.jpeg").is_file())

    def test_name_only_group_can_match_without_metadata(self):
        config = METADATA_SAMPLE.replace("kelly:\n", "kelly:\n  keywords:\n    - post\n")
        config += """\
by_name:
  target_path: sorted/Name
  move_targets:
    files: false
    folders: true
  keywords:
    - post
"""
        with write_tree({"automover.yaml": config, "post/image.jpeg": "image"}) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "sorted/Name/post/image.jpeg").is_file())
            self.assertFalse((cwd / "sorted/Kelly").exists())

    def test_schema_validates_metadata_only_group(self):
        with write_tree({"automover.yaml": METADATA_SAMPLE}) as name:
            code, out, err = run(Path(name), ["--validate"])
            self.assertEqual(code, 0, err)
            self.assertIn("Config OK", out)

    def test_schema_rejects_incompatible_file_and_folder_settings(self):
        for files, folders, expected in (
            (True, False, "metadata only matches folders; set folders: true"),
            (True, True, "use files: false for metadata-only groups"),
        ):
            data = automover.load_simple_yaml(METADATA_SAMPLE)
            data["kelly"]["move_targets"] = {"files": files, "folders": folders}
            with self.subTest(files=files, folders=folders):
                with self.assertRaisesRegex(automover.ConfigError, expected):
                    automover.validate_groups(data, ROOT)

    def test_schema_rejects_invalid_metadata_rules(self):
        cases = (
            ("file", "../metadata.json", "single filename"),
            ("file", "/metadata.json", "single filename"),
            ("file", "nested/metadata.json", "single filename"),
            ("file", "nested\\metadata.json", "single filename"),
            ("file", "..", "single filename"),
            ("file", "", "single filename"),
            ("file", None, "single filename"),
            ("fields", [], "non-empty list"),
            ("fields", ["作者ID", "作者ID"], "duplicate metadata.fields"),
            ("keywords", [123], "must contain non-empty strings"),
            ("match", "contains", "must be exact, whole_word, or person_name"),
            ("unexpected", True, "unknown keys"),
        )
        for key, value, expected in cases:
            data = automover.load_simple_yaml(METADATA_SAMPLE)
            data["kelly"]["metadata"][key] = value
            with self.subTest(key=key, value=value):
                with self.assertRaisesRegex(automover.ConfigError, expected):
                    automover.validate_groups(data, ROOT)
        for value, expected in ((None, "must be a mapping"), ({}, "missing keys")):
            data = automover.load_simple_yaml(METADATA_SAMPLE)
            data["kelly"]["metadata"] = value
            with self.subTest(metadata=value):
                with self.assertRaisesRegex(automover.ConfigError, expected):
                    automover.validate_groups(data, ROOT)

    def test_dry_run_and_apply_move_complete_folder_from_list_record(self):
        contents = json.dumps([
            {"作者ID": "other-author"},
            {"作者ID": "author-123", "作者昵称": "Kelly", "作品标签": "健身穿搭 小麦色"},
        ], ensure_ascii=False)
        with write_tree({
            "automover.yaml": METADATA_SAMPLE,
            "post_001/metadata.json": contents,
            "post_001/image.jpeg": "image",
            "post_001/nested/clip.webm": "video",
            "author-123.jpeg": "loose image",
        }) as name:
            cwd = Path(name)
            code, out, err = run(cwd, [])
            self.assertEqual(code, 0, err)
            self.assertIn("post_001 -> sorted/Kelly/post_001", out)
            self.assertIn("metadata: metadata.json record 2, 作者ID='author-123'", out)
            self.assertTrue((cwd / "post_001/image.jpeg").is_file())
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertFalse((cwd / "post_001").exists())
            self.assertEqual((cwd / "sorted/Kelly/post_001/metadata.json").read_text(), contents)
            self.assertEqual((cwd / "sorted/Kelly/post_001/image.jpeg").read_text(), "image")
            self.assertEqual((cwd / "sorted/Kelly/post_001/nested/clip.webm").read_text(), "video")
            self.assertTrue((cwd / "author-123.jpeg").is_file())

    def test_metadata_modes_unicode_and_string_fields(self):
        for mode in ("exact", "whole_word"):
            for name_form in ("NFC", "NFD"):
                for rule_form in ("NFC", "NFD"):
                    for term in ("café", "이주은"):
                        rule = automover.MetadataRule(
                            "metadata.json", ("author",),
                            (unicodedata.normalize(rule_form, term),), mode,
                        )
                        value = unicodedata.normalize(name_form, term)
                        with self.subTest(mode=mode, term=term, name_form=name_form, rule_form=rule_form):
                            reason = automover.metadata_match_reason([{"author": value}], rule)
                            self.assertIn(repr(value), reason)
                            self.assertIsNone(automover.metadata_match_reason([{"author": "unrelated"}], rule))
        rule = automover.MetadataRule("metadata.json", ("tags",), ("ive",), "whole_word")
        for value in ("live", "IVE", 123, ["ive"], {"text": "ive"}, None):
            with self.subTest(value=value):
                self.assertIsNone(automover.metadata_match_reason([{"tags": value}], rule))
        self.assertIsNotNone(automover.metadata_match_reason([{"tags": "#ive_live"}], rule))
        self.assertIsNone(automover.metadata_match_reason(
            [{"tags": "#ive_live"}], replace(rule, match="exact")
        ))
        chinese = replace(rule, keywords=("健身穿搭",))
        self.assertIsNotNone(automover.metadata_match_reason([{"tags": "健身穿搭 小麦色"}], chinese))
        self.assertIsNone(automover.metadata_match_reason(
            [{"tags": "健身女教练"}], replace(chinese, keywords=("健身",))
        ))

    def test_default_mode_and_any_selected_field(self):
        data = automover.load_simple_yaml(METADATA_SAMPLE)
        del data["kelly"]["metadata"]["match"]
        data["kelly"]["metadata"]["fields"] = ["missing", "作品标签"]
        data["kelly"]["metadata"]["keywords"] = ["unrelated", "健身穿搭"]
        rule = automover.validate_groups(data, ROOT)[0].metadata
        self.assertEqual(rule.match, "whole_word")
        self.assertIsNotNone(automover.metadata_match_reason([{"作品标签": "健身穿搭 小麦色"}], rule))
        self.assertIsNone(automover.metadata_match_reason([{"作者ID": "健身穿搭"}], rule))

    def test_person_name_mode_and_case_sensitive(self):
        rule = automover.MetadataRule(
            "metadata.json", ("tags",), ("Karina",), "person_name"
        )
        # Default is case-sensitive, like every other mode.
        self.assertIsNone(automover.metadata_match_reason([{"tags": "#KARINA"}], rule))
        folded = replace(rule, case_sensitive=False)
        # person_name matches names embedded in unsegmented text.
        self.assertIsNotNone(automover.metadata_match_reason([{"tags": "#karina_aespa"}], folded))
        self.assertIsNotNone(automover.metadata_match_reason([{"tags": "카리나 karina"}], folded))
        self.assertIsNone(automover.metadata_match_reason([{"tags": "unrelated"}], folded))
        # case_sensitive folds comparison for exact and whole_word modes too.
        exact = replace(rule, match="exact", case_sensitive=False)
        self.assertIsNotNone(automover.metadata_match_reason([{"tags": "KARINA"}], exact))
        self.assertIsNone(automover.metadata_match_reason([{"tags": "KARINA "}], exact))
        whole_word = replace(rule, match="whole_word", case_sensitive=False)
        self.assertIsNotNone(automover.metadata_match_reason([{"tags": "#KARINA"}], whole_word))
        self.assertIsNone(automover.metadata_match_reason([{"tags": "#KARINAS"}], whole_word))

    def test_context_keywords_require_context_in_same_record(self):
        data = automover.load_simple_yaml(METADATA_SAMPLE)
        data["kelly"]["metadata"]["fields"] = ["tags", "title", "desc"]
        data["kelly"]["metadata"]["keywords"] = ["冬天", "author-123"]
        data["kelly"]["metadata"]["match"] = "person_name"
        data["kelly"]["metadata"]["case_sensitive"] = False
        data["kelly"]["metadata"]["context_keywords"] = {"冬天": ["aespa", "에스파"]}
        rule = automover.validate_groups(data, ROOT)[0].metadata
        # A guarded keyword needs its context keyword in the same record.
        self.assertIsNone(automover.metadata_match_reason([{"tags": "冬天穿搭"}], rule))
        self.assertIsNotNone(automover.metadata_match_reason([{"tags": "冬天", "title": "#aespa"}], rule))
        self.assertIsNotNone(automover.metadata_match_reason([{"tags": "冬天", "desc": "에스파 직캠"}], rule))
        # Unguarded keywords still match without context.
        self.assertIsNotNone(automover.metadata_match_reason([{"tags": "author-123"}], rule))
        # Context in a different record does not satisfy the requirement.
        self.assertIsNone(automover.metadata_match_reason([{"tags": "冬天"}, {"tags": "aespa"}], rule))

    def test_metadata_validation_case_sensitive_and_context_keywords(self):
        cases = (
            ("case_sensitive", "false", "must be a boolean"),
            ("context_keywords", {}, "must be a non-empty mapping"),
            ("context_keywords", [], "must be a non-empty mapping"),
            ("context_keywords", {"冬天": ["aespa"]}, "is not listed in metadata.keywords"),
            ("context_keywords", {"author-123": []}, "must be a non-empty list"),
            ("context_keywords", {"author-123": ["kelly", "kelly"]}, "duplicate metadata.context_keywords"),
        )
        for key, value, expected in cases:
            data = automover.load_simple_yaml(METADATA_SAMPLE)
            data["kelly"]["metadata"][key] = value
            with self.subTest(key=key, value=value):
                with self.assertRaisesRegex(automover.ConfigError, expected):
                    automover.validate_groups(data, ROOT)
        # A valid guarded keyword validates.
        data = automover.load_simple_yaml(METADATA_SAMPLE)
        data["kelly"]["metadata"]["context_keywords"] = {"author-123": ["kelly"]}
        rule = automover.validate_groups(data, ROOT)[0].metadata
        self.assertEqual(rule.context_keywords, (("author-123", ("kelly",)),))

    def test_metadata_errors_warn_once_and_name_cannot_bypass_metadata(self):
        config = METADATA_SAMPLE + METADATA_SAMPLE.replace("kelly:", "other:").replace(
            "sorted/Kelly", "sorted/Other"
        )
        # Matching the folder's name still requires valid matching metadata.
        config = config.replace("kelly:\n", "kelly:\n  keywords:\n    - post\n")
        for contents in ("{invalid", '"scalar"', '[{"作者ID": "author-123"}, 123]', "\ud800"):
            with self.subTest(contents=repr(contents)):
                with write_tree({"automover.yaml": config, "post/metadata.json": ""}) as name:
                    cwd = Path(name)
                    (cwd / "post/metadata.json").write_bytes(contents.encode("utf-8", errors="surrogatepass"))
                    code, out, err = run(cwd, ["--apply", "--verbose"])
                    self.assertEqual(code, 0, err)
                    self.assertEqual(err.count("could not read metadata"), 1)
                    self.assertIn("post/metadata.json", err)
                    self.assertIn("name/metadata requirements not satisfied", out)
                    self.assertTrue((cwd / "post/metadata.json").is_file())
                    self.assertFalse((cwd / "sorted").exists())

    def test_missing_fields_and_metadata_leave_folder_unmatched(self):
        for contents in (None, "{}", "[]", '{"作者ID": null}'):
            files = {"automover.yaml": METADATA_SAMPLE, "post/image.jpeg": "image"}
            if contents is not None:
                files["post/metadata.json"] = contents
            with self.subTest(contents=contents):
                with write_tree(files) as name:
                    code, out, err = run(Path(name), ["--apply", "--verbose"])
                    self.assertEqual(code, 0, err)
                    self.assertEqual(err, "")
                    self.assertIn("name/metadata requirements not satisfied", out)
                    self.assertTrue((Path(name) / "post/image.jpeg").is_file())

    def test_wrong_field_type_warns_and_valid_record_can_match(self):
        with write_tree({
            "automover.yaml": METADATA_SAMPLE,
            "post/metadata.json": '[{"作者ID": 123}, {"作者ID": "author-123"}]',
        }) as name:
            code, out, err = run(Path(name), [])
            self.assertEqual(code, 0, err)
            self.assertIn("record 1, field '作者ID': expected a string", err)
            self.assertIn("metadata.json record 2", out)

    def test_unreadable_metadata_warns_and_does_not_abort(self):
        with write_tree({"automover.yaml": METADATA_SAMPLE, "post": None}) as name:
            cwd = Path(name)
            original_open = Path.open
            def open_path(path, *args, **kwargs):
                if path.name == "metadata.json":
                    raise PermissionError(13, "Permission denied")
                return original_open(path, *args, **kwargs)
            with patch.object(Path, "open", open_path):
                code, out, err = run(cwd, [])
            self.assertEqual(code, 0, err)
            self.assertIn("could not read metadata", err)
            self.assertIn("Permission denied", err)

    def test_shared_metadata_is_read_once_and_overlap_choices_work(self):
        config = METADATA_SAMPLE + METADATA_SAMPLE.replace("kelly:", "other:").replace(
            "sorted/Kelly", "sorted/Other"
        )
        with write_tree({
            "automover.yaml": config,
            "post/metadata.json": '{"作者ID": "author-123"}',
        }) as name:
            cwd = Path(name)
            original_open = Path.open
            opened = []
            def open_path(path, *args, **kwargs):
                if path.name == "metadata.json":
                    opened.append(path)
                return original_open(path, *args, **kwargs)
            with patch.object(Path, "open", open_path):
                code, out, err = run(cwd, ["--apply"], stdin_text="2\n", tty=True)
            self.assertEqual(code, 0, err)
            self.assertEqual(len(opened), 1)
            self.assertIn("matches multiple groups", err)
            self.assertIn("metadata.json record 1, 作者ID", err)
            self.assertTrue((cwd / "sorted/Other/post/metadata.json").is_file())

    def test_metadata_folder_conflicts_use_existing_prompt(self):
        with write_tree({
            "automover.yaml": METADATA_SAMPLE,
            "post/metadata.json": '{"作者ID": "author-123"}',
            "sorted/Kelly/post/image.jpeg": "existing",
        }) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"], stdin_text="r\n", tty=True)
            self.assertEqual(code, 0, err)
            self.assertIn("Conflict:", err)
            self.assertTrue((cwd / "sorted/Kelly/post (1)/metadata.json").is_file())
            self.assertEqual((cwd / "sorted/Kelly/post/image.jpeg").read_text(), "existing")

    def test_mixed_group_matches_files_with_type_rules_and_folders_with_metadata(self):
        config = METADATA_SAMPLE.replace("files: false", "files: true\n    types:\n      - image")
        with write_tree({
            "automover.yaml": config,
            "post/metadata.json": '{"作者ID": "author-123"}',
            "image.jpeg": "image",
            "video.webm": "video",
        }) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "sorted/Kelly/post/metadata.json").is_file())
            self.assertTrue((cwd / "sorted/Kelly/image.jpeg").is_file())
            self.assertTrue((cwd / "video.webm").is_file())


class MatchTests(unittest.TestCase):
    def test_canonical_unicode_keyword_and_glob_matching(self):
        group = automover.validate_groups({
            "example": {
                "target_path": "sorted",
                "move_targets": {"files": True, "folders": True},
                "keywords": ["placeholder"],
            },
        }, ROOT)[0]
        for term in ("café", "이주은"):
            for name_form in ("NFC", "NFD"):
                name = unicodedata.normalize(name_form, term + ".txt")
                for rule_form in ("NFC", "NFD"):
                    for matcher in ("keywords", "globs"):
                        rule = unicodedata.normalize(rule_form, term)
                        rules = {"keywords": (), "globs": ()}
                        reason_kind = "keyword"
                        if matcher == "globs":
                            rule += "*.txt"
                            reason_kind = "glob"
                        rules[matcher] = (rule,)
                        configured = replace(group, **rules)
                        with self.subTest(
                            term=term, name_form=name_form,
                            rule_form=rule_form, matcher=matcher,
                        ):
                            self.assertEqual(
                                automover.name_match_reason(name, configured),
                                f"{reason_kind}: {rule}",
                            )
                            for unrelated in (
                                "unrelated.txt", "CAFÉ.txt", "ｃａｆé.txt",
                            ):
                                self.assertIsNone(
                                    automover.name_match_reason(unrelated, configured)
                                )

    def test_keyword_word_boundaries(self):
        cases = {
            "ive": {
                "ive": True,
                "ive.webm": True,
                "#ive-live.webm": True,
                "concert_ive_live.webm": True,
                "live ive.webm": True,
                "live.webm": False,
                "lively.webm": False,
                "ive2.webm": False,
                "2ive.webm": False,
                "IVE.webm": False,
                "éive.webm": False,
                "ive한.webm": False,
                "e\u0301ive.webm": False,
            },
            "李珠珢": {"#李珠珢.webm": True, "李珠珢舞.webm": False},
            "Lee Ju Eun": {
                "[Lee Ju Eun]_dance.webm": True,
                "Lee Ju Eunice.webm": False,
            },
            "A+B": {"[A+B].webm": True, "AAAB.webm": False},
        }
        for keyword, filenames in cases.items():
            config = SAMPLE.replace("    - IMG\n    - photo", f"    - {keyword}")
            with write_tree({"automover.yaml": config}) as directory:
                root = Path(directory)
                groups = automover.load_config(root / "automover.yaml", root)
            for filename, expected in filenames.items():
                with self.subTest(keyword=keyword, filename=filename):
                    hits = automover.matching_groups(filename, "file", groups)
                    self.assertEqual(bool(hits), expected)

    def test_whole_word_case_sensitive(self):
        with write_tree({"automover.yaml": SAMPLE}) as name:
            groups = automover.load_config(Path(name) / "automover.yaml", Path(name))
        hits = automover.matching_groups("IMG_1234.jpg", "file", groups)
        self.assertEqual([h.group.name for h in hits], ["photos"])
        self.assertEqual(hits[0].keyword, "IMG")

        self.assertEqual(automover.matching_groups("img_1234.jpg", "file", groups), [])

    def test_type_filter(self):
        with write_tree({"automover.yaml": SAMPLE}) as name:
            groups = automover.load_config(Path(name) / "automover.yaml", Path(name))
        # photos only moves files
        self.assertEqual(automover.matching_groups("IMG_album", "dir", groups), [])
        self.assertEqual(
            [h.group.name for h in automover.matching_groups("IMG_album", "file", groups)],
            ["photos"],
        )

    def test_overlap(self):
        text = """\
a:
  target_path: a
  move_targets:
    files: true
    folders: true
  keywords:
    - draft
b:
  target_path: b
  move_targets:
    files: true
    folders: true
  keywords:
    - invoice
"""
        with write_tree({"automover.yaml": text}) as name:
            groups = automover.load_config(Path(name) / "automover.yaml", Path(name))
        hits = automover.matching_groups("draft_invoice.pdf", "file", groups)
        self.assertEqual([h.group.name for h in hits], ["a", "b"])


class CliTests(unittest.TestCase):
    def test_scan_path_loads_config_from_current_directory(self):
        with write_tree({"automover.yaml": SAMPLE}) as config_name:
            with write_tree({"IMG_1.jpg": "x"}) as scan_name:
                config_dir = Path(config_name)
                scan_path = Path(scan_name)
                code, out, err = run(
                    scan_path, ["--apply"], config_dir=config_dir
                )
                self.assertEqual(code, 0, err)
                self.assertIn(
                    f"Config: {(config_dir / 'automover.yaml').resolve()}", out
                )
                self.assertIn(f"Scan path: {scan_path.resolve()}", out)
                self.assertTrue((config_dir / "pictures" / "IMG_1.jpg").is_file())
                self.assertFalse((scan_path / "IMG_1.jpg").exists())

    def test_relative_config_is_resolved_from_current_directory(self):
        with write_tree({"configs/custom.yaml": SAMPLE}) as config_name:
            with write_tree({"IMG_1.jpg": "x"}) as scan_name:
                config_dir = Path(config_name)
                scan_path = Path(scan_name)
                code, out, err = run(
                    scan_path,
                    ["--apply", "--config", "configs/custom.yaml"],
                    config_dir=config_dir,
                )
                self.assertEqual(code, 0, err)
                self.assertIn(
                    f"Config: {(config_dir / 'configs/custom.yaml').resolve()}",
                    out,
                )
                self.assertTrue(
                    (config_dir / "configs" / "pictures" / "IMG_1.jpg").is_file()
                )
                self.assertFalse((scan_path / "IMG_1.jpg").exists())

    def test_external_target_warning_can_be_suppressed(self):
        text = SAMPLE.replace("target_path: pictures", "target_path: ../pictures")
        with write_tree({"automover.yaml": text}) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--validate"])
            self.assertEqual(code, 0, err)
            self.assertIn("outside the scan path", err)

            code, out, err = run(cwd, ["--validate", "--no-warn-external-targets"])
            self.assertEqual(code, 0, err)
            self.assertNotIn("outside the scan path", err)

    def test_apply_moves_to_external_target(self):
        text = SAMPLE.replace("target_path: pictures", "target_path: ../pictures")
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            cwd = root / "source"
            cwd.mkdir()
            (cwd / "automover.yaml").write_text(text, encoding="utf-8")
            (cwd / "IMG_1.jpg").write_text("x", encoding="utf-8")
            target = root / "pictures"
            code, out, err = run(
                cwd, ["--apply", "--no-warn-external-targets"]
            )
            self.assertEqual(code, 0, err)
            self.assertTrue((target / "IMG_1.jpg").is_file())
            self.assertFalse((cwd / "IMG_1.jpg").exists())

    def test_validate(self):
        with write_tree({"automover.yaml": SAMPLE}) as name:
            code, out, err = run(Path(name), ["--validate"])
        self.assertEqual(code, 0, err)
        self.assertIn("Config OK", out)

    def test_dry_run_does_not_move(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "x",
                "invoice.pdf": "y",
                "notes.txt": "z",
                "report_folder": None,
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, [])
            self.assertEqual(code, 0, err)
            self.assertIn("Dry-run", out)
            self.assertTrue((cwd / "IMG_1.jpg").is_file())
            self.assertFalse((cwd / "pictures").exists())
            self.assertIn("IMG_1.jpg -> pictures/IMG_1.jpg", out)
            self.assertIn("invoice.pdf -> documents/invoice.pdf", out)
            self.assertIn("report_folder -> documents/report_folder", out)
            self.assertNotIn("notes.txt", out)

    def test_apply_moves_files_and_folders(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "x",
                "invoice.pdf": "y",
                "report_folder/inside.txt": "z",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertFalse((cwd / "IMG_1.jpg").exists())
            self.assertTrue((cwd / "pictures" / "IMG_1.jpg").is_file())
            self.assertTrue((cwd / "documents" / "invoice.pdf").is_file())
            self.assertTrue((cwd / "documents" / "report_folder" / "inside.txt").is_file())
            self.assertIn("Moved:", out)

    def test_idempotent_second_run(self):
        with write_tree(
            {"automover.yaml": SAMPLE, "IMG_1.jpg": "x"}
        ) as name:
            cwd = Path(name)
            self.assertEqual(run(cwd, ["--apply"])[0], 0)
            code, out, err = run(cwd, ["--apply", "--verbose"])
            self.assertEqual(code, 0, err)
            self.assertIn("0 moved", out)
            self.assertTrue((cwd / "pictures" / "IMG_1.jpg").is_file())

    def test_does_not_move_config_even_if_keyword_matches(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: true
  keywords:
    - automover
"""
        with write_tree({"automover.yaml": text}) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply", "--verbose"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "automover.yaml").is_file())
            self.assertFalse((cwd / "out" / "automover.yaml").exists())

    def test_skips_hidden(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: true
  keywords:
    - secret
"""
        with write_tree({"automover.yaml": text, ".secret.txt": "x"}) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply", "--verbose"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / ".secret.txt").is_file())
            self.assertIn("hidden", out)

    def test_skips_target_directory(self):
        with write_tree(
            {"automover.yaml": SAMPLE, "pictures/keep.txt": "x"}
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply", "--verbose"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "pictures" / "keep.txt").is_file())

    def test_files_only_leaves_folders(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
  keywords:
    - foo
"""
        with write_tree(
            {"automover.yaml": text, "foo.txt": "a", "foo_dir": None}
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "out" / "foo.txt").is_file())
            self.assertTrue((cwd / "foo_dir").is_dir())

    def test_overlap_dry_run_reports_prompt(self):
        text = """\
a:
  target_path: a
  move_targets:
    files: true
    folders: true
  keywords:
    - draft
b:
  target_path: b
  move_targets:
    files: true
    folders: true
  keywords:
    - invoice
"""
        with write_tree(
            {"automover.yaml": text, "draft_invoice.pdf": "x"}
        ) as name:
            code, out, err = run(Path(name), [])
            self.assertEqual(code, 0, err)
            self.assertIn("Would prompt (multi-group overlap)", out)
            self.assertTrue((Path(name) / "draft_invoice.pdf").is_file())

    def test_overlap_first_group_wins(self):
        text = """\
a:
  target_path: a
  move_targets:
    files: true
    folders: true
  keywords:
    - draft
b:
  target_path: b
  move_targets:
    files: true
    folders: true
  keywords:
    - invoice
"""
        with write_tree(
            {"automover.yaml": text, "draft_invoice.pdf": "x"}
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply", "--first-group-wins"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "a" / "draft_invoice.pdf").is_file())
            self.assertFalse((cwd / "b").exists() and any((cwd / "b").iterdir()))

    def test_overlap_apply_without_tty_errors(self):
        text = """\
a:
  target_path: a
  move_targets:
    files: true
    folders: true
  keywords:
    - draft
b:
  target_path: b
  move_targets:
    files: true
    folders: true
  keywords:
    - invoice
"""
        with write_tree(
            {"automover.yaml": text, "draft_invoice.pdf": "x"}
        ) as name:
            code, out, err = run(Path(name), ["--apply"])
            self.assertEqual(code, 1)
            self.assertIn("--first-group-wins", err)
            self.assertTrue((Path(name) / "draft_invoice.pdf").is_file())

    def test_overlap_prompt_choose_second_group(self):
        text = """\
a:
  target_path: a
  move_targets:
    files: true
    folders: true
  keywords:
    - draft
b:
  target_path: b
  move_targets:
    files: true
    folders: true
  keywords:
    - invoice
"""
        with write_tree(
            {"automover.yaml": text, "draft_invoice.pdf": "x"}
        ) as name:
            cwd = Path(name)
            code, out, err = run(
                cwd, ["--apply"], stdin_text="2\n", tty=True
            )
            self.assertEqual(code, 0, err + out)
            self.assertTrue((cwd / "b" / "draft_invoice.pdf").is_file())
            self.assertFalse((cwd / "a" / "draft_invoice.pdf").exists())

    def test_conflict_dry_run(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, [])
            self.assertEqual(code, 0, err)
            self.assertIn("Would prompt (destination exists", out)
            self.assertEqual((cwd / "IMG_1.jpg").read_text(), "new")
            self.assertEqual((cwd / "pictures" / "IMG_1.jpg").read_text(), "old")

    def test_conflict_skip_flag(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply", "--skip-conflicts"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "IMG_1.jpg").is_file())
            self.assertEqual((cwd / "pictures" / "IMG_1.jpg").read_text(), "old")
            self.assertIn("destination already exists", out)

    def test_conflict_overwrite_flag(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply", "--overwrite"])
            self.assertEqual(code, 0, err + out)
            self.assertFalse((cwd / "IMG_1.jpg").exists())
            self.assertEqual((cwd / "pictures" / "IMG_1.jpg").read_text(), "new")
            self.assertIn("overwrites existing destination", out)

    def test_conflict_overwrite_folder_replaces_contents(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "report_folder/new.txt": "new",
                "documents/report_folder/old.txt": "old",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply", "--overwrite"])
            self.assertEqual(code, 0, err + out)
            self.assertFalse((cwd / "report_folder").exists())
            self.assertEqual((cwd / "documents/report_folder/new.txt").read_text(), "new")
            self.assertFalse((cwd / "documents/report_folder/old.txt").exists())

    def test_conflict_overwrite_dry_run(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--overwrite"])
            self.assertEqual(code, 0, err)
            self.assertIn("Would move:", out)
            self.assertIn("overwrites existing destination", out)
            self.assertEqual((cwd / "pictures/IMG_1.jpg").read_text(), "old")

    def test_conflict_overwrite_restores_destination_on_move_failure(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            cwd = Path(name)
            with patch.object(automover.shutil, "move", side_effect=OSError("move failed")):
                code, out, err = run(cwd, ["--apply", "--overwrite"])
            self.assertEqual(code, automover.EXIT_PARTIAL)
            self.assertEqual((cwd / "IMG_1.jpg").read_text(), "new")
            self.assertEqual((cwd / "pictures/IMG_1.jpg").read_text(), "old")
            self.assertFalse(any((cwd / "pictures").glob(".automover-backup-*")))

    def test_conflict_flags_are_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                automover.build_parser().parse_args(["--overwrite", "--skip-conflicts"])
        self.assertEqual(ctx.exception.code, 2)

    def test_conflict_apply_without_tty_errors(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            code, out, err = run(Path(name), ["--apply"])
            self.assertEqual(code, 1)
            self.assertIn("--skip-conflicts", err)

    def test_conflict_prompt_rename(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(
                cwd, ["--apply"], stdin_text="r\n", tty=True
            )
            self.assertEqual(code, 0, err + out)
            self.assertFalse((cwd / "IMG_1.jpg").exists())
            self.assertEqual((cwd / "pictures" / "IMG_1.jpg").read_text(), "old")
            self.assertEqual((cwd / "pictures" / "IMG_1 (1).jpg").read_text(), "new")
            self.assertIn("renamed", out)

    def test_conflict_prompt_compares_metadata_before_asking(self):
        with write_tree({
            "automover.yaml": SAMPLE,
            "IMG_1.jpg": "new image",
            "pictures/IMG_1.jpg": "old",
        }) as name:
            cwd = Path(name).resolve()
            os.utime(cwd / "IMG_1.jpg", (1609459200, 1609459200))
            os.utime(cwd / "pictures/IMG_1.jpg", (1577836800, 1577836800))
            code, out, err = run(cwd, ["--apply"], stdin_text="s\n", tty=True)
            self.assertEqual(code, 0, err + out)
            self.assertIn(f"Source path: {cwd / 'IMG_1.jpg'}", err)
            self.assertIn(f"Destination path: {cwd / 'pictures/IMG_1.jpg'}", err)
            self.assertRegex(err, r"Type\s+file\s+file")
            self.assertRegex(err, r"Size\s+9 bytes\s+3 bytes")
            self.assertRegex(
                err,
                r"Modified\s+2021-01-01 00:00:00 UTC\s+2020-01-01 00:00:00 UTC",
            )
            self.assertLess(err.index("Modified"), err.index("[s] skip"))
            self.assertEqual((cwd / "IMG_1.jpg").read_text(), "new image")
            self.assertEqual((cwd / "pictures/IMG_1.jpg").read_text(), "old")

    def test_conflict_prompt_compares_folder_and_file(self):
        with write_tree({
            "automover.yaml": SAMPLE,
            "report_folder/inside.txt": "source",
            "documents/report_folder": "old",
        }) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"], stdin_text="s\n", tty=True)
            self.assertEqual(code, 0, err + out)
            self.assertRegex(err, r"Type\s+folder\s+file")
            self.assertRegex(err, r"Size\s+—\s+3 bytes")
            self.assertTrue((cwd / "report_folder/inside.txt").is_file())
            self.assertEqual((cwd / "documents/report_folder").read_text(), "old")

    def test_conflict_prompt_describes_dangling_symlink(self):
        with write_tree({
            "automover.yaml": SAMPLE,
            "IMG_1.jpg": "new",
            "pictures": None,
        }) as name:
            cwd = Path(name)
            destination = cwd / "pictures/IMG_1.jpg"
            destination.symlink_to("missing.jpg")
            code, out, err = run(cwd, ["--apply"], stdin_text="s\n", tty=True)
            self.assertEqual(code, 0, err + out)
            self.assertRegex(err, r"Type\s+file\s+symlink")
            self.assertRegex(err, r"Size\s+3 bytes\s+—")
            self.assertNotIn("unavailable", err)
            self.assertTrue(destination.is_symlink())

    def test_conflict_prompt_allows_decision_when_metadata_is_unreadable(self):
        with write_tree({"IMG_1.jpg": "new"}) as name:
            cwd = Path(name)
            source_metadata = (cwd / "IMG_1.jpg").lstat()
            prompt_out = io.StringIO()
            with patch.object(
                Path, "lstat",
                side_effect=[source_metadata, PermissionError(13, "Permission denied")],
            ):
                result = automover.prompt_conflict(
                    "IMG_1.jpg", cwd / "pictures/IMG_1.jpg", cwd,
                    io.StringIO("s\n"), prompt_out,
                )
            self.assertIsNone(result)
            self.assertIn("unavailable (Permission denied)", prompt_out.getvalue())
            self.assertIn("Choose resolution:", prompt_out.getvalue())

    def test_conflict_prompt_skip(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(
                cwd, ["--apply"], stdin_text="s\n", tty=True
            )
            self.assertEqual(code, 0, err + out)
            self.assertTrue((cwd / "IMG_1.jpg").is_file())
            self.assertEqual((cwd / "pictures" / "IMG_1.jpg").read_text(), "old")

    def test_conflict_prompt_overwrite(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"], stdin_text="o\n", tty=True)
            self.assertEqual(code, 0, err + out)
            self.assertIn("[o] overwrite", err)
            self.assertFalse((cwd / "IMG_1.jpg").exists())
            self.assertEqual((cwd / "pictures/IMG_1.jpg").read_text(), "new")

    def test_missing_config(self):
        with write_tree({"file.txt": "x"}) as name:
            code, out, err = run(Path(name), [])
            self.assertEqual(code, 1)
            self.assertIn("no automover.yaml", err)

    def test_yml_extension(self):
        with write_tree({"automover.yml": SAMPLE, "IMG_1.jpg": "x"}) as name:
            code, out, err = run(Path(name), ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((Path(name) / "pictures" / "IMG_1.jpg").is_file())

    def test_explicit_config(self):
        with write_tree(
            {"custom.yaml": SAMPLE, "IMG_1.jpg": "x"}
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply", "--config", str(cwd / "custom.yaml")])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "pictures" / "IMG_1.jpg").is_file())

    def test_user_abort_on_prompt(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            code, out, err = run(
                Path(name), ["--apply"], stdin_text="q\n", tty=True
            )
            self.assertEqual(code, 1)
            self.assertIn("aborted", err)
            self.assertTrue((Path(name) / "IMG_1.jpg").is_file())

    def test_never_overwrites(self):
        with write_tree(
            {
                "automover.yaml": SAMPLE,
                "IMG_1.jpg": "new",
                "pictures/IMG_1.jpg": "old",
            }
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply", "--skip-conflicts"])
            self.assertEqual((cwd / "pictures" / "IMG_1.jpg").read_text(), "old")

    def test_skips_symlink(self):
        with write_tree({"automover.yaml": SAMPLE, "real_IMG.jpg": "x"}) as name:
            cwd = Path(name)
            link = cwd / "IMG_link.jpg"
            os.symlink(cwd / "real_IMG.jpg", link)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue(link.is_symlink())
            self.assertFalse((cwd / "pictures" / "IMG_link.jpg").exists())
            self.assertIn("symlinks are not moved", out)

    def test_word_between_underscores(self):
        with write_tree(
            {"automover.yaml": SAMPLE, "vacation_photo_1.png": "x"}
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "pictures" / "vacation_photo_1.png").is_file())

    def test_apply_moves_only_whole_keyword_files_and_folders(self):
        config = SAMPLE.replace("    - invoice\n    - report", "    - ive")
        with write_tree({
            "automover.yaml": config,
            "ive_live.webm": "video",
            "live.webm": "other video",
            "#ive/clip.webm": "clip",
            "live/clip.webm": "other clip",
        }) as directory:
            cwd = Path(directory)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "documents/ive_live.webm").is_file())
            self.assertTrue((cwd / "documents/#ive/clip.webm").is_file())
            self.assertTrue((cwd / "live.webm").is_file())
            self.assertTrue((cwd / "live/clip.webm").is_file())

    def test_unicode_matching_preserves_original_filename_and_rule_in_report(self):
        for matcher, rule in (("keywords", "café"), ("globs", "café*.txt")):
            config = f"""\
example:
  target_path: sorted
  move_targets:
    files: true
    folders: false
  {matcher}:
    - {rule}
"""
            filename = "cafe\u0301.txt"
            with self.subTest(matcher=matcher):
                with write_tree({"automover.yaml": config, filename: "contents"}) as directory:
                    cwd = Path(directory)
                    original_name = next(p.name for p in cwd.iterdir() if p.suffix == ".txt")
                    code, out, err = run(cwd, ["--apply", "--verbose"])
                    self.assertEqual(code, 0, err)
                    moved = list((cwd / "sorted").iterdir())
                    self.assertEqual([p.name for p in moved], [original_name])
                    self.assertEqual(moved[0].read_text(encoding="utf-8"), "contents")
                    self.assertFalse((cwd / original_name).exists())
                    self.assertIn(original_name, out)
                    self.assertIn(rule, out)

    def test_nested_target_path_created(self):
        text = """\
g:
  target_path: sorted/images
  move_targets:
    files: true
    folders: false
  keywords:
    - IMG
"""
        with write_tree({"automover.yaml": text, "IMG_2.jpg": "x"}) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "sorted" / "images" / "IMG_2.jpg").is_file())


class TypeFilterTests(unittest.TestCase):
    def test_supported_type_names(self):
        self.assertEqual(
            set(automover.FILE_TYPES),
            {"image", "audio", "video", "documents"},
        )
        self.assertIn(".pdf", automover.FILE_TYPES["documents"])
        self.assertIn(".jpg", automover.FILE_TYPES["image"])
        self.assertIn(".mp3", automover.FILE_TYPES["audio"])
        self.assertIn(".mp4", automover.FILE_TYPES["video"])
        self.assertNotIn(".ts", automover.FILE_TYPES["video"])

    def test_type_only_moves_images(self):
        text = """\
g:
  target_path: pictures
  move_targets:
    files: true
    folders: false
    types:
      - image
"""
        with write_tree(
            {
                "automover.yaml": text,
                "vacation.jpg": "x",
                "clip.mp4": "y",
                "notes.txt": "z",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "pictures" / "vacation.jpg").is_file())
            self.assertTrue((cwd / "clip.mp4").is_file())
            self.assertTrue((cwd / "notes.txt").is_file())
            self.assertIn("type: image", out)

    def test_keyword_and_type_are_and(self):
        text = """\
g:
  target_path: pictures
  move_targets:
    files: true
    folders: false
    types:
      - image
  keywords:
    - trip
"""
        with write_tree(
            {
                "automover.yaml": text,
                "trip.jpg": "x",
                "trip.mp4": "y",
                "other.png": "z",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "pictures" / "trip.jpg").is_file())
            self.assertTrue((cwd / "trip.mp4").is_file())
            self.assertTrue((cwd / "other.png").is_file())

    def test_types_and_extensions_union(self):
        text = """\
g:
  target_path: pictures
  move_targets:
    files: true
    folders: false
    types:
      - image
    extensions:
      - heic
      - .foo
"""
        with write_tree(
            {
                "automover.yaml": text,
                "a.png": "x",
                "b.heic": "y",
                "c.foo": "z",
                "d.txt": "no",
            }
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "pictures" / "a.png").is_file())
            self.assertTrue((cwd / "pictures" / "b.heic").is_file())
            self.assertTrue((cwd / "pictures" / "c.foo").is_file())
            self.assertTrue((cwd / "d.txt").is_file())

    def test_extension_case_insensitive(self):
        text = """\
g:
  target_path: pictures
  move_targets:
    files: true
    folders: false
    types:
      - image
"""
        with write_tree({"automover.yaml": text, "Photo.JPG": "x"}) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "pictures" / "Photo.JPG").is_file())

    def test_compound_extension(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
    extensions:
      - tar.gz
"""
        with write_tree(
            {"automover.yaml": text, "backup.tar.gz": "x", "backup.gz": "y"}
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "out" / "backup.tar.gz").is_file())
            self.assertTrue((cwd / "backup.gz").is_file())

    def test_documents_type(self):
        text = """\
g:
  target_path: docs
  move_targets:
    files: true
    folders: false
    types:
      - documents
"""
        with write_tree(
            {
                "automover.yaml": text,
                "report.pdf": "x",
                "sheet.xlsx": "y",
                "readme.md": "z",
                "song.mp3": "no",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "docs" / "report.pdf").is_file())
            self.assertTrue((cwd / "docs" / "sheet.xlsx").is_file())
            self.assertTrue((cwd / "docs" / "readme.md").is_file())
            self.assertTrue((cwd / "song.mp3").is_file())
            self.assertIn("type: documents", out)

    def test_audio_and_video_types(self):
        text = """\
g:
  target_path: media
  move_targets:
    files: true
    folders: false
    types:
      - audio
      - video
"""
        with write_tree(
            {
                "automover.yaml": text,
                "song.mp3": "x",
                "clip.mkv": "y",
                "pic.png": "z",
            }
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "media" / "song.mp3").is_file())
            self.assertTrue((cwd / "media" / "clip.mkv").is_file())
            self.assertTrue((cwd / "pic.png").is_file())

    def test_folders_ignore_type_filter(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: true
    types:
      - image
  keywords:
    - album
"""
        with write_tree(
            {
                "automover.yaml": text,
                "album.jpg": "x",
                "album.txt": "y",
                "album_dir": None,
            }
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "out" / "album.jpg").is_file())
            self.assertTrue((cwd / "album.txt").is_file())
            self.assertTrue((cwd / "out" / "album_dir").is_dir())


class GlobAndExtensionTests(unittest.TestCase):
    def test_glob_basename_not_stem(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
  globs:
    - "IMG_*"
    - "*.PDF"
"""
        with write_tree(
            {
                "automover.yaml": text,
                "IMG_1.jpg": "x",
                "photo.jpg": "y",
                "notes.PDF": "z",
            }
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "out" / "IMG_1.jpg").is_file())
            self.assertTrue((cwd / "photo.jpg").is_file())
            self.assertTrue((cwd / "out" / "notes.PDF").is_file())
            self.assertIn("glob: IMG_*", out)

    def test_glob_case_sensitive_pattern(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
  globs:
    - "*.jpg"
"""
        with write_tree(
            {"automover.yaml": text, "a.jpg": "x", "b.JPG": "y"}
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "out" / "a.jpg").is_file())
            self.assertTrue((cwd / "b.JPG").is_file())

    def test_folders_may_use_globs_without_keywords(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: false
    folders: true
  globs:
    - "album_*"
"""
        with write_tree(
            {"automover.yaml": text, "album_one": None, "other": None}
        ) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--apply"])
            self.assertEqual(code, 0, err)
            self.assertTrue((cwd / "out" / "album_one").is_dir())
            self.assertTrue((cwd / "other").is_dir())

    def test_keyword_or_glob(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
  keywords:
    - invoice
  globs:
    - "scan-????.pdf"
"""
        with write_tree(
            {
                "automover.yaml": text,
                "invoice.pdf": "x",
                "scan-2024.pdf": "y",
                "other.pdf": "z",
            }
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "out" / "invoice.pdf").is_file())
            self.assertTrue((cwd / "out" / "scan-2024.pdf").is_file())
            self.assertTrue((cwd / "other.pdf").is_file())

    def test_extension_uses_last_suffix_not_stem(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
    extensions:
      - jpg
"""
        with write_tree(
            {
                "automover.yaml": text,
                "photo.jpg": "x",
                "photo.jpg.exe": "y",
                "jpg": "z",
            }
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "out" / "photo.jpg").is_file())
            self.assertTrue((cwd / "photo.jpg.exe").is_file())
            self.assertTrue((cwd / "jpg").is_file())

    def test_ts_is_not_video(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: false
    types:
      - video
"""
        with write_tree(
            {"automover.yaml": text, "app.ts": "x", "clip.mp4": "y"}
        ) as name:
            cwd = Path(name)
            run(cwd, ["--apply"])
            self.assertTrue((cwd / "app.ts").is_file())
            self.assertTrue((cwd / "out" / "clip.mp4").is_file())

    def test_catchall_glob_warns(self):
        text = """\
g:
  target_path: out
  move_targets:
    files: true
    folders: true
  globs:
    - "*"
"""
        with write_tree(
            {"automover.yaml": text, "a.txt": "x", "b.txt": "y"}
        ) as name:
            code, out, err = run(Path(name), [])
            self.assertEqual(code, 0, err)
            self.assertIn("matches every listed name", err)


class PromptTests(unittest.TestCase):
    def test_prompt_does_not_require_config(self):
        with write_tree({"vacation.jpg": "x", "clip.mp4": "y", "ProjectX": None}) as name:
            cwd = Path(name)
            code, out, err = run(cwd, ["--prompt"])
            self.assertEqual(code, 0, err)
            self.assertIn("vacation.jpg", out)
            self.assertIn("[image]", out)
            self.assertIn("clip.mp4", out)
            self.assertIn("[video]", out)
            self.assertIn("ProjectX/", out)
            self.assertIn("Output only the YAML", out)
            self.assertIn("types is optional", out)
            self.assertIn("documents:", out)
            self.assertNotIn("Existing config", out)
            self.assertFalse((cwd / "automover.yaml").exists())

    def test_prompt_subcommand_alias(self):
        with write_tree({"notes.pdf": "x"}) as name:
            code, out, err = run(Path(name), ["prompt"])
            self.assertEqual(code, 0, err)
            self.assertIn("notes.pdf", out)
            self.assertIn("[documents]", out)

    def test_prompt_includes_existing_config(self):
        with write_tree({"automover.yaml": SAMPLE, "IMG_1.jpg": "x"}) as name:
            code, out, err = run(Path(name), ["--prompt"])
            self.assertEqual(code, 0, err)
            self.assertIn("Existing config", out)
            self.assertIn("photos:", out)
            self.assertIn("IMG_1.jpg", out)
            self.assertIn("automover.yaml  (config file)", out)

    def test_prompt_skips_hidden_and_symlinks(self):
        with write_tree({"visible.txt": "x", ".secret": "y"}) as name:
            cwd = Path(name)
            os.symlink(cwd / "visible.txt", cwd / "link.txt")
            code, out, err = run(cwd, ["--prompt"])
            self.assertEqual(code, 0, err)
            self.assertIn("visible.txt", out)
            self.assertIn(".secret  (hidden)", out)
            self.assertIn("link.txt  (symlink)", out)

    def test_prompt_rejects_apply(self):
        with write_tree({"a.txt": "x"}) as name:
            code, out, err = run(Path(name), ["--prompt", "--apply"])
            self.assertEqual(code, 1)
            self.assertIn("cannot be combined", err)

    def test_prompt_explicit_missing_config_errors(self):
        with write_tree({"a.txt": "x"}) as name:
            code, out, err = run(
                Path(name), ["--prompt", "--config", "missing.yaml"]
            )
            self.assertEqual(code, 1)
            self.assertIn("config not found", err)

    def test_guess_types(self):
        self.assertEqual(automover.guess_types("a.JPG"), ("image",))
        self.assertEqual(automover.guess_types("a.mp3"), ("audio",))
        self.assertEqual(automover.guess_types("a.bin"), ())

    def test_expand_prompt_command(self):
        self.assertEqual(
            automover.expand_prompt_command(["prompt", "--scan-path", "/tmp"]),
            ["--prompt", "--scan-path", "/tmp"],
        )


class VersionTests(unittest.TestCase):
    def test_version_file_matches_module(self):
        text = (ROOT / "VERSION").read_text(encoding="utf-8").splitlines()[0].strip()
        self.assertEqual(automover.VERSION, text)
        self.assertRegex(text, r"^\d+\.\d+\.\d+$")

    def test_changelog_documents_current_version(self):
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"## [{automover.VERSION}]", changelog)

    def test_cli_version(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                automover.main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(automover.VERSION, buf.getvalue())


class UniqueNameTests(unittest.TestCase):
    def test_increments(self):
        with tempfile.TemporaryDirectory() as name:
            parent = Path(name)
            (parent / "file.txt").write_text("a")
            (parent / "file (1).txt").write_text("b")
            dest = automover.unique_destination(parent, "file.txt")
            self.assertEqual(dest.name, "file (2).txt")

    def test_broken_symlink_is_not_available(self):
        with tempfile.TemporaryDirectory() as name:
            parent = Path(name)
            (parent / "file.txt").symlink_to(parent / "missing.txt")
            dest = automover.unique_destination(parent, "file.txt")
            self.assertEqual(dest.name, "file (1).txt")


if __name__ == "__main__":
    unittest.main()
