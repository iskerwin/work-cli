"""单文件归档和查重。"""
import json
import os

import pytest
from conftest import tree

from tidy import dupes


def test_preview_run_json(home, put, tidy):
    f, to = put(home / "Downloads/a.pdf"), home / "Work/甲｜A/资料"
    before = tree(home)
    d = json.loads(tidy("archive", f, "--to", to, "-n", "--json"))
    assert d["目标"] == str(to / "a.pdf") and not d["已执行"] and tree(home) == before
    assert not json.loads(tidy("archive", f, "--to", to, "--json", code=3))["已执行"] and tree(home) == before
    d = json.loads(tidy("archive", f, "--to", to, "-y", "--json"))
    assert d["已执行"] and (to / "a.pdf").exists() and not f.exists()


@pytest.mark.parametrize("what", ["目录", "软链接", "不在", "上级", "范围外", "目标软链接", "收件箱", "目标不在"])
def test_refusals(home, base, put, tidy, what):
    f, to = put(home / "Downloads/a.pdf"), home / "Work/甲｜A/资料"
    if what == "目录":
        f = home / "Downloads"
    elif what == "软链接":
        (home / "Desktop/l.pdf").symlink_to(f)
        f = home / "Desktop/l.pdf"
    elif what == "不在":
        f = home / "Downloads/没有.pdf"
    elif what == "上级":
        to = home / "Work/甲｜A/../../Documents"
    elif what == "范围外":
        to = base
    elif what == "目标软链接":
        (home / "Work/甲｜A/链").symlink_to(base)
        to = home / "Work/甲｜A/链"
    elif what == "收件箱":
        to = home / "Desktop"
    else:
        to = home / "Work/甲｜A/没有"
    before = tree(home)
    assert "错误" in json.loads(tidy("archive", f, "--to", to, "-y", "--json", code=2)) and tree(home) == before


def test_same_name(home, put, tidy):
    to = home / "Work/甲｜A/资料"
    old = put(to / "方案.docx", "旧")
    f = put(home / "Downloads/方案.docx", "旧")
    assert "内容相同" in tidy("archive", f, "--to", to, "-y", code=2)
    f.write_text("新")
    assert "不覆盖" in tidy("archive", f, "--to", to, "-y", code=2) and old.read_text() == "旧"
    op = json.loads(tidy("archive", f, "--to", to, "--new-version", "-y", "--json"))["操作"]
    assert (to / "方案_v2.0.docx").read_text() == "新" and (to / "旧版本/方案_v1.0.docx").read_text() == "旧" and not old.exists()
    tidy("undo", op, "-y")
    assert old.read_text() == "旧" and f.read_text() == "新" and not (to / "旧版本").exists()


def test_case_variant_is_the_same_name(home, put, tidy):
    to = home / "Work/甲｜A/资料"
    put(to / "Plan.docx", "旧")
    assert "不覆盖" in tidy("archive", put(home / "Downloads/plan.docx", "新"), "--to", to, "-y", code=2)


def test_crossing_company_needs_the_flag(home, put, tidy):
    f, to = put(home / "Work/甲｜A/资料/a.pdf"), home / "Work/乙｜B/资料"
    assert "换了公司" in tidy("archive", f, "--to", to, "-y", code=2) and f.exists()
    tidy("archive", f, "--to", to, "-y", "--cross")
    assert (to / "a.pdf").exists()


def test_renaming_while_archiving(home, put, tidy):
    f, to = put(home / "Downloads/a b.PDF"), home / "Work/甲｜A/资料"
    assert "扩展名" in tidy("archive", f, "--to", to, "--name", "x.docx", "-y", code=2)
    for bad in ("../x.PDF", ".x.PDF", "a/b.PDF"):
        tidy("archive", f, "--to", to, "--name", bad, "-y", code=2)
    tidy("archive", f, "--to", to, "--rule", "-y")
    assert (to / "a_b.pdf").exists()


def test_source_changed_between_preview_and_run(home, put, tidy, monkeypatch):
    from tidy import cli

    f, to = put(home / "Downloads/a.pdf"), home / "Work/甲｜A/资料"
    monkeypatch.setattr(cli, "agree", lambda *_: f.write_text("改了") > 0)
    assert "内容改过" in tidy("archive", f, "--to", to, code=1) and f.read_text() == "改了"


@pytest.fixture
def many(home, put):
    a = put(home / "Work/甲｜A/资料/手册.pdf", "相同")
    b = put(home / "Work/甲｜A/资料/手册 副本.pdf", "相同")
    put(home / "Work/乙｜B/资料/手册.pdf", "不同")
    c = put(home / "Work/甲｜A/资料/硬.pdf", "硬链接的")
    os.link(c, home / "Work/甲｜A/资料/硬2.pdf")
    put(home / "Work/甲｜A/资料/方案_v1.0.docx", "一版"), put(home / "Work/甲｜A/资料/方案_v2.0.docx", "两版")
    return a, b


def test_kinds_are_told_apart(home, many, tidy):
    before = tree(home)
    d = json.loads(tidy("dupes", "--json"))
    base = lambda g: sorted(p.rsplit("/", 1)[-1] for p in g)  # noqa: E731
    assert [base(g["文件"]) for g in d["内容相同"]] == [["手册 副本.pdf", "手册.pdf"]]
    assert [base(g) for g in d["硬链接"]] == [["硬.pdf", "硬2.pdf"]]
    assert ["手册.pdf", "手册.pdf"] in [base(g) for g in d["同名不同内容"]]
    assert ["方案_v1.0.docx", "方案_v2.0.docx"] in [base(g) for g in d["相似版本"]]
    assert tree(home) == before and not (home / ".local").exists()


def test_quarantine_needs_a_surviving_copy(home, many, tidy):
    a, b = many
    assert "会留下来" in tidy("dupes", "--quarantine", a, "--quarantine", b, "-y", code=2)
    assert "会留下来" in tidy("dupes", "--quarantine", home / "Work/甲｜A/资料/硬2.pdf", "-y", code=2)
    tidy("dupes", "--quarantine", b, code=3)
    assert b.exists()
    tidy("dupes", "--quarantine", b, "-y")
    assert a.exists() and not b.exists()


def test_project_copies_are_noted_and_kept(home, put, tidy):
    a = put(home / "Work/甲｜A/01_客户项目/一/资料/图.pdf", "相同")
    put(home / "Work/甲｜A/01_客户项目/二/资料/图.pdf", "相同")
    assert "不同项目" in json.loads(tidy("dupes", "--json"))["内容相同"][0]["说明"]
    assert "不隔离" in tidy("dupes", "--quarantine", a, "-y", code=2)


def test_unreadable_and_cloud_files_are_not_guessed(home, many, monkeypatch):
    from tidy import config

    cfg = config.load()
    monkeypatch.setattr(dupes.paths, "dataless", lambda st: st.st_size == len("相同".encode()))
    r = dupes.look(cfg, [cfg.scopes["work"]])
    assert not r.same and r.unchecked >= 2
