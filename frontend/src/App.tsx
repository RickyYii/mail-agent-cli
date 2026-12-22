import { useEffect, useMemo, useState } from 'react'
import { AtSign, LogOut, Mail, Settings2, Sparkles } from 'lucide-react'

import type { ManagementApi } from './api'
import type { CatalogTarget, ManagementStatus } from './types'
import { AccountsPanel } from './components/AccountsPanel'
import { errorMessage } from './components/Feedback'
import { SettingsPanel } from './components/SettingsPanel'
import { SimplePanel } from './components/SimplePanel'
import { StatusPanel } from './components/StatusPanel'

type View = 'simple' | 'accounts' | 'settings'

const legacyHasContent = (status: ManagementStatus | null): boolean => Boolean(
  status?.legacy_source
  && (
    status.legacy_source.account_count > 0
    || status.legacy_source.unsupported_provider_count > 0
    || status.legacy_source.policy_customized
  ),
)

export function App({ api, bootstrapToken }: { api: ManagementApi; bootstrapToken: string | null }) {
  const [auth, setAuth] = useState<'loading' | 'ready' | 'failed' | 'logged-out'>('loading')
  const [authError, setAuthError] = useState('')
  const [view, setView] = useState<View>('simple')
  const [loggingOut, setLoggingOut] = useState(false)
  const [managementStatus, setManagementStatus] = useState<ManagementStatus | null>(null)
  const [statusRefreshKey, setStatusRefreshKey] = useState(0)
  const [catalogRevisionHint, setCatalogRevisionHint] = useState<{ workspace: string; revision: number } | null>(null)

  useEffect(() => {
    let active = true
    void (async () => {
      try {
        if (bootstrapToken) await api.exchangeBootstrap(bootstrapToken)
        else await api.session()
        if (active) setAuth('ready')
      } catch (error) {
        if (active) {
          setAuthError(errorMessage(error))
          setAuth('failed')
        }
      }
    })()
    return () => { active = false }
  }, [api, bootstrapToken])

  const selectedCatalog = managementStatus?.selected_catalog ?? null
  const selectedBootstrapRevision = managementStatus?.bootstrap_revision ?? null
  const catalogTarget = useMemo<CatalogTarget | null>(() => selectedCatalog && selectedBootstrapRevision !== null
    ? {
        expected_bootstrap_revision: selectedBootstrapRevision,
        expected_catalog: selectedCatalog,
      }
    : null, [selectedBootstrapRevision, selectedCatalog])
  const workspaceKey = catalogTarget
    ? `${catalogTarget.expected_bootstrap_revision}:${catalogTarget.expected_catalog}`
    : 'unavailable'
  const activeRevisionHint = catalogRevisionHint?.workspace === workspaceKey
    ? catalogRevisionHint.revision
    : null

  if (auth === 'loading') return <main className="centered"><div className="spinner" aria-hidden="true" /><p role="status">正在建立本机设置会话…</p></main>
  if (auth === 'failed') return <main className="centered"><section className="auth-card" role="alert"><p className="eyebrow">会话不可用</p><h1>请重新打开设置页</h1><p>{authError}</p><p>这个链接只能用一次。关掉这个标签页，重新运行 <code>mcp-email-server ui</code>（或双击桌面上的「邮箱助手设置」）。</p></section></main>
  if (auth === 'logged-out') return <main className="centered"><section className="auth-card"><p className="eyebrow">会话已结束</p><h1>已退出</h1><p>本机设置会话已失效，可以直接关掉这个标签页。</p></section></main>

  const catalogReady = Boolean(catalogTarget && managementStatus?.report)
  const notifyConfigurationChanged = () => setStatusRefreshKey((current) => current + 1)

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">跳到正文</a>
      <header className="topbar">
        <div className="brand"><span className="brand-mark" aria-hidden="true"><AtSign size={19} strokeWidth={2.3} /></span><div><strong>邮箱助手</strong><span>本机设置</span></div></div>
        <div className="local-badge"><span aria-hidden="true" /> 仅本机可用</div>
        <button type="button" className="secondary with-icon" disabled={loggingOut} onClick={() => {
          setLoggingOut(true)
          void api.logout().finally(() => { setAuth('logged-out'); setLoggingOut(false) })
        }}><LogOut size={16} aria-hidden="true" />{loggingOut ? '正在退出…' : '退出'}</button>
      </header>
      <nav className="primary-nav" aria-label="设置分区">
        <button type="button" className="with-icon" aria-current={view === 'simple' ? 'page' : undefined} onClick={() => setView('simple')}><Sparkles size={17} aria-hidden="true" />简单设置</button>
        <button type="button" className="with-icon" aria-current={view === 'accounts' ? 'page' : undefined} onClick={() => setView('accounts')}><Mail size={17} aria-hidden="true" />高级：账号</button>
        <button type="button" className="with-icon" aria-current={view === 'settings' ? 'page' : undefined} onClick={() => setView('settings')}><Settings2 size={17} aria-hidden="true" />高级：权限与帮助</button>
      </nav>
      <main id="main-content" className="content">
        <StatusPanel
          api={api}
          refreshKey={statusRefreshKey}
          catalogRevisionHint={activeRevisionHint}
          onStatusChange={setManagementStatus}
          onNavigate={(next) => setView(next === 'accounts' ? 'simple' : next)}
        />
        {view !== 'simple' ? <p className="advanced-note">高级设置给 IT 和熟悉邮箱配置的同事用，界面是英文的。日常只用「简单设置」就够了。</p> : null}
        {catalogReady && catalogTarget ? (
          view === 'simple'
            ? <SimplePanel key={workspaceKey} api={api} target={catalogTarget} onChanged={notifyConfigurationChanged} onAdvanced={() => setView('accounts')} />
            : view === 'accounts'
            ? <AccountsPanel key={workspaceKey} api={api} target={catalogTarget} onChanged={notifyConfigurationChanged} />
            : <SettingsPanel
                key={workspaceKey}
                api={api}
                target={catalogTarget}
                hasLegacySource={legacyHasContent(managementStatus)}
                onChanged={notifyConfigurationChanged}
                onPolicyRevision={(revision) => setCatalogRevisionHint({ workspace: workspaceKey, revision })}
              />
        ) : null}
      </main>
      <footer><span>这个页面只管设置，不能读邮件。</span><span>只在这台电脑上可用</span></footer>
    </div>
  )
}
