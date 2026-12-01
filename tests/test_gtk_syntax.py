import py_compile
import unittest
from pathlib import Path


class GtkFrontendTests(unittest.TestCase):
    def test_every_gtk_file_compiles(self):
        # GTK is not installed where the tests run, so this only catches syntax errors, not wrong calls.
        for f in sorted((Path(__file__).parent.parent / "marquee" / "gtk").glob("*.py")):
            py_compile.compile(str(f), doraise=True)


if __name__ == "__main__":
    unittest.main()
