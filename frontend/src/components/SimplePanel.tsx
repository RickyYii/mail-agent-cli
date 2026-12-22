import { useCallback, useEffect, useState } from 'react'
import { Check, FolderOpen, KeyRound, Mail, PlugZap, RefreshCw, ShieldCheck, X } from 'lucide-react'

import { ApiError, type ManagementApi } from '../api'
import type {
  AccountDetails,
  AccountInput,
  AccountSummary,
  AssistantInfo,
  BindingRole,
  CatalogTarget,
  ConnectivityResult,
  Endpoint,
  ManagedPolicy,
  MutationClass,
} from '../types'

// ---------------------------------------------------------------- providers

export interface MailProvider {
  id: string
  label: string
  incoming: string
  outgoing: string
  outgoingPort: number
  outgoingStartTls?: boolean
  /** Fixed folder names for servers that do not mark Drafts/Sent with IMAP SPECIAL-USE. */
  draftsMailbox?: string
  sentFolder?: string
  passwordHelp: string
}

const TENCENT_EXMAIL: MailProvider = {
  id: 'tencent-exmail',
  label: '腾讯企业邮箱',
  incoming: 'imap.exmail.qq.com',
  outgoing: 'smtp.exmail.qq.com',
  // 587 + STARTTLS: verified 2026-12-06. Port 465 failed behind a local proxy that 587 passes.
  outgoingPort: 587,
  outgoingStartTls: true,
  // The server lists these folders without \Drafts / \Sent flags, so name them explicitly.
  draftsMailbox: 'Drafts',
  sentFolder: 'Sent Messages',
  passwordHelp: '在企业邮箱网页版的「设置」里先开启 IMAP/SMTP 服务。开了微信安全登录的，要在「邮箱绑定」或「安全设置」里生成客户端专用密码填在这里，不能用平时的登录密码。',
}

export const PROVIDERS: MailProvider[] = [
  TENCENT_EXMAIL,
  {
    id: 'aliyun-qiye',
    label: '阿里企业邮箱',
    incoming: 'imap.qiye.aliyun.com',
    outgoing: 'smtp.qiye.aliyun.com',
    outgoingPort: 465,
    passwordHelp: '在企业邮箱网页版的「设置」里开启 IMAP/SMTP；开了二次验证的要用三方客户端安全密码。',
  },
  {
    id: 'netease-qiye',
    label: '网易企业邮箱',
    incoming: 'imap.qiye.163.com',
    outgoing: 'smtp.qiye.163.com',
    outgoingPort: 465,
    passwordHelp: '在企业邮箱网页版的「设置」里开启 IMAP/SMTP；开了安全登录的要用客户端授权密码。',
  },
  {
    id: 'qq',
    label: 'QQ 邮箱',
    incoming: 'imap.qq.com',
    outgoing: 'smtp.qq.com',
    outgoingPort: 465,
    passwordHelp: '在 QQ 邮箱「设置 → 账号」里开启 IMAP/SMTP 服务，填生成的授权码，不是 QQ 密码。',
  },
  {
    id: '163',
    label: '网易 163 邮箱',
    incoming: 'imap.163.com',
    outgoing: 'smtp.163.com',
    outgoingPort: 465,
    passwordHelp: '在 163 邮箱「设置 → POP3/SMTP/IMAP」里开启 IMAP/SMTP，填授权码，不是登录密码。',
  },
]

const DOMAIN_PROVIDERS: Record<string, string> = {
  'qq.com': 'qq',
  'foxmail.com': 'qq',
  '163.com': '163',
}

export const providerForEmail = (emailAddress: string): string => {
  const domain = emailAddress.trim().toLowerCase().split('@')[1] ?? ''
  return DOMAIN_PROVIDERS[domain] ?? 'tencent-exmail'
}

const endpoint = (host: string, port: number, userName: string, startTls = false): Endpoint => ({
  host,
  port,
  user_name: userName,
  use_ssl: !startTls,
  start_ssl: startTls,
  verify_ssl: true,
})

const accountNameFor = (emailAddress: string): string => {
  const local = emailAddress.trim().toLowerCase().split('@', 1)[0] ?? ''
  return local.replace(/[^a-z0-9._-]/g, '') || 'work'
}

