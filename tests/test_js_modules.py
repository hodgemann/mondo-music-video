"""Every browser module must parse as an ES module: one early error (a repeated `const`, say) stops the whole UI loading."""
import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "webapp"
PARSE = """
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
let failed = 0;
for (const file of process.argv.slice(1)) {
  try { new vm.SourceTextModule(readFileSync(file, "utf8"), { identifier: file }); }
  catch (error) { failed += 1; console.log(`${file}: ${error.message}`); }
}
process.exit(failed ? 1 : 0);
"""


@unittest.skipUnless(shutil.which("node"), "node is required to parse the browser modules")
class BrowserModuleTests(unittest.TestCase):
    def test_every_browser_module_parses_as_an_es_module(self):
        modules = sorted(str(p) for p in [WEB / "app.js", *(WEB / "js").glob("*.js")])
        self.assertGreater(len(modules), 10)
        done = subprocess.run(["node", "--experimental-vm-modules", "--no-warnings", "-e", PARSE, *modules],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_repeated_const_is_caught(self):
        with self.subTest("the check itself fails on the fork's defect"):
            import tempfile
            with tempfile.TemporaryDirectory() as tmp:
                bad = Path(tmp) / "bad.js"
                bad.write_text('export function f() {\n  const a = 1;\n  const a = 2;\n}\n', encoding="utf-8")
                done = subprocess.run(["node", "--experimental-vm-modules", "--no-warnings", "-e", PARSE, str(bad)],
                                      capture_output=True, text=True, timeout=60)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("already been declared", done.stdout)


if __name__ == "__main__":
    unittest.main()
