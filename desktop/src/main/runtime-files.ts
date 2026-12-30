import crypto from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'

const digest = (data: Buffer) => crypto.createHash('sha256').update(data).digest('hex')

async function readOptional(file: string) {
  try {
    return await fs.readFile(file)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return undefined
    throw error
  }
}

async function readPackagedFile(source: string, relative: string): Promise<Buffer> {
  try {
    return await fs.readFile(path.join(source, relative))
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code
    if (code === 'ENOENT')
      throw new Error(
        `安装目录缺少内置引擎文件（${relative}），可能是软件更新解压未完成或被安全软件拦截删除。请先完全退出本软件、将安装目录加入杀毒软件白名单，再使用最新完整安装包覆盖重装（不会丢失配置和还原备份）。`
      )
    if (code === 'EACCES' || code === 'EPERM')
      throw new Error(
        `无法读取安装目录中的内置引擎文件（${relative}），可能被安全软件拦截或权限不足。请将软件安装目录加入杀毒软件白名单后重试，或使用最新完整安装包覆盖重装。`
      )
    throw error
  }
}

// prepareRuntime memoizes this check for the lifetime of the desktop process.
export async function stageRuntime(source: string, destination: string): Promise<string> {
  const destRoot = path.resolve(destination)
  const destPrefix =
    process.platform === 'win32' ? (destRoot + path.sep).toLowerCase() : destRoot + path.sep
  const manifest = JSON.parse(
    (await readPackagedFile(source, 'manifest.json')).toString('utf8')
  ) as {
    id: string
    files: Record<string, string>
  }
  await fs.mkdir(destRoot, { recursive: true })
  const marker = path.join(destRoot, '.ready')
  const sameVersion = (await readOptional(marker))?.toString() === manifest.id
  for (const [relative, hash] of Object.entries(manifest.files)) {
    const to = path.resolve(destRoot, relative)
    const comparableTo = process.platform === 'win32' ? to.toLowerCase() : to
    if (!comparableTo.startsWith(destPrefix)) throw new Error('内置引擎清单路径无效')
    const installed = await readOptional(to)
    if (installed && digest(installed) === hash) continue
    const data = await readPackagedFile(source, relative)
    if (digest(data) !== hash) throw new Error(`内置引擎校验失败，请重新安装物价补丁软件（${relative}）`)
    await fs.mkdir(path.dirname(to), { recursive: true })
    const temp = to + '.' + crypto.randomUUID() + '.new'
    try {
      await fs.writeFile(temp, data, { flag: 'wx' })
      if (digest(await fs.readFile(temp)) !== hash)
        throw new Error(`引擎文件写入校验失败（${relative}）`)
      await fs.rename(temp, to)
    } finally {
      await fs.rm(temp, { force: true }).catch(() => {})
    }
  }
  if (!sameVersion) await fs.writeFile(marker, manifest.id)
  return destRoot
}
