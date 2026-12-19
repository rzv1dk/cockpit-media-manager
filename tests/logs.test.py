"""Log retention, the same in every plugin: older change records are deleted, Keep logs and Clear logs."""
import datetime
import importlib.machinery
import importlib.util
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
print("Log retention: automatic deletion of old records, Keep logs, Clear logs tests passed.")
