"""几个进程同时用同一个映像：真的 hdiutil。"""
import seam
from conftest import in_vault


def finish(ps):
    out = [(*p.communicate(timeout=50), p.returncode) for p in ps]
    assert seam.TOKEN not in str(out)
    return out


def test_same_name_has_one_winner(vault, home):
    files = [home / f"{n}.txt" for n in range(4)]
    for f in files:
        f.write_text(f.name)
    got = finish([seam.child(home, "add", f, "同名", "--trash", "-y") for f in files])
    won = [f for f, r in zip(files, got) if r[2] == 0]
    assert len(won) == 1, got
    assert in_vault(vault) == {"同名": won[0].name.encode()}
    assert all(f.exists() for f in files if f not in won) and not won[0].exists()
    assert all("正在使用" in r[1] or "没有覆盖" in r[1] for r in got if r[2])


def test_open_session_shared_by_several_writers(vault, opened, home):
    files = [home / f"{n}.txt" for n in range(4)]
    for f in files:
        f.write_text(f.name)
    got = finish([seam.child(home, "add", f, "同名", "-y") for f in files])
    assert sum(r[2] == 0 for r in got) == 1 and (opened / "同名").read_text() in {f.name for f in files}


def test_retry_after_failure(vault, home, secret, run):
    (home / "占").write_text("x")
    run("add", home / "占", "资料", "-y")
    run("add", secret, "资料", "--trash", "-y", code=2)
    run("add", secret, "资料2", "--trash", "-y")
    assert not secret.exists() and "资料2/a.txt" in in_vault(vault)
