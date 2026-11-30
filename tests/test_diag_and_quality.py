import ast
import logging
import tempfile
import unittest
from pathlib import Path

from chd_buddy.core import diag

PKG_ROOT = Path(__file__).resolve().parent.parent / "chd_buddy"


class TestDiagnosticsAndStaticQuality(unittest.TestCase):
    def test_log_suppressed_records_counts_and_debug_log(self):
        diag.reset_suppressed_counts()
        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "diag.log"
            logger = diag.configure_diagnostics(log_file=log_file, level=logging.DEBUG)
            try:
                diag.log_suppressed("unit.test.ctx", ValueError("sample failure"))
                counts = diag.suppressed_counts()
                self.assertEqual(counts.get("unit.test.ctx"), 1)
                for h in list(logger.handlers):
                    h.flush()
                text = log_file.read_text(encoding="utf-8")
                self.assertIn("[unit.test.ctx] ValueError: sample failure", text)
            finally:
                for h in list(logger.handlers):
                    if isinstance(h, logging.FileHandler):
                        logger.removeHandler(h)
                        h.close()

    def test_no_silent_except_pass_in_package(self):
        offenders = []
        for py in sorted(PKG_ROOT.rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler):
                    if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                        offenders.append(f"{py.relative_to(PKG_ROOT)}:{node.lineno}")
        self.assertEqual(offenders, [], f"Silent except...pass blocks found: {offenders}")

    def test_no_mutable_default_arguments_b006(self):
        offenders = []
        for py in sorted(PKG_ROOT.rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defaults = list(node.args.defaults) + [
                        d for d in node.args.kw_defaults if d is not None
                    ]
                    for d in defaults:
                        if isinstance(d, (ast.List, ast.Dict, ast.Set)):
                            offenders.append(
                                f"{py.relative_to(PKG_ROOT)}:{node.lineno} ({node.name})"
                            )
        self.assertEqual(offenders, [], f"Mutable default args (B006): {offenders}")

    def test_no_duplicate_dict_keys_f601(self):
        offenders = []
        for py in sorted(PKG_ROOT.rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Dict):
                    seen = set()
                    for k in node.keys:
                        if isinstance(k, ast.Constant):
                            key = (type(k.value), k.value)
                            if key in seen:
                                offenders.append(
                                    f"{py.relative_to(PKG_ROOT)}:{k.lineno} ({k.value!r})"
                                )
                            seen.add(key)
        self.assertEqual(offenders, [], f"Duplicate dict keys (F601): {offenders}")


if __name__ == "__main__":
    unittest.main()
