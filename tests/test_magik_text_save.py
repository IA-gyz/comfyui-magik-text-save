"""Tests for comfyui-magik-text-save (Magik.TextSave).

Run from the workspace root, inside an isolated dev environment (never against
production ComfyUI — see DEV_ENVIRONMENT.md):

    .dev-comfyui/dev-venv/bin/python -m unittest discover -s comfyui-magik-text-save/tests -v

The suite uses the real comfy_api from the workspace dev ComfyUI checkout
(.dev-comfyui/ComfyUI, overridable via COMFYUI_ROOT). The pack is loaded as a
package through spec_from_file_location with submodule_search_locations,
mirroring ComfyUI's custom-node loader.

Coverage:
- Registration (comfy_entrypoint / ComfyExtension node list).
- Schema: node id, display name, category, output-node flag, input
  order/defaults/multiline/combo options, output sockets (text, file).
- FastTokens: [time], [time(STRFTIME)], [hostname], [user], pass-through.
- execute(): txt/json/none extensions, unknown-extension fallback,
  default/'none'/'.'/empty and relative/absolute output_path resolution,
  token-parsed paths and filenames, auto-numbering on collision,
  overwrite behavior, unicode content, and graceful failure when the
  directory cannot be created or the file cannot be written (empty path
  output, text preserved, PreviewText UI attached, no exception).
- Output-directory resolution via folder_paths: the default resolves through
  folder_paths.get_output_directory() at execute time (honors
  --output-directory redirection through set_output_directory).
"""

import importlib
import importlib.util
import os
import re
import socket
import sys
import tempfile
import time
import unittest

PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE_DIR = os.path.dirname(PKG_DIR)


def _find_comfyui_root():
    candidates = [
        os.environ.get("COMFYUI_ROOT", ""),
        os.path.join(WORKSPACE_DIR, ".dev-comfyui", "ComfyUI"),
    ]
    for cand in candidates:
        if cand and os.path.exists(os.path.join(cand, "folder_paths.py")):
            return os.path.abspath(cand)
    raise RuntimeError("No ComfyUI checkout found for the test suite; set COMFYUI_ROOT.")


COMFYUI_ROOT = _find_comfyui_root()
if COMFYUI_ROOT not in sys.path:
    sys.path.insert(0, COMFYUI_ROOT)

# Path set up above, before this import.
import folder_paths

# CPU-only hosts: comfy.model_management resolves its device at import time
# from cli_args; make it take the --cpu path before anything imports it.
try:
    import comfy.cli_args as _cli_args
    if getattr(_cli_args, "args", None) is None:
        _cli_args.args = _cli_args.parser.parse_args(["--cpu"])
except Exception:
    pass

_spec = importlib.util.spec_from_file_location(
    "comfyui_magik_text_save",
    os.path.join(PKG_DIR, "__init__.py"),
    submodule_search_locations=[PKG_DIR],
)
pkg = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = pkg
_spec.loader.exec_module(pkg)

Magik_Text_Save = pkg.Magik_Text_Save
mts = importlib.import_module("comfyui_magik_text_save.magik_text_save")

from comfy_api.latest import ui as comfy_ui


class EntrypointTests(unittest.IsolatedAsyncioTestCase):
    async def test_comfy_entrypoint_returns_extension_with_text_save(self):
        from comfy_api.latest import ComfyExtension
        ext = await pkg.comfy_entrypoint()
        self.assertIsInstance(ext, ComfyExtension)
        nodes = await ext.get_node_list()
        self.assertEqual(nodes, [Magik_Text_Save])


class SchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = Magik_Text_Save.GET_SCHEMA()

    def _input(self, name):
        for inp in self.schema.inputs:
            if inp.id == name:
                return inp
        self.fail(f"input {name!r} not found in {self.schema.node_id}")

    def test_node_identity(self):
        self.assertEqual(self.schema.node_id, "Magik.TextSave")
        self.assertEqual(self.schema.display_name, "Magik Text Save \U0001F4DD")
        self.assertEqual(self.schema.category, "Magik/IO")

    def test_is_output_node(self):
        self.assertTrue(self.schema.is_output_node)

    def test_input_order(self):
        self.assertEqual(
            [i.id for i in self.schema.inputs],
            ["text", "output_path", "filename", "extension", "overwrite"],
        )

    def test_text_input(self):
        inp = self._input("text")
        self.assertEqual(inp.default, "")
        self.assertTrue(inp.multiline)

    def test_output_path_input(self):
        self.assertEqual(self._input("output_path").default, "[time(%Y-%m-%d)]")

    def test_filename_input(self):
        self.assertEqual(self._input("filename").default, "ComfyUI")

    def test_extension_input(self):
        inp = self._input("extension")
        self.assertEqual(inp.options, ["txt", "json", "none"])
        self.assertEqual(inp.default, "txt")

    def test_overwrite_input(self):
        self.assertFalse(self._input("overwrite").default)

    def test_output_sockets(self):
        self.assertEqual(
            [(o.id, o.display_name) for o in self.schema.outputs],
            [("text", "text"), ("file", "file")],
        )


