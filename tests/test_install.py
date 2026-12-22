#!/usr/bin/python3
"""Install tests inside a temporary folder: the real update helper and install.sh run
against a release built from this repository. Nothing outside the folder is changed,
nothing is downloaded and no service is started."""
import importlib.machinery
import importlib.util
import json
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
        # The archive is read once: replacing the file after its checksum passed changes nothing installed.
        swapped = tmp / "swapped"
        shutil.copytree(dist, swapped)
        racer = load_helper(tmp / "swap-base")
        real_read = racer.read_archive

        def read_then_swap(path):
            data = real_read(path)
            path.write_bytes(b"not the release that was checked")
            return data
        racer.read_archive = read_then_swap
        assert racer.main(["install-local", str(swapped)]) == {"installed": version}
        assert (tmp / "swap-base/current/libexec/cockpit-media-manager").is_file()
        racer.read_archive = real_read
        try:  # the replaced file itself is refused
            racer.verify_archive(swapped / "cockpit-media-manager.tar.gz", (swapped / "SHA256SUMS").read_text())
            raise AssertionError("verified a replaced archive")
        except ValueError as error:
            assert "SHA-256" in str(error)
        tampered = tmp / "tampered"
        shutil.copytree(dist, tampered)
        (tampered / "SHA256SUMS").write_text("0" * 64 + "  cockpit-media-manager.tar.gz\n")
        try:
            load_helper(tmp / "other-base").main(["install-local", str(tampered)])
            raise AssertionError("installed an archive that failed its checksum")
        except ValueError as error:
            assert "SHA-256" in str(error)

        # list and rollback: kept releases, the newest older one by default, or a named one, with the same checks.
        base = tmp / "helper-base"
        releases = base / "releases"
        older, oldest, broken = "0.0.2", "0.0.1", "0.0.3"
        for name in (older, oldest, broken):
            shutil.copytree(releases / version, releases / name, symlinks=True)
            (releases / name / "VERSION").write_text(f"{name}\n")
        (releases / broken / "libexec/cockpit-disk-usage").unlink()
        (releases / "not-a-release").mkdir()
        listed = helper.main(["list"])
        assert listed["current"] == version and [r["version"] for r in listed["releases"]] == [version, broken, older, oldest], listed
        assert [r["current"] for r in listed["releases"]] == [True, False, False, False]

        def refused(args, text):
            before = os.readlink(base / "current")
            try:
                helper.main(args)
            except ValueError as error:
                assert text in str(error), (args, str(error))
            else:
                raise AssertionError(f"{args} was not refused")
            assert os.readlink(base / "current") == before, "a refused rollback leaves the pointer alone"

        refused(["rollback"], "can't be used")  # the newest older release is incomplete: refused, not skipped
        shutil.rmtree(releases / broken)
        assert helper.main(["rollback"]) == {"installed": older, "previous": version}
        assert os.readlink(base / "current") == f"releases/{older}" and (base / "current/VERSION").read_text().strip() == older
        assert not list(base.glob(".swap-*")), "the swap folder is cleaned up"
        assert helper.main(["status"]) == {"installed": older}
        assert helper.main(["rollback"]) == {"installed": oldest, "previous": older}
        refused(["rollback"], "No release older than")
        refused(["rollback", oldest], "already the current release")
        refused(["rollback", "9.9.9"], "is not kept")
        refused(["rollback", "../x"], "Invalid release version")
        (releases / "9.9.8").symlink_to(releases / version)
        refused(["rollback", "9.9.8"], "is not kept")
        (releases / older / "VERSION").write_text("0.0.9\n")
        refused(["rollback", older], "does not match")
        (releases / older / "VERSION").write_text(f"{older}\n")
        (releases / older).chmod(0o777)
        refused(["rollback", older], "can be changed by others")
        (releases / older).chmod(0o755)
        try:
            helper.main(["install-local", str(dist)])
            raise AssertionError("installed over a kept release")
        except ValueError as error:
            assert f"rollback {version}" in str(error), "a kept newer release is switched to, not unpacked again"
        assert helper.main(["rollback", version]) == {"installed": version, "previous": oldest}, "a named release can be newer"
        with (base / "update.lock").open("a") as lock:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
            refused(["rollback", older], "Another install or rollback is running")
        os.geteuid = lambda: 1000
        refused(["rollback", older], "needs root")
        assert helper.main(["list"])["current"] == version, "anyone can list"
        os.geteuid = lambda: 0
        try:
            load_helper(tmp / "empty-base").main(["rollback"])
            raise AssertionError("rolled back with nothing installed")
        except ValueError as error:
            assert "nothing to roll back" in str(error)
        assert load_helper(tmp / "empty-base").main(["list"]) == {"current": None, "releases": []}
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
if sys.argv[1:2] == ["install-local"]:  # where install.sh points the helper, and what that folder holds
    folder = Path(sys.argv[2])
    with open({str(tmp / "helper-calls")!r}, "a") as log:
        log.write(json.dumps([str(folder), oct(folder.stat().st_mode & 0o777), sorted(os.listdir(folder))]) + "\\n")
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
    # The release files are checked and installed from a private copy, not from the --from folder,
    # which may belong to another account; the copy is removed afterwards.
    copy, mode, names = json.loads((tmp / "helper-calls").read_text().splitlines()[-1])
    assert Path(copy) != dist and mode == "0o700" and not Path(copy).exists(), (copy, mode)
    assert names == sorted(["SHA256SUMS", "cockpit-media-manager-update", "cockpit-media-manager-update.sha256",
                            "cockpit-media-manager.tar.gz"]), names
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
    assert not list(units.glob("cockpit-media-youtube@*")), "YouTube shortcuts were removed in 2.15.0"
    assert "tvshows.py scheduled" in (units / "cockpit-media-tvshows@.service").read_text()
    assert "OnCalendar=hourly" in (units / "cockpit-media-tvshows@.timer").read_text()
    log = (test_root / "systemctl.log").read_text()
    assert "enable --now cockpit-media-encode@alice.service cockpit-media-audio@alice.service cockpit-media-tvshows@alice.timer cockpit-media-health@alice.timer cockpit-media-alerts@alice.timer" in log
    health, alerts = ((units / f"cockpit-media-{name}@.service").read_text() for name in ("health", "alerts"))
    assert "User=%i" in health and "health.py scheduled" in health and "IOSchedulingClass=idle" in health
    assert "User=" not in alerts and "python3 -I " in alerts and "alerts.py send %i" in alerts, "only its sending half runs as root"
    assert "is installed" in result.stdout
    for unit in ("cockpit-media-encode@alice.service", "cockpit-media-audio@alice.service",
                 "cockpit-media-tvshows@alice.timer", "cockpit-media-health@alice.timer", "cockpit-media-alerts@alice.timer"):
        assert unit in result.stdout, f"the install message names {unit}"

    # The retired helpers stay in the layout as stubs that say where their work went.
    for name in ("cockpit-disk-usage", "cockpit-disk-usage-encoder.py"):
        stub = subprocess.run([sys.executable, str(libexec / name), "100", "size", "/"], capture_output=True, text=True)
        assert stub.returncode == 2 and "retired" in stub.stderr and "Encode" in stub.stderr and not stub.stdout, (name, stub)

    # --status: read-only, no sudo, each unit's state from systemctl (a stand-in here) and whether its file is installed.
    fake_bin = tmp / "bin"
    fake_bin.mkdir()
    (fake_bin / "systemctl").write_text("""#!/bin/sh
case "$1 $2" in
    "is-enabled cockpit-media-audio@alice.service") echo disabled; exit 1 ;;
    is-enabled*) echo enabled ;;
    "is-active cockpit-media-audio@alice.service") echo inactive; exit 3 ;;
    is-active*) echo active ;;
    show*) echo success ;;
esac
""")
    (fake_bin / "systemctl").chmod(0o755)
    status_env = {**env, "PATH": f"{fake_bin}:{os.environ['PATH']}"}
    status = lambda *args: subprocess.run(["sh", str(root / "install.sh"), "--status", *args], env=status_env,  # noqa: E731
                                          capture_output=True, text=True)
    result = status("--user", "alice")
    assert result.returncode == 3 and f"Media Manager {version} is installed" in result.stdout, result.stdout + result.stderr
    lines = {line.split()[0]: line.split()[1:] for line in result.stdout.splitlines() if line.startswith("  cockpit-media-")}
    assert lines["cockpit-media-encode@alice.service"] == ["enabled", "active"], lines
    assert lines["cockpit-media-audio@alice.service"] == ["disabled", "inactive"], lines
    assert lines["cockpit-media-tvshows@alice.timer"] == ["enabled", "active", "last", "run:", "success"] and "1 of the five" in result.stdout, lines
    result = status("--user", "bob")
    assert result.returncode == 0 and "All five are enabled and active" in result.stdout, result.stdout
    assert status("--user", "root").returncode != 0 and status("--user", "../x").returncode != 0
    assert run("--status", "--uninstall", "--user", "alice").returncode != 0
    assert "systemctl is-" not in (test_root / "systemctl.log").read_text(), "--status changes nothing"

    # YouTube shortcuts are gone: the retired helper does nothing for a leftover timer and refuses anything else.
    stub = [sys.executable, str(libexec / "cockpit-youtube/youtube.py")]
    assert subprocess.run([*stub, "scheduled"], capture_output=True).returncode == 0
    assert subprocess.run([*stub, "list"], capture_output=True, text=True).returncode == 2
    # Updating from a release that had it stops every user's timer and removes the unit files.
    wants = units / "timers.target.wants"
    wants.mkdir()
    for suffix in ("service", "timer"):
        (units / f"cockpit-media-youtube@.{suffix}").write_text("[Unit]\n")
    for name in ("alice", "bob"):
        (wants / f"cockpit-media-youtube@{name}.timer").symlink_to(units / "cockpit-media-youtube@.timer")
    result = run("--user", "alice", "--from", str(dist), "--no-deps")
    assert result.returncode == 0 and "Stopped the YouTube shortcuts timer" in result.stdout, result.stdout + result.stderr
    assert "systemctl disable --now cockpit-media-youtube@alice.timer cockpit-media-youtube@bob.timer" in (test_root / "systemctl.log").read_text()
    assert not list(units.glob("cockpit-media-youtube@*"))
    for path in wants.iterdir():  # systemctl, a stand-in here, removes these
        path.unlink()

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

    result = run("--user", "alice", "--from", str(dist), "--no-deps", "--no-services")
    assert result.returncode == 0 and "were not installed or changed (--no-services)" in result.stdout, result.stdout

    # Uninstall removes links and workers but keeps releases, settings and hand-installed files. Units another
    # install enabled for a different user are stopped too.
    (wants / "cockpit-media-tvshows@bob.timer").symlink_to(units / "cockpit-media-tvshows@.timer")
    (wants / "cockpit-media-other@bob.timer").symlink_to(units / "cockpit-media-tvshows@.timer")
    result = run("--uninstall", "--user", "alice")
    assert result.returncode == 0, result.stderr
    assert not (cockpit / "cockpit-media-manager").exists() and not (cockpit / "disk-usage").exists() and not (units / "cockpit-media-encode@.service").exists()
    assert not any((libexec / name).is_symlink() for name in os.listdir(libexec))
    assert (libexec / "qbittorrent-cockpit.before-media-manager").exists()
    assert (base / "current/VERSION").exists()
    disabled = (test_root / "systemctl.log").read_text().splitlines()
    assert ("systemctl disable --now cockpit-media-encode@alice.service cockpit-media-audio@alice.service "
            "cockpit-media-tvshows@alice.timer cockpit-media-health@alice.timer cockpit-media-alerts@alice.timer cockpit-media-tvshows@bob.timer") in disabled, disabled
    assert "cockpit-media-other@bob.timer" not in "\n".join(disabled), "only Media Manager's units are touched"
    assert "Stopped and disabled:" in result.stdout and "File Health and alerts units" in result.stdout, result.stdout
print("Offline install, checksum refusal, list and rollback, retired stubs, installer links, worker units, --status, rerun and uninstall tests passed.")
