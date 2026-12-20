"""凭据识别：内容都是合成的。"""
import pytest

from kb import KbError, guard

S = "SIMULATION2026"
SECRET = [
    f"密码：xxx{S}", f"Authorization: Bearer {S}", f"密码：\n{S}", f"密码：\n\n  {S}", f"密码：\r\n{S}", f"密码：****** {S}", f"密码：<填写>{S}", f"密码：[已改] {S}", f"密码：vault:位置/名称 {S}",
    f"密码：***{S}", f"密码：无{S}", f"**密码：** {S}", f"- 密码：\n- {S}", f"密码：`{S}`", f"密码: 见 vault，旧的 {S}", f"authorization: basic {S}", f'"Authorization": "Bearer {S}"', f"curl -H 'X-Api-Key: {S}'",
    "密码：abc123", "默认密码是 admin123", "password = hunter2", "管理员口令 Qw12345", "-----BEGIN RSA PRIVATE KEY-----\nMII", "| 设备 | 密码 |\n|---|---|\n| a | zxc |",
    "rtsp://admin:12345@10.0.0.1/", "enable secret 5 $1$abc", "snmp-server community public RO", " password cipher %^%#abc", "账号/密码：admin/admin", "登录密码\nAbc@1234", "密码 | hik12345",
    "Wi-Fi 密码：滨江大楼2024", "密码：\n滨江大楼2024", f"ｐａｓｓｗｏｒｄ：{S}", f"Cookie: sid={S}",
]
PLAIN = [
    "如何重置密码", "密码：vault:滨江/平台", "忘记密码时联系厂家", "密码：******", "密码：xxx", "| 设备 | 密码 |\n|---|---|\n| a | 见 vault |", "密码错误会锁定 5 分钟", "密码长度不少于 8 位",
    "授权码：<填写>", "修改密码后重启", "密码：", "密码：\n\n## 步骤\n\n先断电", "密码：\n请找管理员", "token 用法见文档", "凭据: vault:滨江/平台\n标题: 说明", "密码重置指南_20261001.docx", "密码_v1.0.docx", "vlan 10",
]


@pytest.mark.parametrize("text", SECRET)
def test_secret_is_found(text):
    assert guard.has_secret(text)
    with pytest.raises(KbError) as e:
        guard.refuse_secret(text, "内容")
    assert S not in str(e.value)


@pytest.mark.parametrize("text", PLAIN)
def test_ordinary_text_is_not(text):
    assert not guard.has_secret(text)


@pytest.mark.parametrize("path", [f"/a/密码：{S}/说明.md", f"/a/密码_{S}/b/说明.md", f"/a/密码/{S}.txt", f"/a/password={S}/x.pdf", f"/a/b/平台密码{S}.docx", f"/a/pwd-{S}/x"])
def test_path_with_a_secret_in_any_part(path):
    assert guard.path_secret(path) and S not in guard.shown(path)


def test_redact_keeps_one_code_per_value_and_restores():
    text = "客户：某某医院\n张工 13800138000，13800138000\nIP 192.168.1.10/24，MAC 00:11:22:33:44:55，底价 1200 元\n滨江大楼"
    r = guard.redact(text, {"滨江大楼": "项目"})
    for raw in ("某某医院", "13800138000", "192.168.1.10", "00:11:22", "1200", "滨江大楼"):
        assert raw not in r.text
    assert r.text.count("[电话1]") == 2 and r.restore(r.text) == text


def test_levels():
    assert guard.floor("底价 100 元")[0] == "机密" and guard.floor("网关 10.0.0.1")[0] == "内部" and guard.floor("烟感接线")[0] == "公开"
    assert guard.company_only("采购价 5 元") and guard.company_only("客户：某某医院") and not guard.company_only("烟感接线")
