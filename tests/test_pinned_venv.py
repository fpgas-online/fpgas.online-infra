"""roles/site_venv/files/pinned_venv.py on a real virtualenv, with small wheels and a git repository made here: no network."""

import base64
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ansible/roles/site_venv/files/pinned_venv.py"
GIT = "https://git.invalid/gitpkg.git"
SITE = "site_pkg @ git+https://git.invalid/site.git@"


def wheel(directory, name, version, requires=()):
    """The smallest wheel that pip installs: one module that holds its version."""
    info = f"{name}-{version}.dist-info"
    files = {f"{name}.py": f"VERSION = '{version}'\n", f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
             f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
                                 + "".join(f"Requires-Dist: {req}\n" for req in requires)}
    record = [f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b'=').decode()},{len(text)}"
              for path, text in files.items()]
    with zipfile.ZipFile(directory / f"{name}-{version}-py3-none-any.whl", "w") as out:
        for path, text in files.items():
            out.writestr(path, text)
        out.writestr(f"{info}/RECORD", "\n".join([*record, f"{info}/RECORD,,"]) + "\n")


# A build backend of its own (PEP 517, backend-path), as pip cannot fetch setuptools here: it zips up what `wheel` above would make.
BACKEND = '''import sys
from pathlib import Path
sys.path.insert(0, {tests!r})
from test_pinned_venv_wheel import wheel
def build_wheel(directory, config_settings=None, metadata_directory=None):
    wheel(Path(directory), {name!r}, "0.1.0")
    return {name!r} + "-0.1.0-py3-none-any.whl"
'''