export const newAccountInput = (emailAddress: string, fullName: string, provider: MailProvider, name: string): AccountInput => {
  const address = emailAddress.trim()
  return {
    allowed_mutations: null,
    drafts_mailbox: provider.draftsMailbox ?? null,
    allow_protocol_commands: false,
    name,
    full_name: fullName.trim() || address,
    email_address: address,
    save_to_sent: true,
    sent_folder_name: provider.sentFolder ?? null,
    incoming: endpoint(provider.incoming, 993, address),
    outgoing: endpoint(provider.outgoing, provider.outgoingPort, address, provider.outgoingStartTls === true),
    tags: [],
  }
}

// -------------------------------------------------------------------- tiers

export type TierId = 'readonly' | 'draft' | 'organize' | 'send'

interface Tier {
  id: TierId
  title: string
  recommended?: boolean
  grants: MutationClass[]
  summary: string
  can: string[]
  cannot: string[]
}

export const TIERS: Tier[] = [
  {
    id: 'readonly',
    title: '只读',
    grants: [],
    summary: 'AI 只能搜索和阅读邮件，不改动邮箱里的任何东西。',
    can: ['搜索、阅读邮件'],
    cannot: ['存草稿', '标记、移动邮件', '发信'],
  },
  {
    id: 'draft',
    title: '读信 + 写草稿',
    recommended: true,
    grants: ['draft'],
    summary: 'AI 帮你起草回信，存进邮箱草稿箱；你检查过再自己点发送。',
    can: ['搜索、阅读邮件', '把写好的信存进草稿箱'],
    cannot: ['标记、移动邮件', '直接发信'],
  },
  {
    id: 'organize',
    title: '读信 + 写草稿 + 整理',
    grants: ['draft', 'organize'],
    summary: '在上一档基础上，AI 还能帮你标已读、加星标、打标签、归档、移到别的文件夹。',
    can: ['搜索、阅读邮件', '把写好的信存进草稿箱', '标已读、星标、标签、归档、移动'],
    cannot: ['直接发信'],
  },
  {
    id: 'send',
    title: '读信 + 写草稿 + 整理 + 发信',
    grants: ['draft', 'organize', 'send'],
    summary: 'AI 可以直接把信发出去，但只能发给公司内部的同事。',
    can: ['上一档的全部', '直接发信、回复、转发（只限公司内部）'],
    cannot: ['发给公司外部的地址', '草稿也只能写给公司内部'],
  },
]

const sameSet = (left: readonly string[], right: readonly string[]): boolean =>
  left.length === right.length && left.every((item) => right.includes(item))

export const internalRecipients = (domain: string): string[] => [`*@${domain}`]

export const tierRecipients = (tier: TierId, domain: string | null, current: string[]): string[] => {
  if (tier === 'send') return domain ? internalRecipients(domain) : []
  if (tier === 'readonly') return current
  return ['*']
}

export const detectTier = (policy: ManagedPolicy, domain: string | null): TierId | null => {
  const grants = policy.allowed_mutations
  if (grants.length === 0) return 'readonly'
  if (sameSet(grants, ['draft']) && sameSet(policy.allowed_recipients, ['*'])) return 'draft'
  if (sameSet(grants, ['draft', 'organize']) && sameSet(policy.allowed_recipients, ['*'])) return 'organize'
  if (domain && sameSet(grants, ['draft', 'organize', 'send']) && sameSet(policy.allowed_recipients, internalRecipients(domain))) return 'send'
  return null
}

// ------------------------------------------------------------------ errors

const ZH_ERRORS: Record<string, string> = {
  account_name_exists: '这个账号昵称已经被占用了。',
  catalog_unavailable: '账号设置暂时打不开，关掉页面重新运行设置程序再试。',
  catalog_not_configured: '账号存储还没准备好，刷新页面再试。',
  conflict: '设置刚在别的窗口里改过了，页面已刷新，请再操作一次。',
  credential_store_unavailable: '本机密码存储不可用，检查一下设置文件夹的访问权限。',
  invalid_request: '填的内容有误，请检查后再试。',
  invalid_input: '填的内容有误，请检查后再试。',
  origin_rejected: '这个页面不能修改设置，请关掉后重新打开设置程序。',
  host_rejected: '页面地址不对，请关掉后重新打开设置程序。',
  session_required: '设置页已过期，请关掉页面，重新运行设置程序。',
}

export const zhError = (error: unknown): string => {
  if (error instanceof ApiError) return ZH_ERRORS[error.category] ?? `操作没有完成（${error.category}），请重试。`
  if (error instanceof Error) return error.message
  return '出了点问题，请重试。'
}

