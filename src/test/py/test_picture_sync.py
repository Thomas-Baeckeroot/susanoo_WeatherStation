"""Tests of picture_sync.py: the rsync commands copying the pictures of a remote station to the master.

Stdlib only. Run from the repository root with any python3 >= 3.7:
    python3 -m unittest discover -s src/test/py -p test_picture_sync.py -v
"""
import configparser
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py")))

import picture_sync  # noqa: E402

PICTURE = "cam1/2026/11-28/cam1_2026-11-28Z12-34-56.jpg"


def config(text):
    parser = configparser.ConfigParser()
    parser.read_string(text)
    return parser


class RemoteSettingsTest(unittest.TestCase):

    def test_dedicated_account_restricted_by_rrsync(self):
        settings = picture_sync.remote_settings(config(
            "[remote:192.168.1.170]\nrsync_user = meteo-sync\ncaptures_folder = .\nssh_port = 2222\n"),
            "192.168.1.170")
        self.assertEqual(("meteo-sync", 2222, "."), settings)

    def test_older_stations_keep_working(self):
        # No new key: the master logs in as the web user, with an absolute path, as before
        settings = picture_sync.remote_settings(config("[remote:192.168.1.169]\nuser = remote_pi\n"), "192.168.1.169")
        self.assertEqual(("web", 22, "/home/pi/meteo/captures"), settings)

    def test_trailing_slashes_dropped(self):
        settings = picture_sync.remote_settings(config("[remote:h]\ncaptures_folder = /srv/captures/\n"), "h")
        self.assertEqual("/srv/captures", settings[2])


class RelativePathTest(unittest.TestCase):

    def test_plain_relative_paths_only(self):
        self.assertEqual(PICTURE, picture_sync.relative_path(PICTURE))
        self.assertEqual("cam1", picture_sync.relative_path("cam1"))
        for path in ("../../.ssh/authorized_keys", "cam1/../../x", "/etc/passwd", "./cam1", "cam1//x", "cam1/",
                     "", None, "cam1\\..\\x"):
            self.assertIsNone(picture_sync.relative_path(path), path)


class CameraFolderTest(unittest.TestCase):

    def test_only_inside_the_camera_folder(self):
        self.assertEqual(PICTURE, picture_sync.picture_of_camera(PICTURE, "cam1"))
        self.assertIsNone(picture_sync.picture_of_camera(PICTURE, "cam"))  # 'cam1/...' is not in 'cam/'
        self.assertIsNone(picture_sync.picture_of_camera("cam2/2026/x.jpg", "cam1"))  # another camera's folder
        self.assertIsNone(picture_sync.picture_of_camera("cam1/../cam2/x.jpg", "cam1"))
        self.assertIsNone(picture_sync.picture_of_camera(None, "cam1"))

    def test_symlink_planted_under_captures(self):
        # A link copied from a remote (before --no-links) could lead a later copy out of the captures folder
        root = tempfile.mkdtemp(prefix="picture-sync-test-")
        try:
            captures = os.path.join(root, "captures")
            os.makedirs(os.path.join(captures, "cam1", "2026"))
            os.makedirs(os.path.join(root, "ssh"))
            os.symlink(os.path.join(root, "ssh"), os.path.join(captures, "cam1", "evil"))
            self.assertTrue(picture_sync.inside(captures, "cam1/2026/x.jpg"))
            self.assertTrue(picture_sync.inside(captures, "cam1/new/x.jpg"))  # folders not created yet
            self.assertFalse(picture_sync.inside(captures, "cam1/evil/authorized_keys"))
            # The camera folder itself may be a link made on the master (e.g. to another volume): checked against
            # the camera folder, not the captures root, as the collector does
            os.makedirs(os.path.join(root, "volume2", "cam2", "2026"))
            os.symlink(os.path.join(root, "volume2", "cam2"), os.path.join(captures, "cam2"))
            self.assertTrue(picture_sync.inside(os.path.join(captures, "cam2"), "2026/x.jpg"))
            self.assertFalse(picture_sync.inside(captures, "cam2/2026/x.jpg"))
        finally:
            shutil.rmtree(root)


class CommandsTest(unittest.TestCase):
    SETTINGS = ("meteo-sync", 22, ".")

    def test_last_picture_through_rsync_only(self):
        # Not scp: an account restricted by rrsync only accepts rsync
        command = picture_sync.last_picture_command(self.SETTINGS, "192.168.1.170", PICTURE, "/home/meteo/x.jpg")
        self.assertEqual("rsync", command[0])
        self.assertEqual("meteo-sync@192.168.1.170:./" + PICTURE, command[-2])
        self.assertEqual("/home/meteo/x.jpg", command[-1])
        rsh = command[command.index("--rsh") + 1]
        self.assertIn("BatchMode=yes", rsh)  # from cron: never prompts
        self.assertIn("ConnectTimeout=10", rsh)
        self.assertEqual("60", command[command.index("--timeout") + 1])
        # Never the remote's symlinks: --no-links after --archive (which includes --links)
        self.assertGreater(command.index("--no-links"), command.index("--archive"))

    def test_camera_folder(self):
        command = picture_sync.camera_folder_command(self.SETTINGS, "h", "cam1", "/home/meteo/meteo/captures/cam1")
        self.assertEqual(["meteo-sync@h:./cam1/", "/home/meteo/meteo/captures/cam1/"], command[-2:])
        self.assertIn("--size-only", command)
        self.assertGreater(command.index("--no-links"), command.index("--archive"))
        legacy = picture_sync.camera_folder_command(("web", 22, "/home/pi/meteo/captures"), "h", "cam1", "/d/")
        self.assertEqual(["web@h:/home/pi/meteo/captures/cam1/", "/d/"], legacy[-2:])


if __name__ == "__main__":
    unittest.main()
