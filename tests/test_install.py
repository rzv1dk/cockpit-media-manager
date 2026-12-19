#!/usr/bin/python3
"""Install tests inside a temporary folder: the real update helper and install.sh run
against a release built from this repository. Nothing outside the folder is changed,
nothing is downloaded and no service is started."""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True


def load_helper(base):
    loader = importlib.machinery.SourceFileLoader("updater", str(root / "cockpit-media-manager-update"))
    spec = importlib.util.spec_from_loader("updater", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    module.BASE = base
    return module


with tempfile.TemporaryDirectory() as folder:
    tmp = Path(folder)
    dist = tmp / "dist"
    subprocess.run(["sh", str(root / "package-release"), str(dist)], check=True, capture_output=True)
    version = (root / "payload/VERSION").read_text().strip()
    assert len((dist / "SHA256SUMS").read_text().splitlines()) == 1, "installed v1.0.0 helpers need a one-line SHA256SUMS"

    # The helper's offline install applies the same checks as a download.
    real_euid = os.geteuid
    os.geteuid = lambda: 0
    try:
        helper = load_helper(tmp / "helper-base")
        assert helper.main(["install-local", str(dist)]) == {"installed": version}
        assert (tmp / "helper-base/current/VERSION").read_text().strip() == version
        try:
            helper.main(["install-local", str(dist)])
            raise AssertionError("reinstalled the same version")
        except ValueError as error:
            assert "already equal or newer" in str(error)
        tampered = tmp / "tampered"
        shutil.copytree(dist, tampered)
        (tampered / "SHA256SUMS").write_text("0" * 64 + "  cockpit-media-manager.tar.gz\n")
        try:
            load_helper(tmp / "other-base").main(["install-local", str(tampered)])
            raise AssertionError("installed an archive that failed its checksum")
        except ValueError as error:
            assert "SHA-256" in str(error)
    finally:
        os.geteuid = real_euid

    # install.sh, with every system path under a test root and a helper that installs there.
    test_root = tmp / "root"
    wrapper = tmp / "helper"
    wrapper.write_text(f"""#!/usr/bin/python3
import importlib.machinery, importlib.util, json, os, sys
from pathlib import Path
loader = importlib.machinery.SourceFileLoader("u", {str(root / "cockpit-media-manager-update")!r})
spec = importlib.util.spec_from_loader("u", loader); u = importlib.util.module_from_spec(spec); loader.exec_module(u)
u.BASE = Path({str(test_root / "opt/cockpit-media-manager")!r}); os.geteuid = lambda: 0
try:
    print(json.dumps(u.main(sys.argv[1:])))
except ValueError as error:
    sys.exit(str(error))
""")
    wrapper.chmod(0o755)
    env = {**os.environ, "MM_TEST_ROOT": str(test_root), "MM_TEST_HELPER": str(wrapper)}
    run = lambda *args: subprocess.run(["sh", str(root / "install.sh"), *args], env=env,  # noqa: E731
                                       capture_output=True, text=True)
    libexec = test_root / "usr/local/libexec"
    libexec.mkdir(parents=True)
    (libexec / "qbittorrent-cockpit").write_text("an older, hand-installed helper\n")

    result = run("--from", str(dist))
    assert result.returncode != 0 and "--user" in result.stderr, "workers must not default to root"
    result = run("--user", "alice", "--from", str(dist), "--no-deps")
    assert result.returncode == 0, result.stderr
    base = test_root / "opt/cockpit-media-manager"
    cockpit = test_root / "usr/local/share/cockpit"
    assert os.readlink(cockpit / "cockpit-media-manager") == str(base / "current/cockpit-media-manager")
    assert os.readlink(cockpit / "disk-usage") == str(base / "current/disk-usage"), "the old address still answers, to send old links on"
    assert "cockpit-media-manager" in (base / "current/disk-usage/redirect.js").read_text()
    assert os.readlink(cockpit / "cockpit-plugins") == str(base / "current/cockpit-plugins")
    for name in os.listdir(base / "current/libexec"):
        assert os.readlink(libexec / name) == str(base / f"current/libexec/{name}"), name
    assert (libexec / "qbittorrent-cockpit.before-media-manager").read_text() == "an older, hand-installed helper\n"
    assert (test_root / "usr/local/sbin/cockpit-media-manager-update").stat().st_mode & 0o777 == 0o755
    units = test_root / "etc/systemd/system"
    encode = (units / "cockpit-media-encode@.service").read_text()
    assert "User=%i" in encode and "queue.py worker" in encode and "NoNewPrivileges=yes" in encode
    assert "audio-languages.py --worker" in (units / "cockpit-media-audio@.service").read_text()
    assert "OnCalendar=hourly" in (units / "cockpit-media-youtube@.timer").read_text()
    assert "tvshows.py scheduled" in (units / "cockpit-media-tvshows@.service").read_text()
    assert "OnCalendar=hourly" in (units / "cockpit-media-tvshows@.timer").read_text()
    log = (test_root / "systemctl.log").read_text()
    assert "enable --now cockpit-media-encode@alice.service cockpit-media-audio@alice.service cockpit-media-youtube@alice.timer cockpit-media-tvshows@alice.timer" in log
    assert "is installed" in result.stdout

    # Running it again is safe, and a tampered helper is refused before anything changes.
    result = run("--user", "alice", "--from", str(dist), "--no-deps")
    assert result.returncode == 0 and "already installed" in result.stdout, result.stdout + result.stderr
    bad = tmp / "bad"
    shutil.copytree(dist, bad)
    (bad / "cockpit-media-manager-update").write_text("#!/bin/sh\necho tampered\n")
    result = run("--user", "alice", "--from", str(bad), "--no-deps")
    assert result.returncode != 0 and "does not match its checksum" in result.stderr
    assert "tampered" not in (test_root / "usr/local/sbin/cockpit-media-manager-update").read_text()
    for bad_user in ("root", "../x", "Alice Smith"):
        assert run("--user", bad_user, "--from", str(dist), "--no-deps").returncode != 0, bad_user

    # Uninstall removes links and workers but keeps releases, settings and hand-installed files.
    result = run("--uninstall", "--user", "alice")
    assert result.returncode == 0, result.stderr
    assert not (cockpit / "cockpit-media-manager").exists() and not (cockpit / "disk-usage").exists() and not (units / "cockpit-media-encode@.service").exists()
    assert not any((libexec / name).is_symlink() for name in os.listdir(libexec))
    assert (libexec / "qbittorrent-cockpit.before-media-manager").exists()
    assert (base / "current/VERSION").exists()
    assert "disable --now cockpit-media-encode@alice.service" in (test_root / "systemctl.log").read_text()
print("Offline install, checksum refusal, installer links, worker units, rerun and uninstall tests passed.")
