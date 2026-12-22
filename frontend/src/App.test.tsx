import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { App } from './App'
import { createMockApi } from './test/fakes'

test('exchanges bootstrap and opens the simplified Chinese setup first', async () => {
  const api = createMockApi()
  render(<App api={api} bootstrapToken="one-time" />)

  expect(await screen.findByRole('heading', { name: '邮箱助手设置' })).toBeInTheDocument()
  expect(api.exchangeBootstrap).toHaveBeenCalledWith('one-time')
  expect(api.session).not.toHaveBeenCalled()
  const navigation = screen.getByRole('navigation', { name: '设置分区' })
  expect(within(navigation).getAllByRole('button').map((button) => button.textContent)).toEqual([
    '简单设置', '高级：账号', '高级：权限与帮助',
  ])
  expect(screen.queryByRole('button', { name: 'Credentials' })).not.toBeInTheDocument()
})

test('reload resumes a cookie session and keeps the upstream advanced pages reachable', async () => {
  const user = userEvent.setup()
  const api = createMockApi()
  render(<App api={api} bootstrapToken={null} />)

  await screen.findByRole('heading', { name: '邮箱助手设置' })
  expect(api.session).toHaveBeenCalledOnce()

  await user.click(screen.getByRole('button', { name: '高级：账号' }))
  expect(await screen.findByRole('heading', { name: 'Email accounts' })).toBeInTheDocument()
  expect(screen.getByText(/高级设置给 IT/)).toBeInTheDocument()

  await user.click(screen.getByRole('button', { name: '高级：权限与帮助' }))
  expect(await screen.findByRole('heading', { name: 'Settings & help' })).toBeInTheDocument()
  expect(screen.getByText('Sending & attachment safety')).toBeInTheDocument()
  expect(screen.getByText('Troubleshooting')).toBeInTheDocument()
  expect(api.previewImport).not.toHaveBeenCalled()
})

test('logout invalidates the UI session and removes settings controls', async () => {
  const user = userEvent.setup()
  const api = createMockApi()
  render(<App api={api} bootstrapToken={null} />)

  await user.click(await screen.findByRole('button', { name: '退出' }))

  await waitFor(() => expect(api.logout).toHaveBeenCalledOnce())
  expect(await screen.findByRole('heading', { name: '已退出' })).toBeInTheDocument()
  expect(screen.queryByRole('navigation', { name: '设置分区' })).not.toBeInTheDocument()
})

test('shows bounded recovery guidance when bootstrap is stale', async () => {
  const api = createMockApi()
  vi.mocked(api.exchangeBootstrap).mockRejectedValue(new Error('The launch link is invalid or expired.'))
  render(<App api={api} bootstrapToken="stale" />)

  expect(await screen.findByRole('heading', { name: '请重新打开设置页' })).toBeInTheDocument()
  expect(screen.queryByRole('navigation', { name: '设置分区' })).not.toBeInTheDocument()
})