const CONNECTION_FAILURES: Record<string, string> = {
  authentication_or_provider_rejected: '邮箱拒绝了登录：检查密码，企业邮箱一般要填「客户端专用密码」，不是网页登录密码；还要确认已开启 IMAP/SMTP 服务。',
  timeout: '连接超时。检查网络，确认邮箱已开启 IMAP/SMTP 服务。',
  credential_unavailable: '还没保存密码，或本机读不到已保存的密码。',
  tls_or_connection_failed: '连不上邮箱服务器或加密连接失败，检查服务器地址和网络。',
  endpoint_unavailable: '这个账号没配置对应的服务器（收信或发信），到高级设置里看一下。',
}

const connectionText = (result: ConnectivityResult): string => {
  if (result.status === 'ok') return result.role === 'incoming' ? '收信正常' : '发信正常'
  const reason = (result.category && CONNECTION_FAILURES[result.category]) ?? '连接失败，检查服务器地址、密码和网络。'
  return `${result.role === 'incoming' ? '收信' : '发信'}失败：${reason}`
}

// --------------------------------------------------------------- component

type Results = Partial<Record<BindingRole, ConnectivityResult>>

function ConnectionResults({ results }: { results: Results }) {
  const entries = (['incoming', 'outgoing'] as BindingRole[]).flatMap((role) => results[role] ? [results[role]] : [])
  if (!entries.length) return null
  return (
    <ul className="simple-results" aria-label="连接测试结果">
      {entries.map((result) => (
        <li key={result.role} className={result.status === 'ok' ? 'result-ok' : 'result-failed'}>
          {result.status === 'ok' ? <Check size={16} aria-hidden="true" /> : <X size={16} aria-hidden="true" />}
          <span>{connectionText(result)}</span>
        </li>
      ))}
    </ul>
  )
}

