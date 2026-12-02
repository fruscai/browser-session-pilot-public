"""Check source-only handoff and launch the exported worker's test entry points."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent
BUNDLE = ROOT / "fusion-owned-guest-bundle.py"
SOURCES = runpy.run_path(str(BUNDLE))["GUEST_FILES"]


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
        text=True, timeout=8, stderr=subprocess.PIPE,
    ).strip()


def test_bundle():
    with TemporaryDirectory(prefix="owned-guest-bundle-test-") as work:
        root = Path(work).resolve()
        repo, output, extracted = (root / kind for kind in ("repo", "output", "extracted"))
        for directory in (repo, output, extracted):
            directory.mkdir(mode=0o700)
        for name in (*SOURCES, BUNDLE.name):
            shutil.copyfile(ROOT / name, repo / name)
        git(repo, "init", "--quiet", "--template=", "--object-format=sha1")
        git(repo, "add", "--", *SOURCES, BUNDLE.name)
        git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--quiet", "-m", "Worker fixture")
        commit = git(repo, "rev-parse", "HEAD")
        (repo / "gui-guest.py").write_text("# synthetic unreviewed local edit\n")
        (repo / "synthetic-private-settings.json").write_text('{"fixture":"do not export"}')

        def export(path, *, selected=commit, code=0):
            result = subprocess.run([sys.executable, "-B", str(repo / BUNDLE.name),
                                     "--commit", selected, "--output", str(path)],
                                    capture_output=True, text=True, timeout=8)
            assert result.returncode == code, result.stderr
            return json.loads(result.stdout) if code == 0 else None

        first, second = output / "first.tar.gz", output / "second.tar.gz"
        report = export(first)
        assert report == export(second)
        raw = first.read_bytes()
        assert raw == second.read_bytes()
        assert report == {"commit": commit, "sha256": hashlib.sha256(raw).hexdigest(), "source_files": len(SOURCES)}
        assert first.stat().st_mode & 0o077 == 0
        export(first, code=1)
        export(output / "symbolic-revision.tar.gz", selected="HEAD", code=1)
        assert first.read_bytes() == raw and sorted(output.iterdir()) == [first, second]
        with tarfile.open(first, "r:gz") as archive:
            names = sorted((*SOURCES, "SOURCE_COMMIT", "SHA256SUMS"))
            assert archive.getnames() == names
            assert all(member.isfile() and member.mode == 0o600 for member in archive.getmembers())
            archive.extractall(extracted, filter="data")
        for name in SOURCES:
            assert (extracted / name).read_bytes() == (ROOT / name).read_bytes()
        assert (extracted / "SOURCE_COMMIT").read_text().strip() == commit
        subprocess.run(["sha256sum", "--check", "--strict", "--status", "SHA256SUMS"],
                       cwd=extracted, check=True, timeout=3)
        print("PASS: the deterministic source archive contains only seven reviewed worker files and its digest manifest")

        for name in ("fusion-owned-guest-self-test.py", "native-input-self-test.py"):
            shutil.copyfile(ROOT / name, extracted / name)
        for command in (
            [sys.executable, "-B", "fusion-owned-guest-self-test.py"],
            [sys.executable, "-B", "-c", 'import runpy; runpy.run_path("native-input-self-test.py")["test_fresh_api_save"]()'],
        ):
            subprocess.run(command, check=True, cwd=extracted, timeout=15)
        print("PASS: the extracted worker preflight and owned fallback/readback fixtures have no checkout dependency")

        (repo / "social-fixture.py").unlink()
        (repo / "social-fixture.py").symlink_to("synthetic-private-settings.json")
        git(repo, "add", "--", "social-fixture.py")
        git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--quiet", "-m", "Fixture alias")
        export(output / "alias.tar.gz", selected=git(repo, "rev-parse", "HEAD"), code=1)
        assert sorted(output.iterdir()) == [first, second]
        print("PASS: an incomplete or aliased dependency cannot be selected as guest source")


if __name__ == "__main__":
    test_bundle()
