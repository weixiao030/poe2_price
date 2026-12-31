# v1.2.3｜修复覆盖更新与跨盘安装升级报「Failed to uninstall old application files: 2」

- **修复跨盘安装与覆盖更新报 `Failed to uninstall old application files...: 2`**：新增自定义 NSIS 安装与卸载钩子（`resources/installer.nsh`），修复旧版安装目录与 `%TEMP%` 不在同一盘符（如软件装在 `D:\` / `E:\`）时默认 NSIS 跨盘 `Rename` 触发 `ERROR_NOT_SAME_DEVICE` 导致退出码 `2` 的问题，同时自动兼容从 `v1.2.2` 及更早版本跨盘直接覆盖升级（全程保留配置与游戏还原备份）。
- **安装/卸载进程检测脱离 PowerShell 并增强容错**：改用原生 Unicode `nsProcess` 检测与关闭旧进程，不再因系统 PowerShell / `.NET Framework` 异常导致安装或卸载失败；卸载前自动清除旧目录只读属性并重试安全软件短暂锁定的文件；若仍因 `Program Files` 权限不足或提权进程占用无法清理，直接给出清晰的中文处理指引。

已安装旧版的玩家可在线更新或直接运行新版安装包覆盖升级。
