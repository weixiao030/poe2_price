# v1.2.2｜修复运行期编译报错（C:\WINDOWS\TEMP\*.0.cs）与 PowerShell/.NET 启动乱码容错

- **修复自动识别与手动选择目录报「未能找到源文件 `C:\WINDOWS\TEMP\*.0.cs`」**：移除路径长名规范化对 `Add-Type` / `csc.exe` 运行期编译的依赖，改用 .NET 内置 API 直接展开 8.3 短路径；同步为 ZIP 校验与超长路径缓存清理补齐免编译回退，并自动避开受限的 `C:\Windows\Temp` 临时目录，不再因系统临时目录权限或安全软件拦截导致识别/选目录失效。
- **修复 PowerShell / .NET Framework 4.x 启动失败显示乱码且无法识别游戏位置**：正确识别并解码 Windows PowerShell 启动期输出的 UTF-16LE 报错信息；自动清理可能干扰 CLR 加载的 `COMPLUS_*` 环境变量；主 64 位 Windows PowerShell 无法启动时自动尝试回退本机 PowerShell 7（`pwsh.exe`）或 32 位 Windows PowerShell；若全部不可用则直接给出清晰的中文 `.NET Framework 4.8` / PowerShell 7 修复指引。

已安装旧版的玩家可在线更新或覆盖安装。
