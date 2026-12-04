/** The shell's mount point for Search all chats.
 *
 *  The dialog's code is fetched when it is first opened, so it stays out of the
 *  first load. It is kept mounted after that, so closing it still plays the
 *  dialog's own exit. */
import { lazy, Suspense, useState } from 'react'

import { useGlobalChatSearchOpen } from './globalChatSearchStore'

const GlobalChatSearchDialog = lazy(() => import('./GlobalChatSearchDialog'))

export default function GlobalChatSearchHost() {
  const open = useGlobalChatSearchOpen()
  const [opened, setOpened] = useState(open)
  if (open && !opened) setOpened(true)
  return opened ? <Suspense fallback={null}><GlobalChatSearchDialog /></Suspense> : null
}
