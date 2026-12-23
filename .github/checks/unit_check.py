"""One of the source's own test modules, where a skipped test counts as not passed.   python unit_check.py <source> <module>"""
import sys
import unittest

sys.path.insert(0, sys.argv[1])
result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromName(sys.argv[2]))
ran = result.testsRun - len(result.skipped)
print('VERDICT:', 'FAIL' if not result.wasSuccessful() else 'PASS' if ran and not result.skipped else 'CANNOT TELL (skipped or nothing ran)')
sys.exit(0 if result.wasSuccessful() and ran and not result.skipped else 1)
