import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { ApiError } from '../api'
import type { AccountSummary, CatalogTarget, ManagedPolicy } from '../types'
import { createMockApi } from '../test/fakes'
import { detectTier, providerForEmail, SimplePanel, tierRecipients } from './SimplePanel'

const callAt = <T,>(calls: T[], index: number): T => {
  const call = calls[index]
  if (call === undefined) throw new Error(`call ${index} missing`)
  return call
}

const target: CatalogTarget = { expected_bootstrap_revision: 1, expected_catalog: '/private/managed.sqlite3' }

const basePolicy: ManagedPolicy = {
  allowed_mutations: ['draft'],
  revision: 3,
  enable_attachment_download: false,
  enable_attachment_content: false,
  enable_pgp_decryption: false,
  allowed_recipients: ['*'],
  allowed_senders: [],
  report_blocked_mutations: false,
}

const workAccount: AccountSummary = {
  name: 'chenchen',
  email_address: 'chenchen@example.com.cn',
  enabled: true,
  revision: 4,
  has_outgoing: true,
  incoming_binding: 'ACTIVE',
  outgoing_binding: 'ACTIVE',
  allowed_mutations: null,
}

test('company and consumer domains pick the right provider preset', () => {
  expect(providerForEmail('a@example.com.cn')).toBe('tencent-exmail')
  expect(providerForEmail('a@qq.com')).toBe('qq')
  expect(providerForEmail('a@163.com')).toBe('163')
  expect(providerForEmail('a@unknown.example')).toBe('tencent-exmail')
})

test('tiers map to grants and recipient rules exactly', () => {
  expect(detectTier({ ...basePolicy, allowed_mutations: [] }, null)).toBe('readonly')
  expect(detectTier(basePolicy, null)).toBe('draft')
  expect(detectTier({ ...basePolicy, allowed_mutations: ['organize', 'draft'] }, null)).toBe('organize')
  expect(detectTier({ ...basePolicy, allowed_mutations: ['draft', 'organize', 'send'], allowed_recipients: ['*@example.com.cn'] }, 'example.com.cn')).toBe('send')
  // Upstream's all-grants default, or sending to anyone, is not a simple tier.
  expect(detectTier({ ...basePolicy, allowed_mutations: ['draft', 'organize', 'delete', 'send', 'append'] }, 'example.com.cn')).toBeNull()
  expect(detectTier({ ...basePolicy, allowed_mutations: ['draft', 'organize', 'send'], allowed_recipients: ['*'] }, 'example.com.cn')).toBeNull()
  expect(tierRecipients('send', 'example.com.cn', ['*'])).toEqual(['*@example.com.cn'])
  expect(tierRecipients('draft', 'example.com.cn', [])).toEqual(['*'])
})

test('first run: adds the account with one password for both directions, then tests both', async () => {
  const user = userEvent.setup()
  const api = createMockApi()
  vi.mocked(api.policy).mockResolvedValue(basePolicy)
  vi.mocked(api.accounts).mockResolvedValueOnce([]).mockResolvedValue([workAccount])
  render(<SimplePanel api={api} target={target} />)

  await user.type(await screen.findByLabelText('邮箱地址'), 'ChenChen@example.com.cn')
  expect(screen.getByLabelText('邮箱服务商')).toHaveValue('tencent-exmail')
  await user.type(screen.getByLabelText('客户端专用密码'), 'client-secret')
  await user.click(screen.getByRole('button', { name: '保存并测试连接' }))

  await waitFor(() => expect(api.createAccount).toHaveBeenCalledOnce())
  const [input, secrets, revision, sentTarget] = callAt(vi.mocked(api.createAccount).mock.calls, 0)
  expect(input).toMatchObject({
    name: 'chenchen',
    email_address: 'ChenChen@example.com.cn',
    allowed_mutations: null,
    allow_protocol_commands: false,
    drafts_mailbox: 'Drafts',
    sent_folder_name: 'Sent Messages',
    incoming: { host: 'imap.exmail.qq.com', port: 993, use_ssl: true, verify_ssl: true, user_name: 'ChenChen@example.com.cn' },
    outgoing: { host: 'smtp.exmail.qq.com', port: 587, use_ssl: false, start_ssl: true, verify_ssl: true },
  })
  expect(secrets).toEqual({ incoming: 'client-secret', outgoing: 'client-secret' })
  expect(revision).toBe(1)
  expect(sentTarget).toEqual(target)
  await waitFor(() => expect(api.testConnection).toHaveBeenCalledTimes(2))
  const results = await screen.findByRole('list', { name: '连接测试结果' })
  expect(within(results).getByText('收信正常')).toBeInTheDocument()
  expect(within(results).getByText('发信正常')).toBeInTheDocument()
  expect(screen.queryByDisplayValue('client-secret')).not.toBeInTheDocument()
})

test('a rejected login explains the client-specific password', async () => {
  const user = userEvent.setup()
  const api = createMockApi()
  vi.mocked(api.accounts).mockResolvedValue([workAccount])
  vi.mocked(api.policy).mockResolvedValue(basePolicy)
  vi.mocked(api.testConnection).mockResolvedValue({ role: 'incoming', status: 'failed', category: 'authentication_or_provider_rejected', message: 'rejected' })
  render(<SimplePanel api={api} target={target} />)

  await user.click(await screen.findByRole('button', { name: '测试连接' }))
  expect((await screen.findAllByText(/客户端专用密码/, { selector: 'li span' })).length).toBeGreaterThan(0)
})

