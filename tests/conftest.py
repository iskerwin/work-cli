"""每个测试都在临时目录里：设置、状态、根目录、输出和 HOME 都指过去，碰不到真实资料；读图只走模拟服务。"""
import pytest


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('DEVICE_CONFIG', str(tmp_path / 'config.json'))
    monkeypatch.setenv('DEVICE_STATE', str(tmp_path / 'state'))
    monkeypatch.setenv('DEVICE_OUTPUT', str(tmp_path / 'Outputs'))
    monkeypatch.delenv('DEVICE_ROOT', raising=False)
    monkeypatch.delenv('DEVICE_VISION_CMD', raising=False)
    return tmp_path
