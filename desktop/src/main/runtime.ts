import { app } from 'electron'
import path from 'node:path'
import { stageRuntime } from './runtime-files'

let preparing: Promise<string> | undefined
export const dataRoot = () => path.join(app.getPath('userData'), 'engine')
export function prepareRuntime(): Promise<string> {
  preparing ??= stage().catch((error) => {
    preparing = undefined
    throw error
  })
  return preparing
}
async function stage(): Promise<string> {
  const source = app.isPackaged
    ? path.join(process.resourcesPath, 'engine')
    : path.join(app.getAppPath(), '.runtime')
  return stageRuntime(source, dataRoot())
}
