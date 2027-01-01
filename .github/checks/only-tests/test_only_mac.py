"""Cases that mean something on a real Mac alone and need none of its graphics, in a file of their own: the computers that make the packages run it, and take
no more of the tests along than that. Everywhere else they are skipped."""
from pathlib import Path
import sys
import unittest


@unittest.skipUnless(sys.platform == 'darwin', 'Only a real Mac can say')
class OnlyMac(unittest.TestCase):
    def test_home_volume_counts_at_least_statfs_free_space(self):
        from freevideo_engine import disk_space
        home = disk_space.volume(Path.home())
        self.assertTrue(home['key'].startswith('apfs:disk'), home['key'])
        self.assertGreaterEqual(home['free_bytes'], home['statfs_free_bytes'])

    def test_disks_include_exactly_one_system_disk(self):
        from freevideo_engine import disk_space
        self.assertEqual(sum(disk['system'] for disk in disk_space.disks()), 1)

    def test_the_access_card_names_the_setting_path_of_the_mac(self):
        from freevideo_engine.failure_details import launcher_failure
        for zh, lines in ((False, ('FreeVideo does not have permission to change a file or folder it needs.', 'System Settings \u203a Privacy & Security \u203a Files and Folders')),
                          (True, ('FreeVideo 没有权限修改所需的文件或文件夹。', '“系统设置 \u203a 隐私与安全性 \u203a 文件和文件夹”'))):
            card = launcher_failure("'x'", zh=zh, exception=[dict(exception_type='PermissionError', errno=1)])['detail']
            for line in lines:
                self.assertIn(line, card)


if __name__ == '__main__':
    unittest.main()
