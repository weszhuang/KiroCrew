/**
 * A hook can be limited to one bot or one folder: the row says where it runs, and
 * the form sends the scope it shows.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'

const createHook = vi.fn(async (_body: object) => ({ ok: true }))
const hooksResponse = {
  hooks: [
    {
      id: 'h1', name: 'guard', event: 'PreToolUse', matcher: 'execute_bash', matcher_mode: 'glob',
      command: 'python3 guard.py', skills: [], timeout: 30, enabled: true,
      last_run: 0, last_status: '', last_error: '', run_count: 0,
      scope_bot: 'm-1', scope_folder: '/work/repo',
    },
    {
      id: 'h2', name: 'orphan', event: 'PreToolUse', matcher: '', matcher_mode: 'glob',
      command: 'true', skills: [], timeout: 30, enabled: true,
      last_run: 0, last_status: '', last_error: '', run_count: 0,
      scope_bot: 'm-gone', scope_folder: '',
    },
    {
      id: 'h3', name: 'everywhere', event: 'PreToolUse', matcher: '', matcher_mode: 'glob',
      command: 'true', skills: [], timeout: 30, enabled: true,
      last_run: 0, last_status: '', last_error: '', run_count: 0,
    },
  ],
  bots: [{ id: 'm-1', name: 'Ray Bot' }],
}

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'hooks') return vi.fn(async () => hooksResponse)
      if (prop === 'createHook') return createHook
      return vi.fn().mockResolvedValue({})
    },
  }),
}))

vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'acp',
    capabilities: { hooks: false },
    labels: { hooksSection: 'Provider hooks' },
    fetchProviderHooks: () => Promise.resolve({}),
  }),
}))

import HooksPage from '../pages/HooksPage'

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  createHook.mockClear()
})

describe('hooks page — scope', () => {
  it('names where each row runs: the bot and folder, a removed bot, or all chats', async () => {
    renderPage()
    await screen.findByText('guard')
    const cell = (name: string) => screen.getByText(name).closest('tr')!.querySelector('[data-testid="hook-scope"]')!.textContent
    // Either scope fires the hook, so the cell joins them with the "either" form.
    expect(cell('guard')).toBe(i18nT('pages.hooksPage.scope_either', {
      bot: i18nT('pages.hooksPage.scope_bot_tasks', { name: 'Ray Bot' }), folder: '/work/repo',
    }))
    // A bot that was deleted is not shown as every chat.
    expect(cell('orphan')).toContain(i18nT('pages.hooksPage.scope_removed_bot'))
    expect(cell('everywhere')).toBe(i18nT('pages.hooksPage.scope_all_chats'))
    // On a phone the same value sits on one line under the name, whole in its title.
    const narrow = screen.getByText('guard').closest('tr')!.querySelector('[data-testid="hook-scope-narrow"]')!
    expect(narrow.getAttribute('title')).toBe(cell('guard'))
    expect(narrow.className).toContain('truncate')
  })

  it('with a bot and a folder, the picker shows that either one fires the hook', async () => {
    renderPage()
    const row = (await screen.findByText('guard')).closest('tr')!
    fireEvent.keyDown(row.querySelector('button[aria-label="' + i18nT('pages.hooksPage.more_actions') + '"]')!, { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    const either = i18nT('pages.hooksPage.scope_either', {
      bot: i18nT('pages.hooksPage.scope_bot_tasks', { name: 'Ray Bot' }), folder: '/work/repo',
    })
    const picker = await screen.findByLabelText(i18nT('pages.hooksPage.scope_bot'))
    expect(picker.textContent).toBe(either)
    // Clearing the folder leaves the bot alone in the shown value.
    fireEvent.change(screen.getByLabelText(i18nT('pages.hooksPage.scope_folder')), { target: { value: '' } })
    expect(picker.textContent).toBe(i18nT('pages.hooksPage.scope_bot_tasks', { name: 'Ray Bot' }))
  })

  it('sends the folder typed into the form', async () => {
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: '+ New Hook' }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.hook_name')), { target: { value: 'g' } })
    fireEvent.change(screen.getByLabelText(i18nT('pages.hooksPage.command')), { target: { value: 'true' } })
    fireEvent.change(screen.getByLabelText(i18nT('pages.hooksPage.scope_folder')), { target: { value: ' /work/repo ' } })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.save') }))
    await waitFor(() => expect(createHook).toHaveBeenCalled())
    expect(createHook.mock.calls[0][0]).toMatchObject({ scope_bot: '', scope_folder: '/work/repo' })
  })
})