test('choosing the send tier locks recipients to the company domain and drops overrides', async () => {
  const user = userEvent.setup()
  const api = createMockApi()
  const overridden = { ...workAccount, allowed_mutations: ['draft', 'organize', 'delete', 'send', 'append'] as AccountSummary['allowed_mutations'] }
  vi.mocked(api.accounts).mockResolvedValue([overridden])
  vi.mocked(api.policy).mockResolvedValue(basePolicy)
  vi.mocked(api.updatePolicy).mockImplementation((policy) => Promise.resolve({ ...policy, revision: 4 }))
  vi.mocked(api.account).mockResolvedValue({
    ...overridden,
    full_name: 'Yi Yang',
    save_to_sent: true,
    sent_folder_name: null,
    drafts_mailbox: null,
    allow_protocol_commands: true,
    incoming: { host: 'imap.exmail.qq.com', port: 993, use_ssl: true, start_ssl: false, verify_ssl: true, user_name: 'chenchen@example.com.cn' },
    outgoing: { host: 'smtp.exmail.qq.com', port: 465, use_ssl: true, start_ssl: false, verify_ssl: true, user_name: 'chenchen@example.com.cn' },
    tags: [],
  })
  vi.mocked(api.updateAccount).mockResolvedValue(undefined as never)
  render(<SimplePanel api={api} target={target} />)

  const sendTier = await screen.findByRole('radio', { name: '读信 + 写草稿 + 整理 + 发信' })
  expect(screen.getByText(/只能发给 @example.com.cn 的同事/)).toBeInTheDocument()
  await user.click(sendTier)
  await user.click(screen.getByRole('button', { name: '保存权限' }))

  await waitFor(() => expect(api.updatePolicy).toHaveBeenCalledOnce())
  expect(callAt(vi.mocked(api.updatePolicy).mock.calls, 0)[0]).toMatchObject({
    allowed_mutations: ['draft', 'organize', 'send'],
    allowed_recipients: ['*@example.com.cn'],
    enable_attachment_download: false,
    revision: 3,
  })
  await waitFor(() => expect(api.updateAccount).toHaveBeenCalledOnce())
  expect(callAt(vi.mocked(api.updateAccount).mock.calls, 0)[1]).toMatchObject({ allowed_mutations: null, allow_protocol_commands: false, expected_revision: 4 })
  expect(await screen.findByText('已保存，立即生效。')).toBeInTheDocument()
})

test('the send tier is unavailable until an account exists', async () => {
  const api = createMockApi()
  vi.mocked(api.policy).mockResolvedValue(basePolicy)
  render(<SimplePanel api={api} target={target} />)

  expect(await screen.findByRole('radio', { name: '读信 + 写草稿 + 整理 + 发信' })).toBeDisabled()
  expect(screen.getByRole('radio', { name: '读信 + 写草稿（推荐）' })).toBeChecked()
})

test('a customised policy is flagged instead of being shown as a tier', async () => {
  const api = createMockApi()
  render(<SimplePanel api={api} target={target} />) // fakes use upstream's all-grants policy

  expect(await screen.findByText(/在高级设置里单独改过/)).toBeInTheDocument()
  expect(screen.getAllByRole('radio').every((radio) => !(radio as HTMLInputElement).checked)).toBe(true)
})

test('shows the attachment folder but no way to add the connector yourself', async () => {
  const user = userEvent.setup()
  const api = createMockApi()
  vi.mocked(api.policy).mockResolvedValue(basePolicy)
  render(<SimplePanel api={api} target={target} />)

  expect(await screen.findByText('C:/Users/demo/Documents/AI邮件附件')).toBeInTheDocument()
  // The company publishes the QwenWork connector; employees must not add it themselves.
  expect(screen.queryByText(/接进千问办公|STDIO|mcp-email-server/)).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: /创建并打开/ }))
  expect(api.openAttachmentFolder).toHaveBeenCalledOnce()
  expect(await screen.findByText('已打开文件夹。')).toBeInTheDocument()
})

test('a duplicate nickname falls back to the full address', async () => {
  const user = userEvent.setup()
  const api = createMockApi()
  vi.mocked(api.policy).mockResolvedValue(basePolicy)
  vi.mocked(api.createAccount)
    .mockRejectedValueOnce(new ApiError(400, 'account_name_exists', 'exists'))
    .mockResolvedValueOnce({ incoming: { state: 'active', revision: 2, cleanup_required: 0 }, outgoing: null })
  render(<SimplePanel api={api} target={target} />)

  await user.type(await screen.findByLabelText('邮箱地址'), 'a@example.com.cn')
  await user.type(screen.getByLabelText('客户端专用密码'), 'pw')
  await user.click(screen.getByRole('button', { name: '保存并测试连接' }))

  await waitFor(() => expect(api.createAccount).toHaveBeenCalledTimes(2))
  expect(callAt(vi.mocked(api.createAccount).mock.calls, 1)[0].name).toBe('a@example.com.cn')
})
