"""vault：把密钥和恢复码放进 macOS 加密映像。加密全部由系统的 hdiutil 完成。"""


class VaultError(Exception):
    """停下来的原因，直接显示给用户。"""