class FastTokensTests(unittest.TestCase):
    def setUp(self):
        self.tokens = mts.FastTokens()

    def test_epoch_token(self):
        result = self.tokens.parse("[time]")
        self.assertEqual(result, self.tokens.tokens["[time]"])
        self.assertTrue(result.isdigit())

    def test_strftime_token(self):
        result = self.tokens.parse("[time(%Y-%m-%d)]")
        self.assertRegex(result, r"^\d{4}-\d{2}-\d{2}$")

    def test_hostname_token(self):
        self.assertEqual(self.tokens.parse("[hostname]"), socket.gethostname())

    def test_user_token(self):
        result = self.tokens.parse("[user]")
        self.assertNotIn("[user]", result)
        self.assertTrue(len(result) > 0)

    def test_plain_text_passes_through(self):
        self.assertEqual(self.tokens.parse("plain text"), "plain text")

    def test_mixed_tokens(self):
        result = self.tokens.parse("by [user] on [hostname]")
        self.assertEqual(result, f"by {self.tokens.parse('[user]')} on {socket.gethostname()}")


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        # The default output dir resolves through folder_paths at execute
        # time; redirect it into the temp dir so writes stay inside it.
        self._saved_output_dir = folder_paths.get_output_directory()
        self.addCleanup(folder_paths.set_output_directory, self._saved_output_dir)
        folder_paths.set_output_directory(self.root)

    def run_node(self, **kwargs):
        params = dict(
            text="hello",
            output_path="",
            filename="ComfyUI",
            extension="txt",
            overwrite=False,
        )
        params.update(kwargs)
        return Magik_Text_Save.execute(**params)

    # --- successful saves -------------------------------------------------

    def test_default_saves_txt_under_default_dir(self):
        out = self.run_node()
        expected = os.path.join(self.root, "ComfyUI.txt")
        self.assertEqual(out.args, ("hello", expected))
        with open(expected, encoding="utf-8") as f:
            self.assertEqual(f.read(), "hello")

    def test_preview_text_ui_attached(self):
        out = self.run_node()
        self.assertIsInstance(out.ui, comfy_ui.PreviewText)

    def test_json_extension(self):
        out = self.run_node(extension="json")
        expected = os.path.join(self.root, "ComfyUI.json")
        self.assertEqual(out.args, ("hello", expected))
        self.assertTrue(os.path.exists(expected))

    def test_none_extension_writes_without_extension(self):
        out = self.run_node(extension="none")
        expected = os.path.join(self.root, "ComfyUI")
        self.assertEqual(out.args, ("hello", expected))
        self.assertTrue(os.path.exists(expected))

    def test_unknown_extension_falls_back_to_txt(self):
        out = self.run_node(extension="xml")
        expected = os.path.join(self.root, "ComfyUI.txt")
        self.assertEqual(out.args, ("hello", expected))
        self.assertTrue(os.path.exists(expected))

    def test_unicode_content_preserved(self):
        text = "héllo 🌍\nline two\ttab"
        out = self.run_node(text=text)
        with open(out.args[1], encoding="utf-8") as f:
            self.assertEqual(f.read(), text)

    # --- output_path resolution -------------------------------------------

    def test_default_path_tokens_use_default_dir(self):
        for value in ("none", ".", ""):
            with self.subTest(output_path=value):
                out = self.run_node(output_path=value, filename=f"case_{value or 'empty'}")
                self.assertEqual(out.args[1], os.path.join(self.root, f"case_{value or 'empty'}.txt"))
                self.assertTrue(os.path.exists(out.args[1]))

    def test_relative_path_resolves_under_default_dir(self):
        out = self.run_node(output_path="sub/dir")
        expected = os.path.join(self.root, "sub", "dir", "ComfyUI.txt")
        self.assertEqual(out.args[1], expected)
        self.assertTrue(os.path.isfile(expected))

    def test_absolute_path_used_as_is(self):
        target = os.path.join(self.root, "abs_target")
        out = self.run_node(output_path=target)
        self.assertEqual(out.args[1], os.path.join(target, "ComfyUI.txt"))
        self.assertTrue(os.path.isfile(out.args[1]))

    def test_tokens_parsed_in_output_path(self):
        out = self.run_node(output_path="day_[time(%Y)]")
        dirs = [d for d in os.listdir(self.root) if re.fullmatch(r"day_\d{4}", d)]
        self.assertEqual(len(dirs), 1)
        self.assertTrue(os.path.isfile(out.args[1]))
        self.assertEqual(os.path.dirname(out.args[1]), os.path.join(self.root, dirs[0]))

    def test_tokens_parsed_in_filename(self):
        out = self.run_node(filename="f_[time(%Y)]")
        self.assertRegex(os.path.basename(out.args[1]), r"^f_\d{4}\.txt$")

    # --- collision handling -------------------------------------------------

    def test_auto_numbering_on_collision(self):
        paths = [self.run_node().args[1] for _ in range(3)]
        self.assertEqual(
            paths,
            [
                os.path.join(self.root, "ComfyUI.txt"),
                os.path.join(self.root, "ComfyUI_1.txt"),
                os.path.join(self.root, "ComfyUI_2.txt"),
            ],
        )
        for p in paths:
            self.assertTrue(os.path.isfile(p))

    def test_auto_numbering_keeps_extension(self):
        self.run_node(extension="json")
        out = self.run_node(extension="json")
        self.assertEqual(out.args[1], os.path.join(self.root, "ComfyUI_1.json"))

    def test_overwrite_replaces_same_file(self):
        first = self.run_node(text="one").args[1]
        second = self.run_node(text="two", overwrite=True).args[1]
        self.assertEqual(first, second)
        with open(first, encoding="utf-8") as f:
            self.assertEqual(f.read(), "two")
        self.assertEqual(os.listdir(self.root), ["ComfyUI.txt"])

    # --- failure handling ----------------------------------------------------

    def test_makedirs_failure_returns_empty_path_without_raising(self):
        blocker = os.path.join(self.root, "blocker")
        with open(blocker, "w", encoding="utf-8") as f:
            f.write("not a directory")
        out = self.run_node(output_path="blocker/sub")
        self.assertEqual(out.args, ("hello", ""))
        self.assertIsInstance(out.ui, comfy_ui.PreviewText)

    def test_write_failure_returns_empty_path_without_raising(self):
        os.makedirs(os.path.join(self.root, "ComfyUI.txt"))  # directory blocks the write
        out = self.run_node(overwrite=True)
        self.assertEqual(out.args, ("hello", ""))
        self.assertIsInstance(out.ui, comfy_ui.PreviewText)


class OutputDirResolutionTests(unittest.TestCase):
    """Regression: the default output directory resolves through
    folder_paths.get_output_directory() at execute time (honoring ComfyUI's
    --output-directory), not the old pack-relative <pack>/../../output
    constant."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self._saved_output_dir = folder_paths.get_output_directory()
        self.addCleanup(folder_paths.set_output_directory, self._saved_output_dir)
        folder_paths.set_output_directory(self.root)

    def test_default_resolves_through_folder_paths_when_not_overridden(self):
        self.assertEqual(
            mts.get_default_output_dir(),
            os.path.normpath(folder_paths.get_output_directory()),
        )
        self.assertEqual(mts.get_default_output_dir(), self.root)
        out = Magik_Text_Save.execute(
            text="hello", output_path="", filename="ComfyUI",
            extension="txt", overwrite=False,
        )
        self.assertEqual(out.args, ("hello", os.path.join(self.root, "ComfyUI.txt")))
        self.assertTrue(os.path.isfile(out.args[1]))


if __name__ == "__main__":
    unittest.main()