class Venv:
    def __init__(self, root):
        self.root, self.list, self.python = root, root / "list.txt", root / "venv/bin/python"
        self.wheels = root / "wheels"
        self.wheels.mkdir()
        for version in ("1.0", "2.0"):
            wheel(self.wheels, "alpha", version)
            wheel(self.wheels, "beta", version, ["alpha"])
        self.env = {**os.environ, "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(self.wheels), "PIP_CACHE_DIR": str(root / "cache"),
                    "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.file://{root}/.insteadOf",
                    "GIT_CONFIG_VALUE_0": "https://git.invalid/"}
        subprocess.run([sys.executable, "-m", "venv", root / "venv"], check=True)
        (root / "helper").mkdir()
        source = Path(__file__).read_text()
        body = source[source.index("def wheel("):source.index("# A build backend")]
        (root / "helper/test_pinned_venv_wheel.py").write_text("import base64\nimport hashlib\nimport zipfile\n\n\n" + body)
        self.commits = [self.commit("gitpkg", "gitpkg"), self.commit("gitpkg", "gitpkg")]
        self.site = SITE + self.commit("site", "site_pkg")

    def git(self, repo, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", repo, *args], check=True,
                              stdout=subprocess.PIPE, text=True).stdout.strip()

    def commit(self, directory, name):
        """Another commit of a package whose version stays 0.1.0, as fpgas.online-poe's does."""
        repo = self.root / f"{directory}.git"
        if not repo.exists():
            repo.mkdir()
            self.git(repo, "init", "-q", "-b", "main")
            (repo / "backend.py").write_text(BACKEND.format(tests=str(self.root / "helper"), name=name))
            (repo / "pyproject.toml").write_text('[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n')
            self.git(repo, "add", ".")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "another")
        return self.git(repo, "rev-parse", "HEAD")

    def run(self, *lines, args=()):
        if lines:
            self.list.write_text("# a comment\n" + "\n".join(lines) + "\n")
        return subprocess.run([self.python, SCRIPT, "--list", self.list, "--site", self.site, *args], env=self.env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def good(self, *lines, args=()):
        """The run's own last word."""
        result = self.run(*lines, args=args)
        assert result.returncode == 0, result.stdout
        return result.stdout.splitlines()[-1]

    def pip(self, *args):
        return subprocess.run([self.python, "-m", "pip", *args], env=self.env, text=True, check=True, stdout=subprocess.PIPE).stdout

    def packages(self):
        return {line for line in self.pip("freeze", "--all").splitlines() if not line.startswith(("pip==", "site_pkg @"))}


@pytest.fixture
def venv(tmp_path):
    return Venv(tmp_path)


def git_line(commit):
    return f"gitpkg @ git+{GIT}@{commit}"


def test_the_first_run_installs_the_list_and_the_second_changes_nothing(venv):
    lines = ["alpha==1.0", "beta==2.0 ; python_version >= '3'", "beta==1.0 ; python_version < '3'", git_line(venv.commits[0])]
    assert venv.good(*lines) == "changed"
    assert venv.packages() == {"alpha==1.0", "beta==2.0", lines[-1]}
    assert venv.good() == "unchanged"


def test_only_what_differs_is_installed(venv):
    """Another version, another commit of the same version 0.1.0, and a package that the list does not have any more."""
    venv.good("alpha==1.0", "beta==1.0", git_line(venv.commits[0]))
    result = venv.run("alpha==2.0", git_line(venv.commits[1]))
    assert result.returncode == 0, result.stdout
    assert venv.packages() == {"alpha==2.0", git_line(venv.commits[1])}
    assert "Uninstalling site" not in result.stdout


@pytest.mark.parametrize("by_hand", [
    lambda venv: venv.pip("install", "alpha==2.0"),
    lambda venv: venv.pip("install", "--no-deps", venv.wheels / "alpha-1.0-py3-none-any.whl", "--force-reinstall"),
    lambda venv: venv.pip("uninstall", "-y", "alpha"),
    lambda venv: venv.pip("install", "beta==1.0"),
    lambda venv: next((venv.root / "venv/lib").glob("*/site-packages/alpha.py")).write_text("VERSION = 'mine'\n"),
    lambda venv: next((venv.root / "venv/lib").glob("*/site-packages/alpha.py")).unlink(),
], ids=["another version", "from a file", "removed", "one more", "file edited", "file deleted"])
def test_what_was_changed_by_hand_is_put_back(venv, by_hand):
    venv.good("alpha==1.0")
    by_hand(venv)
    assert venv.good() == "changed"
    assert venv.packages() == {"alpha==1.0"}
    assert venv.good() == "unchanged"


def rename_as_pip_does(packages):
    for path in (packages / "alpha.py", packages / "alpha-1.0.dist-info"):
        path.rename(path.with_name("~" + path.name[1:]))


@pytest.mark.parametrize("killed, word", [
    (lambda packages: shutil.copytree(packages / "alpha-1.0.dist-info", packages / "~lpha-1.0.dist-info"), "unchanged"),
    (rename_as_pip_does, "changed"),
    (lambda packages: (packages / "alpha-1.0.dist-info/RECORD").unlink(), "changed"),
    (lambda packages: (packages / "alpha-1.0.dist-info/METADATA").unlink(), "changed"),
], ids=["old one left", "new one not there yet", "new one without RECORD", "new one without METADATA"])
def test_what_a_killed_pip_left_is_cleared_away(venv, killed, word):
    venv.good("alpha==1.0")
    (packages,) = (venv.root / "venv/lib").glob("*/site-packages")
    killed(packages)
    assert venv.good() == word
    assert venv.packages() == {"alpha==1.0"}
    assert not list(packages.glob("~*"))
    assert venv.good() == "unchanged"


def test_an_override_takes_the_place_of_the_commit_in_the_list(venv):
    venv.good("alpha==1.0", git_line(venv.commits[0]))
    args = ("--override", git_line(venv.commits[1]))
    assert venv.good(args=args) == "changed"
    assert venv.packages() == {"alpha==1.0", git_line(venv.commits[1])}
    assert venv.good(args=args) == "unchanged"


@pytest.mark.parametrize("lines, why", [
    (["alpha"], "names neither one version nor one commit: alpha"),
    (["alpha>=1.0"], "names neither one version nor one commit"),
    (["alpha==1.*"], "names neither one version nor one commit"),
    ([f"gitpkg @ git+{GIT}@main"], "names neither one version nor one commit"),
    (["alpha==1.0", "alpha==2.0"], "alpha is in"),
    (["# nothing"], "names no package"),
    (["alpha==3.0"], "No matching distribution found for alpha==3.0"),
])
def test_a_list_that_cannot_be_installed_exactly_changes_nothing(venv, lines, why):
    venv.good("alpha==1.0")
    result = venv.run(*lines)
    assert result.returncode and why in result.stdout, result.stdout
    assert venv.packages() == {"alpha==1.0"}


def test_without_a_list_nothing_is_installed(venv):
    result = venv.run()
    assert result.returncode and "has no list of packages" in result.stdout
    assert venv.packages() == set()


def test_pip_check_stops_a_list_that_lacks_a_package(venv):
    result = venv.run("beta==1.0")
    assert result.returncode and "beta 1.0 requires alpha, which is not installed" in result.stdout


def test_nothing_is_compiled_and_the_package_without_a_wheel_is_named(venv):
    with tarfile.open(venv.wheels / "gamma-1.0.tar.gz", "w:gz") as out:
        out.add(SCRIPT, "gamma-1.0/setup.py")
    result = venv.run("gamma==1.0")
    assert result.returncode and "No matching distribution found for gamma==1.0" in result.stdout, result.stdout
    assert venv.packages() == set()


def test_what_is_installed_is_read_again_after_the_install(venv):
    """A wheel whose own record does not fit its files: pip installs it and is content."""
    path = venv.wheels / "alpha-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path) as old:
        files = {name: old.read(name) for name in old.namelist()}
    files["alpha.py"] = b"VERSION = 'other'\n"
    with zipfile.ZipFile(path, "w") as new:
        for name, content in files.items():
            new.writestr(name, content)
    result = venv.run("alpha==1.0")
    assert result.returncode and "not what the list says, after the install" in result.stdout, result.stdout