export function SimplePanel({ api, target, onChanged, onAdvanced }: {
  api: ManagementApi
  target: CatalogTarget
  onChanged?: () => void
  onAdvanced?: () => void
}) {
  const [loaded, setLoaded] = useState(false)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [accounts, setAccounts] = useState<AccountSummary[]>([])
  const [policy, setPolicy] = useState<ManagedPolicy | null>(null)
  const [catalogRevision, setCatalogRevision] = useState(1)
  const [assistant, setAssistant] = useState<AssistantInfo | null>(null)

  // Step 1
  const [emailAddress, setEmailAddress] = useState('')
  const [providerId, setProviderId] = useState('tencent-exmail')
  const [providerTouched, setProviderTouched] = useState(false)
  const [fullName, setFullName] = useState('')
  const [secret, setSecret] = useState('')
  const [accountBusy, setAccountBusy] = useState(false)
  const [accountError, setAccountError] = useState<unknown>(null)
  const [results, setResults] = useState<Results>({})
  const [changingPassword, setChangingPassword] = useState(false)

  // Step 2
  const [tier, setTier] = useState<TierId | null>(null)
  const [attachmentContent, setAttachmentContent] = useState(false)
  const [policyBusy, setPolicyBusy] = useState(false)
  const [policyNotice, setPolicyNotice] = useState('')
  const [policyError, setPolicyError] = useState<unknown>(null)
  const [folderNotice, setFolderNotice] = useState('')

  const account = accounts.find((item) => item.enabled) ?? accounts[0] ?? null
  const domain = account ? account.email_address.split('@')[1]?.toLowerCase() ?? null : null
  const provider = PROVIDERS.find((item) => item.id === providerId) ?? TENCENT_EXMAIL

  const load = useCallback(async () => {
    try {
      const [accountList, currentPolicy, status, info] = await Promise.all([api.accounts(), api.policy(), api.status(), api.assistant()])
      const first = accountList.find((item) => item.enabled) ?? accountList[0] ?? null
      const firstDomain = first ? first.email_address.split('@')[1]?.toLowerCase() ?? null : null
      setAccounts(accountList)
      setPolicy(currentPolicy)
      setTier(detectTier(currentPolicy, firstDomain))
      setAttachmentContent(currentPolicy.enable_attachment_content)
      setCatalogRevision(status.report?.catalog_revision ?? 1)
      setAssistant(info)
      setLoadError(null)
      setLoaded(true)
      return true
    } catch (caught) {
      setLoadError(caught)
      return false
    }
  }, [api])

  useEffect(() => { void load() }, [load])

  const runTests = async (name: string, hasOutgoing: boolean): Promise<Results> => {
    const roles: BindingRole[] = hasOutgoing ? ['incoming', 'outgoing'] : ['incoming']
    const next: Results = {}
    for (const role of roles) {
      try {
        next[role] = await api.testConnection(name, role, target)
      } catch (caught) {
        next[role] = { role, status: 'failed', category: null, message: zhError(caught) }
      }
    }
    setResults(next)
    return next
  }

  const createAccount = async () => {
    setAccountBusy(true)
    setAccountError(null)
    setResults({})
    const baseName = accountNameFor(emailAddress)
    try {
      let name = baseName
      try {
        await api.createAccount(newAccountInput(emailAddress, fullName, provider, name), { incoming: secret, outgoing: secret }, catalogRevision, target)
      } catch (caught) {
        if (!(caught instanceof ApiError && caught.category === 'account_name_exists')) throw caught
        name = emailAddress.trim().toLowerCase().replace(/[^a-z0-9._@-]/g, '')
        const status = await api.status()
        await api.createAccount(newAccountInput(emailAddress, fullName, provider, name), { incoming: secret, outgoing: secret }, status.report?.catalog_revision ?? catalogRevision, target)
      }
      setSecret('')
      await load()
      onChanged?.()
      await runTests(name, true)
    } catch (caught) {
      setAccountError(caught)
    } finally {
      setSecret('')
      setAccountBusy(false)
    }
  }

  const changePassword = async () => {
    if (!account) return
    setAccountBusy(true)
    setAccountError(null)
    setResults({})
    try {
      let details: AccountDetails = await api.account(account.name)
      await api.setCredential(account.name, 'incoming', secret, details.revision, target)
      if (details.outgoing) {
        details = await api.account(account.name)
        await api.setCredential(account.name, 'outgoing', secret, details.revision, target)
      }
      setSecret('')
      setChangingPassword(false)
      await load()
      onChanged?.()
      await runTests(account.name, account.has_outgoing)
    } catch (caught) {
      setAccountError(caught)
    } finally {
      setSecret('')
      setAccountBusy(false)
    }
  }

  const savePolicy = async () => {
    if (!policy || !tier) return
    setPolicyBusy(true)
    setPolicyNotice('')
    setPolicyError(null)
    try {
      const chosen = TIERS.find((item) => item.id === tier)
      if (!chosen) return
      const saved = await api.updatePolicy({
        ...policy,
        allowed_mutations: [...chosen.grants],
        allowed_recipients: tierRecipients(tier, domain, policy.allowed_recipients),
        enable_attachment_content: attachmentContent,
        enable_attachment_download: false,
      }, target)
      // Accounts follow this page: drop per-account overrides made in advanced settings.
      for (const item of accounts.filter((summary) => summary.allowed_mutations != null)) {
        const details = await api.account(item.name)
        await api.updateAccount(item.name, {
          allowed_mutations: null,
          drafts_mailbox: details.drafts_mailbox ?? null,
          allow_protocol_commands: false,
          name: details.name,
          full_name: details.full_name,
          email_address: details.email_address,
          save_to_sent: details.save_to_sent,
          sent_folder_name: details.sent_folder_name,
          incoming: details.incoming,
          outgoing: details.outgoing,
          tags: details.tags,
          expected_revision: details.revision,
        }, target)
      }
      setPolicy(saved)
      setPolicyNotice('已保存，立即生效。')
      await load()
      onChanged?.()
    } catch (caught) {
      setPolicyError(caught)
      if (caught instanceof ApiError && caught.status === 409) await load()
    } finally {
      setPolicyBusy(false)
    }
  }

  if (!loaded) {
    return (
      <section aria-label="简单设置">
        {loadError ? (
          <div className="panel action-stack">
            <p className="message message-error" role="alert">{zhError(loadError)}</p>
            <button type="button" className="secondary with-icon" onClick={() => void load()}><RefreshCw size={16} aria-hidden="true" />重新读取</button>
          </div>
        ) : <p role="status">正在读取设置…</p>}
      </section>
    )
  }

  const savedTier = policy ? detectTier(policy, domain) : null
  const dirty = tier !== savedTier || (policy !== null && attachmentContent !== policy.enable_attachment_content)

  return (
    <section aria-labelledby="simple-heading" className="simple">
      <div className="page-heading">
        <h1 id="simple-heading">邮箱助手设置</h1>
        <p className="lede">两步：连上邮箱，选 AI 能做什么。所有设置只存在这台电脑上，AI 碰不到你的密码。</p>
      </div>

      {/* ---------------------------------------------------------- step 1 */}
      <section className="panel simple-step" aria-labelledby="step-account">
        <div className="step-head"><span className="step-no" aria-hidden="true">1</span><div><h2 id="step-account">连上你的邮箱</h2><p className="hint">只要邮箱地址和客户端专用密码，服务器地址会自动填好。</p></div></div>

        {account && !changingPassword ? (
          <div className="simple-account">
            <div className="account-identity"><span className="account-avatar" aria-hidden="true"><Mail size={18} /></span><div><strong>{account.email_address}</strong><p className="hint">{account.enabled ? '已连接' : '已暂停（到高级设置里重新启用）'}{accounts.length > 1 ? `；另有 ${accounts.length - 1} 个账号在高级设置里` : ''}</p></div></div>
            <div className="button-row">
              <button type="button" className="secondary with-icon" disabled={accountBusy} onClick={() => void (async () => { setAccountBusy(true); try { await runTests(account.name, account.has_outgoing) } finally { setAccountBusy(false) } })()}><PlugZap size={16} aria-hidden="true" />{accountBusy ? '正在测试…' : '测试连接'}</button>
              <button type="button" className="secondary with-icon" disabled={accountBusy} onClick={() => { setChangingPassword(true); setResults({}) }}><KeyRound size={16} aria-hidden="true" />更换密码</button>
            </div>
          </div>
        ) : null}

        {account && changingPassword ? (
          <form className="simple-form" onSubmit={(event) => { event.preventDefault(); void changePassword() }}>
            <p>给 <strong>{account.email_address}</strong> 换一个新的客户端专用密码。</p>
            <label htmlFor="simple-new-secret">新的客户端专用密码</label>
            <input id="simple-new-secret" type="password" autoComplete="new-password" value={secret} onChange={(event) => setSecret(event.target.value)} required />
            <div className="button-row form-actions">
              <button className="with-icon" disabled={accountBusy}><KeyRound size={16} aria-hidden="true" />{accountBusy ? '正在保存…' : '保存并测试'}</button>
              <button type="button" className="secondary" onClick={() => { setChangingPassword(false); setSecret('') }}>取消</button>
            </div>
          </form>
        ) : null}

        {!account ? (
          <form className="simple-form" onSubmit={(event) => { event.preventDefault(); void createAccount() }}>
            <div className="form-grid">
              <div className="field">
                <label htmlFor="simple-email">邮箱地址</label>
                <input id="simple-email" type="email" value={emailAddress} placeholder="name@company.com" onChange={(event) => {
                  setEmailAddress(event.target.value)
                  if (!providerTouched) setProviderId(providerForEmail(event.target.value))
                }} required maxLength={320} autoComplete="email" inputMode="email" autoCapitalize="none" spellCheck={false} />
              </div>
              <div className="field">
                <label htmlFor="simple-provider">邮箱服务商</label>
                <select id="simple-provider" value={providerId} onChange={(event) => { setProviderTouched(true); setProviderId(event.target.value) }}>
                  {PROVIDERS.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
                </select>
              </div>
              <div className="field">
                <label htmlFor="simple-secret">客户端专用密码</label>
                <input id="simple-secret" type="password" autoComplete="current-password" value={secret} onChange={(event) => setSecret(event.target.value)} required />
              </div>
              <div className="field">
                <label htmlFor="simple-name">你的姓名（发信时显示，可不填）</label>
                <input id="simple-name" value={fullName} onChange={(event) => setFullName(event.target.value)} maxLength={200} autoComplete="name" />
              </div>
            </div>
            <p className="hint simple-help">{provider.passwordHelp}</p>
            <p className="hint">收信服务器 {provider.incoming}:993，发信服务器 {provider.outgoing}:{provider.outgoingPort}，都走加密连接。地址不一样的话到高级设置里改。</p>
            <div className="button-row form-actions"><button className="with-icon" disabled={accountBusy}><Mail size={16} aria-hidden="true" />{accountBusy ? '正在连接…' : '保存并测试连接'}</button></div>
          </form>
        ) : null}

        {accountError ? <p className="message message-error" role="alert">{zhError(accountError)}</p> : null}
        <ConnectionResults results={results} />
      </section>

      {/* ---------------------------------------------------------- step 2 */}
      <section className="panel simple-step" aria-labelledby="step-permission">
        <div className="step-head"><span className="step-no" aria-hidden="true">2</span><div><h2 id="step-permission">AI 能对邮箱做什么</h2><p className="hint">随时可以回来改，保存后立即生效。拿不准就选「推荐」那一档。</p></div></div>

        {savedTier === null && policy ? <p className="message" role="status">当前权限在高级设置里单独改过，不属于下面任何一档。选一档保存后，会以这里为准。</p> : null}

        <div className="tier-list" role="radiogroup" aria-label="权限档位">
          {TIERS.map((item) => {
            const disabled = item.id === 'send' && !domain
            return (
              <label key={item.id} className={`tier${tier === item.id ? ' tier-selected' : ''}${disabled ? ' tier-disabled' : ''}`}>
                <input type="radio" name="tier" value={item.id} aria-label={item.recommended ? `${item.title}（推荐）` : item.title} aria-describedby={`tier-${item.id}-summary`} checked={tier === item.id} disabled={disabled} onChange={() => setTier(item.id)} />
                <span className="tier-body">
                  <span className="tier-title">{item.title}{item.recommended ? <span className="status-pill">推荐</span> : null}</span>
                  <span className="tier-summary" id={`tier-${item.id}-summary`}>{item.id === 'send' && domain ? `AI 可以直接把信发出去，但只能发给 @${domain} 的同事。` : item.summary}</span>
                  <span className="tier-lists">
                    <span className="tier-can">{item.can.map((text) => <span key={text}><Check size={14} aria-hidden="true" />{text}</span>)}</span>
                    <span className="tier-cannot">{item.cannot.map((text) => <span key={text}><X size={14} aria-hidden="true" />{text}</span>)}</span>
                  </span>
                  {disabled ? <span className="hint">先完成第 1 步连上邮箱，才能选这一档。</span> : null}
                </span>
              </label>
            )
          })}
        </div>

        <label className="field-checkbox simple-check"><input type="checkbox" checked={attachmentContent} onChange={(event) => setAttachmentContent(event.target.checked)} /> 允许 AI 读取邮件附件的内容（PDF、表格、图片等）</label>

        {assistant?.outbound_attachment_dir ? (
          <div className="folder-note">
            <FolderOpen size={18} aria-hidden="true" />
            <div>
              <strong>AI 要给信带附件，只能从这个文件夹里拿：</strong>
              <code>{assistant.outbound_attachment_dir}</code>
              <span className="hint">想让 AI 发某个文件，先把文件放进去。电脑上的其他文件 AI 拿不到。</span>
            </div>
            <button type="button" className="secondary with-icon" onClick={() => void (async () => {
              setFolderNotice('')
              try {
                await api.openAttachmentFolder()
                setFolderNotice('已打开文件夹。')
                setAssistant(await api.assistant())
              } catch (caught) { setFolderNotice(zhError(caught)) }
            })()}><FolderOpen size={16} aria-hidden="true" />{assistant.outbound_attachment_dir_exists ? '打开文件夹' : '创建并打开'}</button>
          </div>
        ) : <p className="hint">这台电脑关闭了发信附件，AI 不能给信带附件。</p>}
        {folderNotice ? <p className="hint" role="status">{folderNotice}</p> : null}

        <details className="setup-details simple-never">
          <summary><ShieldCheck size={16} aria-hidden="true" /> 这里不提供的功能</summary>
          <div className="details-body">
            <ul>
              <li>永久删除邮件</li>
              <li>把附件存到电脑上的任意位置</li>
              <li>导入邮件、原始协议命令</li>
            </ul>
            <p className="hint">确实需要的话，请 IT 在高级设置里单独打开。</p>
          </div>
        </details>

        <div className="button-row form-actions">
          <button type="button" className="with-icon" disabled={policyBusy || !tier || !dirty} onClick={() => void savePolicy()}><ShieldCheck size={16} aria-hidden="true" />{policyBusy ? '正在保存…' : dirty ? '保存权限' : '已保存'}</button>
        </div>
        {policyNotice ? <p className="message" role="status">{policyNotice}</p> : null}
        {policyError ? <p className="message message-error" role="alert">{zhError(policyError)}</p> : null}
      </section>

      <p className="hint simple-advanced">IT 或需要更细设置的同事：<button type="button" className="text-button" onClick={onAdvanced}>打开高级设置</button></p>
    </section>
  )
}
