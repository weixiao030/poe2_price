# 安装版在线更新与 GitHub 发布

当前版本使用 6 个 GitHub 国内镜像，优先使用验签通过的最新版本。差分下载失败时自动切换来源，必要时改为下载完整安装包。自 v1.1.7 起已停用 ZOS，文末保留旧版配置记录。软件更新与每小时物价更新是独立功能。完整设计及联网参考见 [1.0.0 安装版与在线更新设计](archive/verifications/1.0.0安装版与在线更新设计.md)。

0.x 用户运行一次 1.0.0 Setup 完成迁移；旧 latest.json 和历史发行文件不需要删除。从 1.0.0 起只维护最新版标准元数据，不生成 old-to-new ZIP，不传入旧版目录，不要求逐版升级。

## 构建和校验

同步 package.json、package-lock.json 和 resources/current-release.json 的版本与说明。在 desktop 目录执行：

```powershell
npm ci
python -m pip install cryptography
npm test
npm run dist
node scripts/verify-installer.mjs
npm run test:software-updates
npm run updates:build
node --import tsx scripts/verify-update-release.ts dist/update-publish
```

updates:build 从本次 NSIS 构建读取 Setup、blockmap 和 latest.yml，填入本次说明并签名。默认使用本机 .release-keys/update-private.pem；私钥必须独立备份，不提交或分发。输出位于 dist/update-publish，只含 Setup、blockmap、latest.yml、latest.yml.sig、SHA256SUMS.txt。同一输出目录已有不同内容时会拒绝覆盖。尚未发布的候选构建需要重做时，使用 --out 指定新的输出目录；已发布版本必须递增版本号。

所有来源必须使用同一份最终文件。签名后不得改写 latest.yml，修改更新说明也必须重新签名。Setup 内置公钥必须与签名私钥对应。Windows Authenticode 尚未配置，Ed25519 验证用于软件内更新来源校验；两种签名不能混称。

## 客户端下载配置

resources/update-config.json 保存公开仓库配置和公钥。默认镜像依次为 gh.shiina-rimo.cafe、hk.gh-proxy.org、gh-proxy.com、gh.qninq.cn、ghproxy.mirror.skybyte.me、ghproxy.net。2026-12-24 移除 DNS 失效的 ghfast.top、清单返回 429 的 gh.monlor.com 及超时失效的 cdn.gh-proxy.org，补入经实测通过的 hk.gh-proxy.org、gh.qninq.cn 与 ghproxy.net，并在下载前增加 512 KB 并行测速以按实际网络环境优先最快镜像。2026-12-13 移除无法解析的 ghproxy.it，原 gh-proxy.org 反复超时，换成经完整下载验证的 CDN 入口；镜像多段请求实测返回 501 或忽略 Range，不再静态标记为支持多段。软件及汉化安装包不使用 GitHub 直连回退；POE1 汉化仍只从官方 API 或官方发布页取得可信摘要。2026-10-26 移除 gh.llkk.cc、ghproxy.imciel.com、ghfile.geekertao.top：实测存在连接失败、清单或完整汉化包超时、多 Range 超时。

在 desktop 目录运行 `npm run audit:downloads -- --full`，可只读检查全部当前下载源、签名清单、安装包首尾 Range/blockmap、每个源的完整安装包 SHA512、各汉化源的官方 SHA256，以及 Python/.NET 构建运行环境的固定 SHA256。报告默认保存在 `test-results/download-source-audit.json`，也可用 `--output` 指定路径；不执行下载的程序。可加 `--previous 1.1.0` 核对旧版差分文件。加 `--retry` 时仅对网络超时、连接中断重试一次并在报告里保留首轮异常，不重试校验失败。任意源最终失败、清单或同版本 blockmap 不一致均以非零状态退出；刚发布时如镜像缓存尚未刷新，请保留报告并稍后复测。

检查时通过镜像读取 GitHub releases/latest/download/latest.yml 与 latest.yml.sig。安装包及 blockmap 使用已确认版本的 releases/download/v版本号/地址；源切换保持版本与校验值不变。各版本完整 Setup 始终可直接下载。差分失败交回应用层切源，不在同一故障镜像自动开始全量下载；本地没有旧安装包时跳过剩余差分尝试。下载目标始终固定在同一份已验签版本。

检查每个源限时 20 秒；下载前并发探测各源首部 512 KB 分片（限时 3.5 秒）按实测吞吐排序；下载连续 20 秒没有实际新数据，或开始传输后每 12 秒窗口平均低于 256 KiB/s（最后一个备用源保留 64 KiB/s 兜底）时自动切源。差分单源最多 5 分钟，完整包单源最多 15 分钟。用户取消立即终止，不继续备用源。普通退出、关闭到托盘和关机不自动安装；用户发起更新且后台任务结束后才安装。

