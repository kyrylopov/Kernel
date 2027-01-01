"""Read the same temporary project through each Kernel Code entry point."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import core
from backend.services.code.project_fs import ProjectFS, PathOutsideProject, decode_text
from backend.services.code.protocol import clean

# Types, names, texts, expressions and samples next to a word like "password".
ORDINARY_CODE = [
    'password: string', 'password: string;', 'password: Uint8Array\n', 'token: uint256\n', 'token: Optional[str] = None',
    'def login(user, password: str = None):', 'password=None', 'login(password=password, token=token)',
    'password = password1', 'password=password1\n', 'token = request.headers["x"]', 'token = tokens[i1][i2]',
    'const token = ++this.modelRevision;', 'secret = hashlib.sha256(value).hexdigest()', 'pwd = os.getcwd()',
    'api_key = os.environ["API_KEY"]', 'password = getpass("Password: ")', 'PWD=/home/user1/project\n',
    '"password": "Введите пароль"', 'password = "Password must be at least 8 characters"', '"password": "string"',
    '{ token: "comment", foreground: "6A9955" }', '{ token: "string.sql2" }', 'password: "auth.password.label"',
    'password: "#password"', "password: 'input[name=password]'", 'password: ${{ secrets.DB_PASSWORD }}',
    'api_key="${API_KEY}"', 'api_key = "YOUR_API_KEY"', 'api_key="sk-..."', 'password = "********"',
    'url = "/api?token=" + token + "&password=" + pw1 + "&a"', '--color-token: #6a9955ff;',
    'class="sk-fading-circle sk-spinner-rotating-plane"', 'Basic functionality and bearer authentication',
]
KEYS = ["sk-" + "a" * 24, "sk-proj-" + "aB3-" * 12, "ghp_" + "a1" * 18, "github_pat_" + "a1" * 20, "AKIA" + "A1B2" * 4,
        "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEabcd\n-----END RSA " + "PRIVATE KEY-----"]
QUOTED_SECRETS = [
    'api_key = "private_value"', 'password = "Xk29!fjQ81z"', "'password': 'hunter2'", 'password="12345678"',
    'password = "Qwerty!zxc"', 'client_secret: "GOCSPX-a1B2c3D4e5F6"', 'apiKey = "correct-horse-battery-staple"',
]
OTHER_SECRETS = [
    'TOKEN = "1234567890:AAEh' + 'BOweik6ad9r_QXMENQjcrGbqCr4K-bc"',
    'token = "a1b2c3d4e5f6a7b8c9d0"',
    'TOKEN=1234567890:AAEh' + 'BOweik6ad9r_QXMENQjcrGbqCr4K-bc', 'password=synthetic-secret', 'password=hunter2',
    'password: hunter2\n', 'password: cGFzc3dvcmQxMjM=\n', 'password: str = "Xk29fjQ81z"', 'secret = Xk29fjQ81z',
    '"Server=db;User Id=sa;Password=Xk29!fjQ81z;"', 'https://x.example/?token=9f8e7d6c5b4a3210&a=1',
    'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.e30.abc', 'Authorization: Basic dXNlcjpwYXNz',
]


class TestSecrets(unittest.TestCase):
    def test_ordinary_code_is_left_alone(self):
        for text in ORDINARY_CODE:
            with self.subTest(text=text):
                self.assertEqual(clean(text), text)
                self.assertEqual(decode_text(text.encode()), text)
        self.assertEqual(clean("\n".join(ORDINARY_CODE)), "\n".join(ORDINARY_CODE))

    def test_real_secrets_are_hidden(self):
        for text in KEYS + QUOTED_SECRETS + OTHER_SECRETS:
            with self.subTest(text=text):
                hidden = clean(text)
                self.assertNotEqual(hidden, text)
                self.assertEqual(clean(hidden), hidden)
        for text in KEYS + QUOTED_SECRETS:
            with self.subTest(text=text), self.assertRaises(PermissionError):
                decode_text(f"value = 1\n{text}\n".encode())
            self.assertNotEqual(core.redact_secrets(text), text)  # the log of the program
        # Only the value disappears, the code around it stays readable.
        self.assertEqual(clean('login("me", password="Xk29!fjQ81z", retry=2)'), 'login("me", password="[СКРЫТО]", retry=2)')
        # Text that this program has already masked is not a key any more.
        self.assertEqual(decode_text(clean(KEYS[-1]).encode()), clean(KEYS[-1]))


class TestProjectFS(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = tmp / "Пример"
        self.root.mkdir()
        (self.root / "src").mkdir()
        (self.root / "src/main.py").write_text("print('hi')\n", encoding="utf-8")
        (self.root / "README.md").write_text("# demo", encoding="utf-8")
        self.fs = ProjectFS(self.root)

    def test_exact_resolution(self):
        self.assertEqual(self.fs.resolve(r".\src\main.py"), self.root / "src/main.py")
        for path in ["../other", "src/../other", "/absolute", "C:/Windows", "D:local",
                     "file.txt:ads", r"\\host\share", "con.txt", "src/NUL", "a/com1.log",
                     "LPT9", "a. ", "src/file.", "SHORT~1.txt"]:
            with self.subTest(path=path), self.assertRaises(PathOutsideProject):
                self.fs.resolve(path)
        with self.assertRaises(FileNotFoundError):
            self.fs.resolve("absent", must_exist=True)

    def test_secrets_and_ignored_folders(self):
        for name in [".env", ".ENV.local", "src/private.key", "id_ed25519", ".npmrc",
                     ".git/config", ".aws/config", ".ssh/known_hosts", "node_modules/meta.py"]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("hidden token", encoding="utf-8")
            for read in (self.fs.read_text, self.fs.read_for_viewer):
                with self.subTest(name=name), self.assertRaises(PermissionError):
                    read(name)
        (self.root / ".env.example").write_text("HOST=local", encoding="utf-8")
        self.assertEqual(self.fs.read_text(".env.example")["text"], "HOST=local")
        self.assertEqual(self.fs.search("hidden")["results"], [])
        self.assertEqual({row["path"] for row in self.fs.tree()},
                         {"README.md", "src", "src/main.py", ".env.example"})
        (self.root / "README.md").write_text('api_key = "private_value"', encoding="utf-8")
        self.assertIsNone(self.fs.summary()["readme"])
        self.assertFalse(self.fs.search("private_value")["results"])

    def test_private_paths_are_removed_from_tree_summary_reads_search_and_copy(self):
        from backend.services.code.approvals import Run
        from backend.services.code.launch import Plan
        from backend.services.code.sandbox import _stage
        import sys

        secrets = self.root / "private"
        secrets.mkdir()
        (secrets / "data.txt").write_text("private marker")
        self.root.joinpath(".kernelignore").write_text("# relative names\nPRIVATE/\nREADME.md\n", encoding="utf-8")
        fs = ProjectFS(self.root)
        self.assertIsNone(fs.summary()["readme"])
        self.assertNotIn("README.md", fs.summary()["configs"])
        self.assertFalse(fs.search("private marker")["results"])
        self.assertEqual({row["path"] for row in fs.tree()}, {"src", "src/main.py"})
        for path in ("README.md", "Private/data.txt", ".kernelignore"):
            with self.assertRaises(PermissionError):
                fs.read_for_viewer(path)
        dest = self.root.parent / "copy"
        dest.mkdir()
        run = Run("p", "t", str(self.root), read_only=False, project_identity=fs.identity, policy_id=fs.policy_id)
        plan = Plan.create(self.root, "fixture", (sys.executable,))
        _stage(run, plan, dest)
        self.assertEqual({p.relative_to(dest).as_posix() for p in dest.rglob("*")}, {"src", "src/main.py"})

    def test_invalid_exclusions_stop_project_access(self):
        for bad in (b"../elsewhere", b"private/*", b"!private", b"/path", b"\xff", b"x" * 65537):
            (self.root / ".kernelignore").write_bytes(bad)
            with self.subTest(value=bad[:10]), self.assertRaises(PermissionError):
                ProjectFS(self.root)

    def test_project_kept_in_a_folder_with_an_ordinary_name(self):
        for name in ("build", "env", "dist", "target", "coverage"):
            root = self.root.parent / name / "app"
            (root / "build").mkdir(parents=True)
            (root / "main.py").write_text("x = 1", encoding="utf-8")
            (root / "build/output.js").write_text("x = 1", encoding="utf-8")
            with self.subTest(name=name):
                fs = ProjectFS(root)
                self.assertEqual([row["path"] for row in fs.tree()], ["main.py"])
                with self.assertRaises(PermissionError):
                    fs.read_text("build/output.js")
        for name in (".git", "node_modules", "venv", "site-packages", ".ssh", "secrets", "kernel_code"):
            root = self.root.parent / name / "app"
            root.mkdir(parents=True)
            with self.subTest(name=name), self.assertRaises(PathOutsideProject):
                ProjectFS(root)

    def test_search_summary_and_limits(self):
        hit, = self.fs.search("HI", "*.py")["results"]
        self.assertEqual((hit["path"], hit["line"]), ("src/main.py", 1))
        self.assertEqual(self.fs.summary()["languages"]["Python"], 1)
        self.assertEqual(self.fs.summary()["readme"], "# demo")
        (self.root / "long").write_bytes(b"a\n" * 70_000 + b"tail")
        prefix = self.fs.read_text("long")
        self.assertTrue(prefix["truncated"])
        self.assertFalse(prefix["complete"])
        suffix = self.fs.read_text("long", 70_001)
        self.assertEqual(suffix["text"], "tail")
        self.assertFalse(suffix["complete"])
        self.assertEqual(suffix["sha256"], prefix["sha256"])
        self.assertTrue(self.fs.read_for_viewer("long")["complete"])
        with self.assertRaises(ValueError):
            self.fs.read_text("long", 0)
        (self.root / "binary").write_bytes(b"\0text")
        with self.assertRaises(ValueError):
            self.fs.read_for_viewer("binary")

    def test_replaced_project_and_walk_errors(self):
        errors = []
        with patch("os.listdir", side_effect=PermissionError("blocked")):
            self.assertEqual(self.fs.tree(errors=errors), [])
            self.assertTrue(errors)
            self.assertTrue(self.fs.summary()["incomplete"])
        self.root.rename(self.root.with_name("old"))
        self.root.mkdir()
        with self.assertRaises(PermissionError):
            self.fs.resolve("new")

    def test_linked_files(self):
        outside = self.root.parent / "other"
        outside.write_text("outside")
        (self.root / "README.md").unlink()
        try:
            os.link(outside, self.root / "README.md")
        except PermissionError:
            self.skipTest("No permission to create a hard link")
        self.assertIsNone(self.fs.summary()["readme"])
        self.assertFalse(self.fs.search("outside")["results"])
        with self.assertRaises(PermissionError):
            self.fs.read_for_viewer("README.md")

    def test_directory_link(self):
        outside = self.root.parent / "other"
        outside.mkdir()
        (outside / "test").write_text("outside")
        link = self.root / "linked"
        if os.name == "nt":
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                                    capture_output=True)
            if result.returncode:
                self.skipTest("Could not create a junction in this environment")
        else:
            link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(PermissionError):
            self.fs.read_text("linked/test")
        self.assertFalse(self.fs.search("outside")["results"])
        self.assertFalse(any(row["path"].startswith("linked") for row in self.fs.tree()))
