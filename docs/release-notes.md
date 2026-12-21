# v1.1.21｜兼容 DAT 奇数相对字符串偏移

- 修复部分 POE2 客户端因早期版本或第三方汉化/功能补丁在奇数堆基址（如 `string_base = 0x20fa11`）的数据表中按文件长度对齐追加字符串、产生奇数相对偏移（如 `0xc0d5f`），导致更新时检测报错 `invalid string offset / cannot read BaseItemTypes name in row 0` 的问题。
- 同步放宽 `BaseItemTypes.datc64`、`Words.datc64` 与 `EndgameMaps.datc64` 读取时的字符串偏移奇偶校验；本工具新追加的字符串仍保持相对 `string_base` 2 字节对齐。

已安装旧版的玩家可以直接在线更新或覆盖安装。
