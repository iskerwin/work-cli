from device import daily


def test_remind_once(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVICE_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("DEVICE_ROOT", str(tmp_path))
    messages = []
    monkeypatch.setattr(daily, "notify", messages.append)
    p = tmp_path / "甲/01_客户项目/乙/设备安装照片/1.jpg"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"first")
    daily.run()
    daily.run()
    assert len(messages) == 1
    p.write_bytes(b"changed")
    daily.run()
    assert len(messages) == 2
