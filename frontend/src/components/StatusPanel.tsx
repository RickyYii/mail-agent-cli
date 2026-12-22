import { useCallback, useEffect, useRef, useState } from 'react'
import { Import, Plus, Power, RefreshCw, RotateCcw } from 'lucide-react'

import type { ManagementApi } from '../api'
import type { ManagementStatus } from '../types'
import { ConflictNotice, errorMessage, problemMessage, StatusMessage } from './Feedback'

interface StatusPanelProps {
  api: ManagementApi
  refreshKey?: number
  catalogRevisionHint?: number | null
  onStatusChange?: (status: ManagementStatus) => void
  onNavigate?: (view: 'accounts' | 'settings') => void
}

const legacyHasContent = (status: ManagementStatus): boolean => Boolean(
  status.legacy_source
  && (
    status.legacy_source.account_count > 0
    || status.legacy_source.unsupported_provider_count > 0
    || status.legacy_source.policy_customized
  ),
)

const modeLabel = (mode: ManagementStatus['mode']): string => mode === 'managed' ? '本机账号设置' : '旧版设置'

export function StatusPanel({ api, refreshKey = 0, catalogRevisionHint = null, onStatusChange, onNavigate }: StatusPanelProps) {
  const [status, setStatus] = useState<ManagementStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState<unknown>(null)
  const autoAttemptedRevision = useRef<number | null>(null)
  const catalogRevisionHintRef = useRef<number | null>(null)
  const loadSequence = useRef(0)

  const load = useCallback(async () => {
    const sequence = ++loadSequence.current
    try {
      const next = await api.status()
      if (sequence !== loadSequence.current) return null
      const hint = catalogRevisionHintRef.current
      const resolved = hint !== null && next.report && hint > next.report.catalog_revision
        ? { ...next, report: { ...next.report, catalog_revision: hint } }
        : next
      setStatus(resolved)
      onStatusChange?.(resolved)
      setError(null)
      return resolved
    } catch (caught) {
      if (sequence === loadSequence.current) setError(caught)
      return null
    }
  }, [api, onStatusChange])

  useEffect(() => {
    setNotice('')
    void load()
  }, [load, refreshKey])
  useEffect(() => {
    catalogRevisionHintRef.current = catalogRevisionHint
    if (catalogRevisionHint === null) return
    setStatus((current) => current?.report && catalogRevisionHint > current.report.catalog_revision
      ? { ...current, report: { ...current.report, catalog_revision: catalogRevisionHint } }
      : current)
  }, [catalogRevisionHint])

  const act = useCallback(async (operation: () => Promise<void>, message: string): Promise<boolean> => {
    setBusy(true)
    setNotice('')
    setError(null)
    try {
      await operation()
      setNotice(message)
      await load()
      return true
    } catch (caught) {
      setError(caught)
      return false
    } finally {
      setBusy(false)
    }
  }, [load])

  useEffect(() => {
    if (
      !status
      || status.bootstrap_exists
      || status.bootstrap_revision !== 0
      || status.mode !== 'legacy'
      || status.selected_catalog
      || status.legacy_source_problem
      || legacyHasContent(status)
      || autoAttemptedRevision.current === status.bootstrap_revision
    ) return

    autoAttemptedRevision.current = status.bootstrap_revision
    void act(
      async () => { await api.initializeDefaultCatalog(status.bootstrap_revision, true) },
      '',
    )
  }, [act, api, status])

  const hasLegacy = status ? legacyHasContent(status) : false
  const revision = status?.report?.catalog_revision ?? 0
  const catalogProblems = status?.report?.problems.filter(
    (problem) => !(problem === 'no_enabled_account' && status.report?.account_count === 0),
  ) ?? []
  const settled = Boolean(
    status
    && status.mode === 'managed'
    && status.running_mode === 'managed'
    && !status.restart_required,
  )
  const emptyWorkspace = Boolean(
    status?.selected_catalog
    && status.report?.account_count === 0
    && !hasLegacy
    && !status.catalog_problem
    && !status.legacy_source_problem,
  )
  const hideBanner = settled || emptyWorkspace

  const prepare = async () => {
    if (!status) return
    const succeeded = await act(
      () => api.initializeDefaultCatalog(status.bootstrap_revision, false).then(() => undefined),
      hasLegacy
        ? '可以查看导入内容了。导入成功前，旧设置继续生效。'
        : '本机账号设置已准备好，下次启动时生效。',
    )
    if (succeeded) onNavigate?.(hasLegacy ? 'settings' : 'accounts')
  }

  const mainContent = () => {
    if (!status) return <div className="setup-copy"><strong>正在读取账号设置…</strong><span>正在检查本机配置。</span></div>
    if (status.catalog_problem) return <div className="setup-copy"><strong>账号设置暂时打不开</strong><span>展开下方「技术细节」查看恢复办法。</span></div>
    if (status.legacy_source_problem) return <div className="setup-copy"><strong>旧设置需要先处理</strong><span>先修好旧设置再导入。</span></div>
    if (!status.selected_catalog) {
      return hasLegacy ? (
        <>
          <div className="setup-copy"><strong>发现旧的邮箱设置</strong><span>先准备一份本机设置，再逐项确认要导入的内容。</span></div>
          <button type="button" className="with-icon" disabled={busy} onClick={() => void prepare()}><Import size={17} aria-hidden="true" />导入旧设置</button>
        </>
      ) : (
        <>
          <div className="setup-copy"><strong>{busy ? '正在准备账号设置…' : '账号存储还没准备好'}</strong><span>这些设置只保存在这台电脑上。</span></div>
          {!busy ? <button type="button" className="with-icon" onClick={() => void prepare()}><Plus size={17} aria-hidden="true" />准备账号设置</button> : null}
        </>
      )
    }
    if (!status.report) return <div className="setup-copy"><strong>账号设置暂时打不开</strong><span>刷新一下，或查看技术细节。</span></div>
    if (status.report.account_count === 0) {
      return hasLegacy ? (
        <>
          <div className="setup-copy"><strong>可以导入旧账号了</strong><span>复制前先确认来源。</span></div>
          <button type="button" className="with-icon" onClick={() => onNavigate?.('settings')}><Import size={17} aria-hidden="true" />查看导入内容</button>
        </>
      ) : (
        <div className="setup-copy"><strong>账号设置已就绪</strong><span>在「简单设置」里填邮箱地址和客户端专用密码就能开始。</span></div>
      )
    }
    if (status.mode === 'legacy') {
      return (
        <>
          <div className="setup-copy"><strong>账号已就绪</strong><span>确认后，邮箱工具下次启动时就用这些账号。</span></div>
          <button type="button" className="with-icon" disabled={busy} onClick={() => void act(
            () => api.selectMode('managed', status.bootstrap_revision, revision),
            '邮箱工具重启后会使用这些账号。',
          )}><Power size={17} aria-hidden="true" />使用这些账号</button>
        </>
      )
    }
    return <div className="setup-copy"><strong>邮箱账号已配置</strong><span>{status.restart_required ? '如果千问办公已经接入了邮箱工具，重启千问办公后生效。' : `${status.report.enabled_account_count} 个账号在用。`}</span></div>
  }

  return (
    <section className="setup-area" aria-label="账号设置状态">
      {!hideBanner ? (
        <div className={`setup-banner${status?.restart_required && status.mode === 'managed' ? ' setup-banner-attention' : ''}`} role="status">
          <span className="setup-indicator" aria-hidden="true" />
          {mainContent()}
        </div>
      ) : null}
      <StatusMessage message={notice} />
      {error && !(error instanceof Error && error.name === 'RevisionConflictError') ? <StatusMessage message={errorMessage(error)} error /> : null}
      <ConflictNotice error={error} onDismiss={() => setError(null)} />
      {catalogProblems.length ? <div className="warning" role="status"><strong>设置需要处理</strong><ul>{catalogProblems.map((problem) => <li key={problem}>{problemMessage(problem)}</li>)}</ul></div> : null}
      {status ? (
        <details className="technical-details">
          <summary>技术细节</summary>
          <div className="technical-grid">
            <dl className="compact-dl">
              <div><dt>下次启动使用</dt><dd>{modeLabel(status.mode)}</dd></div>
              <div><dt>当前在用</dt><dd>{modeLabel(status.running_mode)}</dd></div>
              <div><dt>设置版本</dt><dd>{status.bootstrap_revision}</dd></div>
            </dl>
            {status.selected_catalog ? <p className="bounded-text"><strong>设置文件</strong><br /><code>{status.selected_catalog}</code></p> : null}
            <div className="button-row">
              <button type="button" className="secondary with-icon" disabled={busy} onClick={() => void load()}><RefreshCw size={16} aria-hidden="true" />刷新状态</button>
              {status.mode === 'managed' && hasLegacy ? <button type="button" className="secondary with-icon" disabled={busy} onClick={() => void act(
                () => api.selectMode('legacy', status.bootstrap_revision),
                '重启后会改用旧设置。',
              )}><RotateCcw size={16} aria-hidden="true" />重启后改用旧设置</button> : null}
            </div>
          </div>
        </details>
      ) : null}
    </section>
  )
}
