"""Runs shelly_plug_tests.js with Node.js, or with the JavaScript engine that comes with macOS."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
ENGINE = shutil.which("node") or (JSC if os.path.exists(JSC) else None)


def read(*path):
    with open(os.path.join(HERE, *path), encoding="utf-8") as f:
        return f.read()


class ShellyPlug(unittest.TestCase):
    @unittest.skipUnless(ENGINE, "needs Node.js or macOS")
    def test_script(self):
        source = read("..", "src", "shelly", "shelly-plug.js")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tests.js")
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"const SOURCE = {json.dumps(source)};\n" + read("shelly_plug_tests.js"))
            run = subprocess.run([ENGINE, path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 universal_newlines=True, timeout=30)
        self.assertTrue(run.stdout.rstrip().endswith("all passed"), "\n" + run.stdout)


if __name__ == "__main__":
    unittest.main()
