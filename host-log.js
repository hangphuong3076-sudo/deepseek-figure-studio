import { appendFileSync, mkdirSync, readdirSync, unlinkSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'

function dataDir() {
  const override = process.env.FIGURE_DATA_DIR?.trim()
  if (override) return path.resolve(override)
  if (process.platform === 'win32') {
    return path.join(process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local'),
      'DeepSeekFigureStudio')
  }
  return path.join(process.env.XDG_DATA_HOME?.trim() || path.join(os.homedir(), '.local', 'share'),
    'DeepSeekFigureStudio')
}

function safe(value, key = '') {
  if (/(authorization|api.?key|secret|credential|key.?file|(?:^|[_-])key(?:$|[_-]))/i.test(key)) {
    return '[REDACTED]'
  }
  if (typeof value === 'string') {
    return value.replace(
      /\bBearer\s+[^\s,;]+|\bsk-[A-Za-z0-9_-]{16,}\b|\b(?:api[_-]?key|authorization)\s*[:=]\s*[^\s,;]+/gi,
      '[REDACTED]')
  }
  if (Array.isArray(value)) return value.map((item) => safe(item))
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([k, item]) => [k, safe(item, k)]))
  }
  return value
}

function cleanup(directory) {
  try {
    const cutoff = new Date()
    cutoff.setUTCHours(0, 0, 0, 0)
    cutoff.setUTCDate(cutoff.getUTCDate() - 14)
    for (const name of readdirSync(directory)) {
      const match = /^events-(\d{8})\.jsonl$/.exec(name)
      if (!match) continue
      const day = new Date(`${match[1].slice(0, 4)}-${match[1].slice(4, 6)}-${match[1].slice(6)}T00:00:00Z`)
      if (!Number.isNaN(day.getTime()) && day < cutoff) unlinkSync(path.join(directory, name))
    }
  } catch (err) {
    if (err.code !== 'ENOENT') throw err
  }
}

const logDir = path.join(dataDir(), 'logs')
try {
  mkdirSync(logDir, { recursive: true })
  cleanup(logDir)
} catch (err) {
  try { process.stderr.write(`[applog] cleanup failed: ${err.name}\n`) } catch {}
}

export function log(event, fields = {}) {
  try {
    const now = new Date()
    const day = now.toISOString().slice(0, 10).replace(/-/g, '')
    const entry = safe({
      ts: now.toISOString(),
      pid: process.pid,
      event: String(event).slice(0, 64),
      ...fields,
      proc: 'host'
    })
    appendFileSync(path.join(logDir, `events-${day}.jsonl`),
      JSON.stringify(entry) + '\n', { encoding: 'utf8' })
  } catch (err) {
    try { process.stderr.write(`[applog] write failed: ${err.name}\n`) } catch {}
  }
}
