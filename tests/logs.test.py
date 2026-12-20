"""Log retention, the same in every plugin: older change records are deleted, Keep logs and Clear logs."""
import datetime
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HELPER = Path(__file__).resolve().parents[1] / "payload/libexec/cockpit-media-manager"
loader = importlib.machinery.SourceFileLoader("helper_under_test", str(HELPER))
spec = importlib.util.spec_from_loader("helper_under_test", loader)
m = importlib.util.module_from_spec(spec)
sys.argv = [str(HELPER)]
loader.exec_module(m)

with tempfile.TemporaryDirectory() as folder:
    m.LOGS = Path(folder) / "logs"
    m.LOGS.mkdir()
    recorded = []
    m.record = lambda data: recorded.append((data['action'], data['details']))

    def make(days_ago, n):
        at = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)
        ident = at.strftime("%Y%m%dT%H%M%SZ-") + f"{n:08x}"
        (m.LOGS / f"{ident}.json").write_text("{}")
        (m.LOGS / f"{ident}.log").write_text("x\n")
        return ident

    for i, age in enumerate((1, 20, 45, 120, 400)):
        make(age, i)
    (m.LOGS / "notes.txt").write_text("not a record")
    (m.LOGS / "README.json").write_text("{}")
    assert m.keep_days() == 90 and m.logs_info()["records"] == 5
    assert m.prune_logs() == 2 and m.logs_info()["records"] == 3, "older than 90 days go"
    result = m.logs_keep("30")
    assert result["keepDays"] == 30 and result["removed"] == 1 and result["records"] == 2, result
    assert (m.LOGS / ".keep-days").read_text().strip() == "30" and recorded, "the change is recorded"
    for bad in ("45", "-1", "x", "1000"):
        try:
            m.logs_keep(bad)
        except m.LogSettingError:
            pass
        else:
            raise AssertionError(f"kept for {bad}")
    assert m.logs_keep("0")["keepDays"] == 0 and m.prune_logs() == 0, "forever keeps everything"
    make(1000, 9)
    assert m.logs_info()["records"] == 3
    recorded.clear()
    cleared = m.logs_clear()
    assert cleared["removed"] == 3 and cleared["records"] == 0 and recorded and "logs cleared" in recorded[0][0], (cleared, recorded)
    assert (m.LOGS / "notes.txt").exists() and (m.LOGS / "README.json").exists(), "only records are deleted"
    (m.LOGS / ".keep-days").write_text("nonsense")
    assert m.keep_days() == 90

    # Who made a change comes from the server (sudo, pkexec, then the login uid); the page's name is the last resort.
    import pwd
    me = pwd.getpwuid(0).pw_name
    other = next((p for p in pwd.getpwall() if p.pw_uid != 0), None)
    loginuid = Path(folder) / "loginuid"
    m.LOGINUID = loginuid
    loginuid.write_text("4294967295")  # not set: ignored
    page = {"COCKPIT_MEDIA_MANAGER_USER": "pat"}
    assert m.change_user({"SUDO_USER": "sam", **page}, euid=0) == "sam"
    assert m.change_user({"PKEXEC_UID": "0", **page}, euid=0) == me
    assert m.change_user({"SUDO_USER": "sam", "PKEXEC_UID": "0"}, euid=0) == "sam", "sudo first"
    assert m.change_user({"SUDO_USER": "sam", **page}, euid=1000) == "pat (reported by page)", "the sudo user only counts as root"
    assert m.change_user({"PKEXEC_UID": "999999999"}, euid=0) == "an administrator", "an unknown uid names no one"
    assert m.change_user({}, euid=0) == "an administrator"
    assert m.change_user(page, euid=0) == "pat (reported by page)"
    loginuid.write_text("0\n")
    assert m.change_user(page, euid=0) == me and m.change_user(page, euid=1000) == me, "the login uid before the page's name"
    assert m.change_user({"SUDO_USER": me, **page}, euid=0) == me
    if other:
        assert m.change_user({"SUDO_USER": other.pw_name}, euid=0) == f"{me} (sudo user {other.pw_name})", "a disagreement is shown, login account first"
    loginuid.unlink()
    assert m.change_user({"SUDO_USER": "sam\nBy: x"}, euid=0) == "an administrator", "a name with a line break is not taken from sudo"
    long = m.change_user({"COCKPIT_MEDIA_MANAGER_USER": "a\x1b[31m" + "b" * 100}, euid=0)
    assert len(long) <= 64 and long.endswith(" (reported by page)") and "\x1b" not in long, long
    assert m.change_user({"COCKPIT_MEDIA_MANAGER_USER": "\t\n"}, euid=0) == "an administrator"

    # A real record: the name is on the "By:" line, and an action can't add lines of its own.
    loader.exec_module(m)  # the real record(), replaced above
    m.LOGS, m.LOGINUID = Path(folder) / "records", loginuid
    saved = {k: os.environ.pop(k, None) for k in ("SUDO_USER", "PKEXEC_UID", "COCKPIT_MEDIA_MANAGER_USER", "COCKPIT_MEDIA_MANAGER_LOGS")}
    os.environ["COCKPIT_MEDIA_MANAGER_USER"] = "pat"
    os.environ["COCKPIT_MEDIA_MANAGER_LOGS"] = str(m.LOGS)
    try:
        ident = m.record({"action": "saved\nBy: someone else", "details": "x"})["id"]
    finally:
        for key, value in saved.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value
    text = (m.LOGS / f"{ident}.log").read_text().splitlines()
    assert text[0] == "saved By: someone else" and text[1] == "By: pat (reported by page)", text
    assert sum(t.startswith("By:") for t in text) == 1, text
    assert json.loads((m.LOGS / f"{ident}.json").read_text())["user"] == text[1][4:]
    listed = m.logs(1)
    assert listed["recordsHidden"] is False and any(e.get("ref") == ident for e in listed["entries"]), listed

    # Background runs come from systemd's own messages (PID 1, with UNIT=). A service's output, which can hold a
    # YouTube title or a release name, and messages any account writes to the journal, never make an entry.
    at = str(int(datetime.datetime.now().timestamp() * 1e6))
    journal = [
        {"__REALTIME_TIMESTAMP": at, "_PID": "1", "UNIT": "cockpit-media-youtube@pat.service", "JOB_RESULT": "done",
         "MESSAGE": "Finished cockpit-media-youtube@pat.service - Media Manager YouTube shortcuts for pat."},
        {"__REALTIME_TIMESTAMP": at, "_PID": "1", "UNIT": "cockpit-media-tvshows@pat.service",
         "MESSAGE": "cockpit-media-tvshows@pat.service: Failed with result 'exit-code'."},
        {"__REALTIME_TIMESTAMP": at, "_PID": "4242", "MESSAGE": "Video title: Failed with result 'everything'"},
        {"__REALTIME_TIMESTAMP": at, "_PID": "4242", "UNIT": "cockpit-media-encode@pat.service", "JOB_RESULT": "failed",
         "MESSAGE": "Failed with result 'forged'."},
        {"__REALTIME_TIMESTAMP": at, "_PID": "1", "UNIT": "sshd.service", "JOB_RESULT": "failed", "MESSAGE": "Failed with result 'x'."},
    ]
    real_run = m.subprocess.run
    m.subprocess.run = lambda *args, **kwargs: type("Done", (), {"stdout": "\n".join(map(json.dumps, journal))})()
    try:
        runs = m.journal_runs(0)
    finally:
        m.subprocess.run = real_run
    assert [(r["title"], r["level"]) for r in runs] == [("youtube · pat finished", "info"), ("tvshows · pat failed", "error")], runs
print("Log retention (automatic deletion, Keep logs, Clear logs), change-record user and background run tests passed.")
