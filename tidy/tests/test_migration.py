import json
import sqlite3

from tidy import legacy, store


def test_import_once(home, put, tidy):
    old = legacy.root()
    src = put(home / "Downloads/x.pdf")
    dst = home / "Work/甲｜A/资料"
    put(old / "decisions.tsv", f"2026-01-01\t{src}\t{dst / src.name}\tmanual\n")
    with sqlite3.connect(old / "state.db") as db:
        db.execute("CREATE TABLE queue(id INTEGER PRIMARY KEY, kind, title, data, status)")
        for kind, data in [("place", dict(src=str(src), dst=str(dst))),
                           ("rule-split", dict(contains="abc", folder=str(dst), support=4))]:
            db.execute("INSERT INTO queue(kind,title,data,status) VALUES(?,?,?,'open')", (kind, kind, json.dumps(data)))
    tidy("ask", "--import-legacy", "-n")
    assert not store.asks()
    for _ in range(2):
        tidy("ask", "--import-legacy", "-y")
    assert len(store.asks()) == 2 and src.exists()
    assert len(store.rows("SELECT * FROM decision")) == 1


def test_old_undo(home, put, tidy):
    old = legacy.root()
    src = home / "Downloads/old"
    dst = put(home / "Downloads/new")
    log = put(old / "log.tsv", f"move\t{src}\t{dst}\n")
    put(old / "runs.tsv", f"2026-01-01\t归位\t{log}\n2026-01-01\t缺失\t{old / 'missing.tsv'}\n")
    rows = json.loads(tidy("history", "--legacy", "--json"))
    assert rows[0]["状态"] == "缺少日志"
    key = rows[1]["编号"]
    tidy("undo", "--legacy", key, "-n")
    assert dst.exists()
    put(src)
    tidy("undo", "--legacy", key, "-y", code=2)
    src.rename(src.with_name("taken"))
    tidy("undo", "--legacy", key, "-y")
    assert src.exists() and not dst.exists() and log.exists()


def test_scheduled_failure_continues(home, put, tidy, monkeypatch):
    from tidy import jobs

    for tool in ("kb", "device"):
        put(home / ".local/bin" / tool)
    seen = []

    def invoke(cmd, **kwargs):
        seen.append(cmd)
        return type("Result", (), {"returncode": int(len(seen) == 1), "stdout": "", "stderr": ""})

    monkeypatch.setattr(jobs.subprocess, "run", invoke)
    monkeypatch.setattr(jobs.external, "notify", lambda msg: None)
    tidy("daily", "--scheduled", code=2)
    assert not seen
    tidy("daily", "--scheduled", "-y", code=1)
    assert len(seen) == 3 and seen[-1][-1] == "daily" and seen[-1][0].endswith("/kb")


def test_weekly_checks_pass_explicit_roots(home, put, tidy, monkeypatch):
    from tidy import jobs, health

    for name in ("vault", "project", "device", "reimb", "kb"):
        put(home / ".local/bin" / name)
    calls = []

    def invoke(cmd, **kwargs):
        calls.append(cmd)
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})

    monkeypatch.setattr(jobs.subprocess, "run", invoke)
    monkeypatch.setattr(jobs.external, "notify", lambda msg: None)
    monkeypatch.setattr(health, "measure", lambda n: health.Health())
    tidy("weekly", "--scheduled")
    vault = next(cmd for cmd in calls if cmd[0].endswith("/vault"))
    assert set(vault[2:]) == {str(home / f) for f in ("Work", "Desktop", "Documents", "Downloads")}
    assert all("-y" not in cmd for cmd in calls)
    assert len(calls) == 7


def test_scheduled_log_says_why(home, put, tidy, monkeypatch):
    from tidy import jobs

    put(home / ".local/bin/device")
    put(home / ".local/bin/kb")

    def invoke(cmd, **kwargs):
        if cmd[0].endswith("/kb"):
            raise jobs.subprocess.TimeoutExpired(cmd, 1800)
        err = "".join(f"第 {n} 行\n" for n in range(8)) + f"打不开 {home}/Work/x.xlsx\n" if cmd[0].endswith("/device") else ""
        return type("Result", (), {"returncode": int(bool(err)), "stdout": "", "stderr": err})

    monkeypatch.setattr(jobs.subprocess, "run", invoke)
    monkeypatch.setattr(jobs.external, "notify", lambda msg: None)
    out = tidy("daily", "--scheduled", "-y", code=1)
    assert "tidy daily 退出码 0" in out and "device daily 退出码 1" in out
    assert "  打不开 ~/Work/x.xlsx" in out and "第 3 行" not in out and "第 4 行" in out
    assert "kb daily 退出码 2\n  超过 30 分钟" in out


def test_scheduled_log_says_when_off(home, put, tidy, monkeypatch):
    from tidy import jobs

    monkeypatch.setattr(jobs.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该运行")))
    out = tidy("daily", "--scheduled", code=2)
    assert "要加 -y" in out
    put(home / ".config/tidy-cli/config.toml", '[jobs]\nowner = "desk"\n')
    out = tidy("weekly", "--scheduled")
    assert 'owner = "desk"' in out and "~/.config/tidy-cli/config.toml" in out
