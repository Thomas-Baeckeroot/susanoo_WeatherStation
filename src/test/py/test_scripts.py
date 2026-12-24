"""The station's shell scripts that need no database, in temporary folders (bash and git needed, else skipped):
- update.sh: a clone of a temporary repository holding it, with stand-ins of the database scripts (which record their
  calls): the new version pulled, its new CHANGELOG.md entries shown, a backup before the migrations, what is left to
  do, a second run with nothing to do, local changes in the way, a failed migration then a second run, update.sh
  changed by the pull;
- backup.sh with a stand-in of mysqldump;
- create_server_pages.sh and remove-oldest-captures.sh in a copy of the repository under another folder name
  (remove-oldest-captures.sh: only when the pictures can bring the disk under 80 %, a day that cannot be removed).

Kept compatible with Python 3.7 (system python3 of the Raspberry Pis).
"""
import os
import shutil
import subprocess
import tempfile
import time
import unittest

REPOSITORY = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
TOOLS = shutil.which("bash") and shutil.which("git")


def read(path):
    with open(path) as source:
        return source.read()


def gnu_find():
    """remove-oldest-captures.sh sorts the pictures' folders with GNU find's -printf (Linux; not macOS's find)."""
    return subprocess.run(["find", ".", "-maxdepth", "0", "-printf", ""], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0

# Stand-ins of the database scripts for update.sh: they record their calls in $CALLS, the applied migrations in $APPLIED
DB_MIGRATE = """#!/bin/bash
echo "db_migrate.sh $*" >> "$CALLS"
for file in "$(dirname "$0")"/db_migrations/*.sql; do
    version=$(basename "$file")
    if grep -q -x -F "$version" "$APPLIED" 2> /dev/null; then
        [ "$1" = "--status" ] && echo "applied  $version"
    elif [ "$1" = "--status" ]; then
        echo "pending  $version"
    elif [ -n "$FAIL_MIGRATION" ]; then
        echo "FAILED: $version" >&2
        exit 1
    else
        echo "$version" >> "$APPLIED"
        echo "applied $version"
    fi
done
"""
BACKUP = """#!/bin/bash
echo "backup.sh" >> "$CALLS"
echo "Backup written to $HOME/dump.sql.gz"
"""
CREATE_PAGES = """#!/bin/bash
echo "create_server_pages.sh $*" >> "$CALLS"
ln -sfn "$(dirname "$0")/../src/main/py/public_html/export.html.py" "$1/../$2/public_html/export.html"
"""


@unittest.skipUnless(TOOLS, "needs bash and git")
class UpdateTest(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="update-test-")
        self.origin = os.path.join(self.folder, "origin")  # stands for GitHub
        self.station = os.path.join(self.folder, "station")
        self.home = os.path.join(self.folder, "home")
        os.makedirs(os.path.join(self.folder, "web", "public_html"))  # the web root of the user 'web'
        os.makedirs(self.home)
        self.calls_file = os.path.join(self.folder, "calls.txt")
        self.applied = os.path.join(self.folder, "applied.txt")
        with open(self.applied, "w") as out:
            out.write("001_first.sql\n")
        self.env = dict(os.environ, HOME=self.home, CALLS=self.calls_file, APPLIED=self.applied, WEB_USER="web",
                        PY_VENV=os.path.join(self.folder, "no-venv"), LC_ALL="C",
                        GIT_AUTHOR_NAME="test", GIT_AUTHOR_EMAIL="test@example.org",
                        GIT_COMMITTER_NAME="test", GIT_COMMITTER_EMAIL="test@example.org",
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.path.join(self.folder, "gitconfig"),
                        # Never the station's own root copies nor its web server
                        SUSANOO_WEB_SERVICE_FILE=os.path.join(self.folder, "none.service"),
                        SUSANOO_WATCHDOG_COPIES=os.path.join(self.folder, "no-copies"),
                        SUSANOO_SYNOLOGY_LAUNCHER=os.path.join(self.folder, "no-launcher"))
        self.env.pop("FAIL_MIGRATION", None)
        with open(self.env["GIT_CONFIG_GLOBAL"], "w") as out:
            out.write("[init]\n\tdefaultBranch = master\n[pull]\n\trebase = false\n")
        self.write("update.sh", read(os.path.join(REPOSITORY, "update.sh")), mode=0o755)
        self.write("bin/helper_functions.sh", read(os.path.join(REPOSITORY, "bin", "helper_functions.sh")))
        self.write("bin/db_migrate.sh", DB_MIGRATE, mode=0o755)
        self.write("bin/backup.sh", BACKUP, mode=0o755)
        self.write("bin/create_server_pages.sh", CREATE_PAGES, mode=0o755)
        self.write("bin/db_migrations/001_first.sql", "SELECT 1;\n")
        self.write("CHANGELOG.md", "# Release notes\n\n### Version 1.0.0\n\n- The first version\n")
        self.write("src/main/py/server3.py", "# the web server\n")
        self.write("src/main/py/public_html/export.html.py", "# a page\n")
        self.write("install_python_venv_and_libs.sh", "# the libraries\n")
        self.git(self.origin, "init", "-q")
        self.commit("version 1.0.0")
        self.git(self.folder, "clone", "-q", self.origin, self.station)

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def write(self, name, text, mode=0o644):
        path = os.path.join(self.origin, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as out:
            out.write(text)
        os.chmod(path, mode)

    def git(self, folder, *args):
        return subprocess.run(["git", "-C", folder] + list(args), env=self.env, check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True).stdout

    def commit(self, message):
        self.git(self.origin, "add", "-A")
        self.git(self.origin, "commit", "-q", "-m", message)

    def new_version(self):
        """A version 1.1.0 with a migration, a CHANGELOG entry and a change of the web server."""
        self.write("CHANGELOG.md", read(os.path.join(self.origin, "CHANGELOG.md")).replace(
            "### Version 1.0.0", "### Version 1.1.0\n\n- Something new for the users\n\n### Version 1.0.0"))
        self.write("bin/db_migrations/002_second.sql", "SELECT 2;\n")
        self.write("src/main/py/server3.py", "# the web server, changed\n")
        self.commit("version 1.1.0")

    def update(self, *args, **env):
        return subprocess.run(["bash", os.path.join(self.station, "update.sh")] + list(args),
                              env=dict(self.env, **env), cwd=self.home, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True, timeout=60)

    def calls(self):
        if not os.path.exists(self.calls_file):
            return []
        with open(self.calls_file) as recorded:
            return recorded.read().splitlines()

    def last_update(self):
        return subprocess.run(["git", "-C", self.station, "config", "--get", "susanoo.updated"], env=self.env,
                              stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()

    def test_new_version_then_nothing_to_do(self):
        self.new_version()
        result = self.update()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("- Something new for the users", result.stdout)
        self.assertNotIn("- The first version", result.stdout)  # only what is new
        # The backup before the migrations, both after their status; then the links of the pages
        self.assertEqual(["db_migrate.sh --status", "backup.sh", "db_migrate.sh ",
                          "create_server_pages.sh %s web" % self.home], self.calls())
        self.assertIn("Migrations to apply: 002_second.sql", result.stdout)
        self.assertIn("new: export.html", result.stdout)
        self.assertIn("TO DO: Restart the web server", result.stdout)
        self.assertIn("Still to do by hand:\n- Restart the web server", result.stdout)
        self.assertEqual(self.git(self.origin, "rev-parse", "HEAD").strip(), self.last_update())
        # Run again: already up to date, nothing to do
        os.remove(self.calls_file)
        again = self.update()
        self.assertEqual(0, again.returncode, again.stdout + again.stderr)
        self.assertIn("already up to date", again.stdout)
        self.assertIn("No migration to apply", again.stdout)
        self.assertIn("Nothing left to do.", again.stdout)
        self.assertNotIn("backup.sh", self.calls())

    def test_local_changes_in_the_way(self):
        with open(os.path.join(self.station, "CHANGELOG.md"), "a") as out:
            out.write("- my own note\n")
        self.new_version()
        result = self.update()
        self.assertEqual(1, result.returncode)
        self.assertIn("ERROR: the new version could not be fetched", result.stderr)
        self.assertIn("git diff > ~/my-changes.diff", result.stderr)
        self.assertEqual([], self.calls())  # nothing else done
        self.assertEqual("", self.last_update())

    def test_failed_migration_then_run_again(self):
        self.new_version()
        result = self.update(FAIL_MIGRATION="1")
        self.assertEqual(1, result.returncode)
        self.assertIn("A migration failed", result.stderr)
        # Not completed: the version before the pull kept, for the next run
        self.assertEqual(self.git(self.origin, "rev-parse", "HEAD~1").strip(), self.last_update())
        # Run again once fixed: from where it stopped (the changes of the pull told again, the migration applied)
        again = self.update()
        self.assertEqual(0, again.returncode, again.stdout + again.stderr)
        self.assertIn("- Something new for the users", again.stdout)
        self.assertIn("applied 002_second.sql", again.stdout)
        self.assertIn("TO DO: Restart the web server", again.stdout)

    def test_pulled_by_hand_before_the_first_run(self):
        # A station older than update.sh: 'git pull' by hand, which brings update.sh, then update.sh
        self.new_version()
        self.git(self.station, "pull", "-q", "--ff-only")
        result = self.update()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("- Something new for the users", result.stdout)
        self.assertIn("TO DO: Restart the web server", result.stdout)

    def test_root_copies_that_differ(self):
        # The watchdog's copies: one older than the repository's
        copies = self.env["SUSANOO_WATCHDOG_COPIES"]
        os.makedirs(copies)
        self.write("src/main/py/watchdog_gpio.py", "# the watchdog\n")
        self.write("src/main/py/utils.py", "# utils, new\n")
        self.write("bin/susanoo_WeatherStation_startWebServer.sh", read(
            os.path.join(REPOSITORY, "bin", "susanoo_WeatherStation_startWebServer.sh")), mode=0o755)
        self.commit("watchdog and launcher")
        with open(os.path.join(copies, "watchdog_gpio.py"), "w") as out:
            out.write("# the watchdog\n")
        with open(os.path.join(copies, "utils.py"), "w") as out:
            out.write("# utils, old\n")
        # The Synology launcher: the paths of its first lines are this NAS's, the rest as in the repository
        launcher = read(os.path.join(REPOSITORY, "bin", "susanoo_WeatherStation_startWebServer.sh"))
        with open(self.env["SUSANOO_SYNOLOGY_LAUNCHER"], "w") as out:
            out.write(launcher.replace('WEB_USER="web"', 'WEB_USER="www"').replace(
                "/var/services/homes/meteo/meteo/", "/volume2/station/repository/"))
        result = self.update()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("TO DO: The watchdog's copies differ from this version. As an administrator: sudo install -o root"
                      " -g root -m 644 %s/src/main/py/utils.py %s/ ;" % (self.station, copies), result.stdout)
        self.assertNotIn("watchdog_gpio.py " + copies, result.stdout)  # the same: not to copy
        self.assertNotIn("differs from bin/susanoo_WeatherStation_startWebServer.sh", result.stdout)
        # A launcher changed in the repository: its copy is to be made again
        self.write("bin/susanoo_WeatherStation_startWebServer.sh", launcher + "# changed\n", mode=0o755)
        self.commit("launcher changed")
        again = self.update()
        self.assertEqual(0, again.returncode, again.stdout + again.stderr)
        self.assertIn("TO DO: %s differs from bin/susanoo_WeatherStation_startWebServer.sh"
                      % self.env["SUSANOO_SYNOLOGY_LAUNCHER"], again.stdout)

    def test_update_sh_changed_by_the_pull(self):
        new_update = read(os.path.join(self.origin, "update.sh")).replace(
            "\nmain \"$@\"\n", "\necho 'NEW UPDATE.SH'\nmain \"$@\"\n")
        self.write("update.sh", new_update, mode=0o755)
        self.commit("update.sh changed")
        result = self.update()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("update.sh itself changed: its new version goes on.", result.stdout)
        self.assertIn("NEW UPDATE.SH", result.stdout)
        self.assertEqual(1, result.stdout.count("=== New version (git pull)"))  # pulled once


@unittest.skipUnless(TOOLS, "needs bash and git")
class BackupTest(unittest.TestCase):
    """bin/backup.sh with a stand-in of mysqldump: the dump compressed into BackupFolder, readable by all; a dump that
    fails halfway removed (it would look like a backup), an error for update.sh."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="backup-test-")
        self.backups = os.path.join(self.folder, "backups")
        os.makedirs(self.backups)
        self.config = os.path.join(self.folder, "station.conf")
        with open(self.config, "w") as out:
            out.write("[DATABASE]\nuser = collector\npassword = secret\nname = station_db\nBackupFolder = %s\n"
                      % self.backups)
        self.tools = os.path.join(self.folder, "tools")
        os.makedirs(self.tools)

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def backup(self, mysqldump):
        with open(os.path.join(self.tools, "mysqldump"), "w") as out:
            out.write("#!/bin/sh\n" + mysqldump)
        os.chmod(os.path.join(self.tools, "mysqldump"), 0o755)
        env = dict(os.environ, HOME=self.folder, SUSANOO_CONFIG=self.config,
                   PATH=self.tools + os.pathsep + os.environ["PATH"])
        return subprocess.run(["bash", os.path.join(REPOSITORY, "bin", "backup.sh")], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True, timeout=60)

    def test_dump_compressed_in_the_backup_folder(self):
        result = self.backup('echo "-- dump of $*"\n')
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        dumps = os.listdir(self.backups)
        self.assertEqual(1, len(dumps), dumps)
        self.assertRegex(dumps[0], r"^mysqldump_station_db_\d{4}-\d{2}-\d{2}\.sql\.gz$")
        dump = os.path.join(self.backups, dumps[0])
        self.assertIn("Backup written to " + dump, result.stdout)
        self.assertEqual(0o644, os.stat(dump).st_mode & 0o777)
        content = subprocess.run(["gzip", "-dc", dump], stdout=subprocess.PIPE, universal_newlines=True).stdout
        self.assertIn("--single-transaction --databases station_db", content)
        self.assertNotIn("secret", content)  # the password in a private option file, not on the command line

    def test_failed_dump_removed(self):
        result = self.backup('echo "-- the first tables"\nexit 2\n')
        self.assertNotEqual(0, result.returncode)
        self.assertEqual([], os.listdir(self.backups))


@unittest.skipUnless(TOOLS, "needs bash and git")
class RepositoryFolderTest(unittest.TestCase):
    """create_server_pages.sh and remove-oldest-captures.sh in a repository cloned under another name."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="folder-test-")
        self.repository = os.path.join(self.folder, "WeatherStation")
        shutil.copytree(os.path.join(REPOSITORY, "bin"), os.path.join(self.repository, "bin"))
        shutil.copytree(os.path.join(REPOSITORY, "src", "main", "py", "public_html"),
                        os.path.join(self.repository, "src", "main", "py", "public_html"))
        self.home = os.path.join(self.folder, "home")
        os.makedirs(self.home)

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def run_script(self, name, *args, **env):
        return subprocess.run(["bash", os.path.join(self.repository, "bin", name)] + list(args),
                              env=dict(os.environ, HOME=self.home, **env), cwd=self.home, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True, timeout=60)

    def test_server_pages_link_to_the_repository(self):
        if os.geteuid() == 0:
            self.skipTest("run as root")
        # The web root made once by root (here already there, owned by the collector user: no sudo)
        web_root = os.path.join(self.folder, "web", "public_html")
        os.makedirs(os.path.join(web_root, "html"))
        result = self.run_script("create_server_pages.sh", self.home, "web")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        pages = os.path.join(self.repository, "src", "main", "py", "public_html")
        self.assertEqual(os.path.join(pages, "index.html.py"), os.readlink(os.path.join(web_root, "index.html")))
        self.assertEqual(os.path.join(pages, "html", "graph.js"),
                         os.readlink(os.path.join(web_root, "html", "graph.js")))
        self.assertEqual(os.path.join(self.repository, "captures"), os.readlink(os.path.join(web_root, "captures")))
        self.assertEqual(os.path.join(pages, "health.json.py"), os.readlink(os.path.join(web_root, "health.json")))

    def test_links_to_removed_pages_removed(self):
        if os.geteuid() == 0:
            self.skipTest("run as root")
        web_root = os.path.join(self.folder, "web", "public_html")
        os.makedirs(os.path.join(web_root, "html"))
        pages = os.path.join(self.repository, "src", "main", "py", "public_html")
        # A page of an older version (disk.json), and links that are not ours (one dangling)
        os.symlink(os.path.join(pages, "disk.json.py"), os.path.join(web_root, "disk.json"))
        os.symlink(os.path.join(pages, "html", "old.js"), os.path.join(web_root, "html", "old.js"))
        os.symlink("/nowhere/stats.html", os.path.join(web_root, "stats.html"))
        os.symlink(self.home, os.path.join(web_root, "home"))
        result = self.run_script("create_server_pages.sh", self.home, "web")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertFalse(os.path.lexists(os.path.join(web_root, "disk.json")))
        self.assertFalse(os.path.lexists(os.path.join(web_root, "html", "old.js")))
        self.assertIn("/disk.json' removed: its page is no longer in the repository", result.stdout)
        self.assertEqual("/nowhere/stats.html", os.readlink(os.path.join(web_root, "stats.html")))
        self.assertEqual(self.home, os.readlink(os.path.join(web_root, "home")))

    DAYS =["cam/2020/01-01", "cam/2020/01-02", "other/2021/02-01"]

    def pictures(self):
        """Three days of pictures, 300, 200 and 100 days old; returns the captures folder."""
        captures = os.path.join(self.repository, "captures")
        for age, day in zip((300, 200, 100), self.DAYS):
            os.makedirs(os.path.join(captures, day))
            with open(os.path.join(captures, day, "picture.jpg"), "w") as out:
                out.write("jpg")
            then = time.time() - age * 86400
            os.utime(os.path.join(captures, day), (then, then))
        return captures

    def disk_tools(self, pictures_kb, *df_lines):
        """Stand-ins of df (a line per call, the last one then repeated; its arguments in df.args), du (the size of the
        pictures; its arguments in du.args) and sleep (skipped). Returns the environment using them."""
        tools = os.path.join(self.folder, "tools")
        os.makedirs(tools)
        scripts = {
            "df": ('#!/bin/bash\necho "$*" >> "{folder}/df.args"\n'
                   'n=$(cat "{folder}/df.count" 2> /dev/null || echo 0)\necho $((n + 1)) > "{folder}/df.count"\n'
                   'lines=({lines})\n[ "$n" -ge "${{#lines[@]}}" ] && n=$((${{#lines[@]}} - 1))\n'
                   'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\necho "${{lines[$n]}}"\n'),
            "du": '#!/bin/bash\necho "$*" >> "{folder}/du.args"\nprintf "{pictures}\\t%s\\n" "$2"\n',
            "sleep": "#!/bin/sh\n",
        }
        for name, script in scripts.items():
            with open(os.path.join(tools, name), "w") as out:
                out.write(script.format(folder=self.folder, pictures=pictures_kb,
                                        lines=" ".join('"%s"' % line for line in df_lines)))
            os.chmod(os.path.join(tools, name), 0o755)
        return {"PATH": tools + os.pathsep + os.environ["PATH"]}

    @unittest.skipUnless(gnu_find(), "needs GNU find")
    def test_oldest_pictures_removed_while_the_disk_is_too_full(self):
        # In a folder whose name has a space: the whole path of the oldest day removed
        spaced = os.path.join(self.folder, "Weather Station")
        os.rename(self.repository, spaced)
        self.repository = spaced
        captures = self.pictures()
        untouched = os.path.join(self.repository, "src", "x", "y", "z")
        os.makedirs(untouched)
        # A disk 85 % full (5 KB too many), then 70 % once a day removed: the pictures (50 KB) can bring it under 80 %
        env = self.disk_tools(50, "/dev/sda1 100 85 15 85% /", "/dev/sda1 100 70 30 70% /")
        result = self.run_script("remove-oldest-captures.sh", **env)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Removing oldest folder: " + os.path.join(captures, "cam/2020/01-01") + "\n", result.stdout)
        self.assertFalse(os.path.exists(os.path.join(captures, self.DAYS[0])))
        self.assertTrue(os.path.exists(os.path.join(captures, self.DAYS[1])))
        self.assertTrue(os.path.exists(os.path.join(captures, self.DAYS[2])))
        self.assertTrue(os.path.exists(untouched))
        # The disk of the pictures, and their size
        self.assertEqual("-Pk %s/" % captures, read(os.path.join(self.folder, "df.args")).splitlines()[0])
        self.assertEqual("-sk %s/" % captures, read(os.path.join(self.folder, "du.args")).strip())

    def test_pictures_kept_when_they_are_not_what_fills_the_disk(self):
        captures = self.pictures()
        # A disk 85 % full (5 KB too many) of other files: removing all the pictures (3 KB) would not be enough
        env = self.disk_tools(3, "/dev/sda1 100 85 15 85% /")
        result = self.run_script("remove-oldest-captures.sh", **env)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn(" ERROR   remove-oldest-captures.sh (", result.stdout)
        self.assertIn("is 85% full, but its pictures take only 0 MB: deleting them would not bring it under 80%. "
                      "Nothing deleted: something else fills the disk", result.stdout)
        self.assertNotIn("Removing", result.stdout)
        for day in self.DAYS:
            self.assertTrue(os.path.exists(os.path.join(captures, day)), day)

    @unittest.skipUnless(gnu_find(), "needs GNU find")
    def test_day_that_cannot_be_removed(self):
        if os.geteuid() == 0:
            self.skipTest("run as root")
        captures = self.pictures()
        year = os.path.join(captures, "cam", "2020")
        os.chmod(year, 0o555)  # its days cannot be removed
        try:
            # A disk that stays too full
            result = self.run_script("remove-oldest-captures.sh", **self.disk_tools(50, "/dev/sda1 100 85 15 85% /"))
        finally:
            os.chmod(year, 0o755)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn(" ERROR   remove-oldest-captures.sh (", result.stdout)
        day = os.path.join(captures, self.DAYS[0])
        self.assertIn("Could not remove '%s' (its rights?): stopped." % day, result.stdout)
        self.assertEqual(1, result.stdout.count("Removing oldest folder"))  # not again and again

    def test_no_captures_folder(self):
        result = self.run_script("remove-oldest-captures.sh")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("nothing to remove", result.stdout)


if __name__ == "__main__":
    unittest.main()
