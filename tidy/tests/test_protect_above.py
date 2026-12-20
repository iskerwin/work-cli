"""上层目录的保护：来源在范围外、自定义的根建在受保护目录里，都不能绕过去。"""
import pytest

from tidy import TidyError, archive, config, dupes, filing, journal, learn, preview, protect, rename

PROTECTED = ["报销/一月", "工程.app/Contents", "私钥/资料", "00_甲项目库/资料", ".隐藏/资料", "a/b/私钥/c/d/e", "工程.APP/Contents/资料", "报销/一月"]


def places(home, base):
    return {"范围外": base / "来源", "主目录里": home / "来源", "收件箱": home / "Downloads", "公司": home / "Work/甲｜A"}


@pytest.mark.parametrize("where", ["范围外", "主目录里", "收件箱", "公司"])
@pytest.mark.parametrize("above", PROTECTED)
def test_protected_parent_refuses_archive(home, base, put, where, above):
    src = put(places(home, base)[where] / above / "sample.pdf")
    with pytest.raises(TidyError, match="不能动"):
        archive.plan(config.load(), str(src), str(home / "Work/甲｜A/资料"))
    assert src.exists()


@pytest.mark.parametrize("mark", [".git", "node_modules", "package.json"])
def test_source_in_code_folder_refused(home, base, put, mark):
    src = put(base / "来源/仓库/src/深/sample.pdf")
    put(base / "来源/仓库" / mark / "x") if "." not in mark[1:] else put(base / "来源/仓库" / mark)
    with pytest.raises(TidyError, match="代码目录"):
        archive.plan(config.load(), str(src), str(home / "Work/甲｜A/资料"))


@pytest.mark.parametrize("folder", ["来源", "来源/普通资料/一月", "来源/密码学教材", "来源/配置说明", "应用资料.v2/Contents"])
def test_ordinary_source_still_archives(home, base, put, folder):
    src = put(base / folder / "sample.pdf")
    p = archive.plan(config.load(), str(src), str(home / "Work/甲｜A/资料"))
    assert not p.notes
    _, ok, bad = journal.apply("归档", [p.item], [], lambda it: filing.recheck(config.load(), it, explicit=True))
    assert ok and not bad and (home / "Work/甲｜A/资料/sample.pdf").read_text() == "内容" and not src.exists()


def test_stray_project_file_does_not_block_downloads(home, put):
    put(home / "Downloads/package.json", "{}")
    put(home / "package.json", "{}")
    src = put(home / "Downloads/sample.pdf")
    assert archive.plan(config.load(), str(src), str(home / "Work/甲｜A/资料")).item.src == src


def test_photos_above_warn_only(home, base, put):
    src = put(base / "来源/设备安装照片/一楼/a.jpg")
    assert any("device scan" in n for n in archive.plan(config.load(), str(src), str(home / "Work/甲｜A/资料")).notes)


def test_recheck_sees_parent_renamed_to_protected(home, base, put):
    """预览之后换了上层：按原路径已经找不到，不会移动。"""
    src = put(base / "来源/资料/sample.pdf")
    p = archive.plan(config.load(), str(src), str(home / "Work/甲｜A/资料"))
    (base / "来源/资料").rename(base / "来源/报销")
    _, ok, bad = journal.apply("归档", [p.item], [], lambda it: filing.recheck(config.load(), it, explicit=True))
    assert not ok and bad and (base / "来源/报销/sample.pdf").exists()


@pytest.mark.parametrize("above", PROTECTED)
@pytest.mark.parametrize("kind", ["work", "documents", "custom"])
def test_custom_root_below_protected_refused(home, base, put, above, kind):
    root = base / "来源" / above / "根"
    put(root / "甲｜A/a b.pdf")
    cfg = config.load()
    s = config.adhoc(cfg, root, kind)
    cfg = config.allow(cfg, [s])
    for run in (lambda: rename.build(cfg, [s], set()), lambda: filing.analyze(cfg, [s], None)):
        with pytest.raises(TidyError, match="不能整理"):
            run()
    assert dupes.files([s], cfg) == ([], 0)
    src = put(base / "普通/x.pdf")
    with pytest.raises(TidyError, match="目标不能放"):
        archive.plan(cfg, str(src), str(root))
    with pytest.raises(TidyError, match="不能动"):
        archive.plan(cfg, str(root / "甲｜A/a b.pdf"), str(home / "Work/甲｜A/资料"))
    assert not learn.allowed(cfg, root)


def test_custom_root_is_itself_protected_or_repo(home, base, put):
    for n, name in enumerate(("报销", "私钥", "工程.app", "仓库")):
        root = base / str(n) / name
        put(root / "a b.pdf")
        (root / ".git").mkdir() if name == "仓库" else None
        for kind in ("custom", "work"):
            cfg = config.load()
            s = config.adhoc(cfg, root, kind)
            with pytest.raises(TidyError, match="不能整理"):
                rename.build(cfg, [s], set())


def test_configured_scope_below_protected(home, base, put, monkeypatch):
    f = put(base / "来源/报销/库/x.pdf")
    conf = put(base / "c.toml", f'[scope.more]\npath = "{f.parent}"\n')
    monkeypatch.setenv("TIDY_CONFIG", str(conf))
    cfg = config.load()
    with pytest.raises(TidyError, match="不能整理"):
        protect.allow_scopes(cfg, config.pick(cfg, ["more"], ()))
    with pytest.raises(TidyError, match="不能动"):
        archive.plan(cfg, str(f), str(home / "Work/甲｜A/资料"))


def test_ordinary_custom_root_works(home, base, put):
    put(base / "来源/普通/a b.pdf")
    cfg = config.load()
    s = config.adhoc(cfg, base / "来源/普通")
    assert [i.dst.name for i in rename.build(config.allow(cfg, [s]), [s], set()).items] == ["a_b.pdf"]


def test_preview_hides_text_below_secret(home, base, put):
    assert "机密" not in preview.text(put(base / "私钥/a/b/c/d/说明.txt", "机密"))
    assert "普通话" in preview.text(put(base / "普通/说明.txt", "普通话"))