v1.0.22 还修正固定版本 electron-updater 的 multipart 解析：响应头可以跨 TCP 分块，最终边界恰好位于 EOF 时也能完成，响应截断仍拒绝，所有分段的进度累计展示。取消监听保留到响应结束，避免 Electron 请求发送端提前关闭造成取消失效。补丁由 postinstall 重复安全应用；升级依赖版本时会拒绝未知布局，必须重新验证。

旧版更新器无法通过新安装包修复自身尚未完成的下载；本版首次升级遇到旧版下载缓慢时可使用国内完整 Setup 覆盖安装。安装后下一次更新才使用新策略。

旧版 ZOS 备用源已停用。历史版本更换公开备用下载目录时执行以下命令，同时更新客户端和 builder 配置。已经发布的客户端仍使用原地址，需要保持旧地址可访问。

```powershell
$UpdateDownloadBase = Read-Host '公开 HTTPS 下载目录（以 / 结尾）'
npm run updates:configure -- --base-url $UpdateDownloadBase
```

## 上传与公布

在 main 的 Build Desktop Release 通过后，推送同一提交的版本标签。标签构建通过后，GitHub Actions 使用 `UPDATE_PRIVATE_KEY` 签署更新清单，把安装包、blockmap、清单、签名和校验文件发布到 GitHub Release。已有同名 Release（含草稿）会保留原状态和附件。

若标签运行的 `desktop` 作业已成功、仅分发超时，从 main 手动运行 Build Desktop Release，填写该标签运行的 `retry_run_id`。工作流会核对标签、原提交与构建结果，复用同一份已签名产物。发布后，使用 `verify-update-release.ts` 对下载的五个附件逐项验签和校验。

## 旧版 ZOS 流程（已停用）

从项目根目录上传到 ZOS；Python 只在发布机需要 boto3，签名及文件校验复用 Node 工具：

```powershell
$UpdateUploadEndpoint = Read-Host 'ZOS 上传 Endpoint'
$UpdateBucket = Read-Host 'Bucket 名称'
$UpdateCredentials = Read-Host '本地凭据文件路径'
python desktop/scripts/upload-zos-update.py --endpoint $UpdateUploadEndpoint --bucket $UpdateBucket --credentials $UpdateCredentials --directory desktop/dist/update-publish
```

上传工具先验证签名和全部文件，拒绝覆盖同名不同内容的安装包或 blockmap。上传版本文件并通过匿名 HTTPS 回读验证完整哈希后，保存按版本归档的元数据，最后更新公开 latest.yml.sig 和 latest.yml。两次写入之间短暂不匹配时，客户端会拒绝该组合并重试其他源。版本文件使用 immutable 缓存，最新元数据使用 no-cache。

ZOS 完整校验成功后，将 update-publish 内五个文件原样上传到 GitHub v版本号 Release。普通用户只需下载 Setup。不要上传 win-unpacked、测试证据、密钥或上传配置。

发布通道更新前会验签当前线上元数据，拒绝旧版本覆盖新版，以及同版本不同元数据。CI 串行发布 stable 通道，手动发布也应串行执行。需要撤回故障版本时发布更高版本的修复。

## 故障处理

下载错误不会替换程序文件，可以重新检查更新。安装前重新校验完整 Setup；后台写入、查询或清理未结束时拒绝安装。安装回执位于用户数据目录 software-updates/installer-result.json；目标界面启动后记为 completed。

NSIS 不提供新版业务启动失败后的通用自动回滚。安装中断或软件无法启动时使用完整 Setup 修复，用户设置及游戏备份保存在程序目录以外。线上发现异常应暂停推广并发布更高版本的修复，避免依赖自动降级。历史 0.x 的事务恢复说明以对应版本文档为准。

## 2026-11-14 运行环境与来源维护

内置 Python 3.13.17 Windows x64 embeddable 与 .NET Runtime 8.0.34。Python 官网与南京镜像、.NET 官方 Blob 与 builds 下载地址均按固定摘要校验；移除旧 Azure Edge 地址。Python 3.13.18 尚无 Windows embeddable 载荷，不使用不存在的下载包。

移除完整汉化包实测超时的 ghproxy.net，保留四个通过完整载荷 SHA256 核对的镜像；软件更新继续使用签名清单和 ZOS 完整包回退。候选域名未通过实测时不加入默认下载链。可用 `npm --prefix desktop run audit:downloads -- --full` 重检。

## 2026-12-13 备用源核验

软件更新和 POE1 汉化下载各有 1 个主镜像、5 个备用镜像；软件更新另有 ZOS 独立存储。镜像共享 GitHub 上游，不等于六个独立仓库。汉化程序直连连续三次超过 60 秒，Python 嵌入版直连在 90 秒和 120 秒测试均超时，移除这两个下载路径。保留的三条 Python 和两条 .NET 构建源均按固定 SHA256 核验，未调整版本或摘要。
