import os
import tempfile
import unittest

from security_audit import run_security_audit


class TestSecurityAudit(unittest.TestCase):
    def test_clean_directory_passes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sample_py = os.path.join(tmpdir, "sample.py")
            with open(sample_py, "w", encoding="utf-8") as f:
                f.write("def add(a: int, b: int) -> int:\n    return a + b\n")

            report = run_security_audit(tmpdir)
            self.assertEqual(report["overall_status"], "PASS")
            self.assertEqual(report["total_findings"], 0)


if __name__ == "__main__":
    unittest.main()
