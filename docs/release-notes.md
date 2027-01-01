# v1.2.7｜修复 PowerShell 受限语言模式启动报错乱码并补充宿主回退与中文指引

- **修复 PowerShell 启动前中文报错乱码**：为桌面端后台进程输出解码补充严格 UTF-8 校验与 `GB18030/GBK` 流式回退解码，消除 `worker.ps1` 在切换控制台编码前退出时中文报错显示为 `` 乱码的问题。
- **识别 PowerShell 受限语言模式（`ConstrainedLanguage`）并自动尝试回退**：检测到 `CannotCreateTypeConstrainedLanguage` 等受限语言模式报错时，自动尝试回退至本机未受限的 PowerShell 7（`pwsh.exe`）宿主；若所有宿主均受限，返回清晰的中文排查指引（Windows 11 智能应用控制、`__PSLockdownPolicy` 环境变量及安全软件 / AppLocker / WDAC 策略）与无乱码原始报错。

已安装旧版的玩家可在线更新或覆盖安装。
