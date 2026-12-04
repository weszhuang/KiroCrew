import { requestMessageJump } from '../../lib/pendingMessageJump'
import type { AppDispatch, RootState } from '../../store'
import { resumeFromHistory } from '../../store/chatSlice'

/** The `?msg=` / `?mid=` a message link carried, as the page captured them at mount.
 *  Kept apart from the refs the transcript jumps clear after 5 s, because the
 *  closed-chat notice that offers Resume shows after that. */
export interface LinkJump {
  ts: string
  mid?: string
}

/**
 * Resume the closed chat a link named (the notice's Resume action), then ask the
 * chat page to scroll to the message that link pointed at, as Search all chats
 * does after its own resume. The page's mount-time `?msg=` capture is spent by
 * the time the notice shows, so the jump is requested from a separate capture.
 * Nothing is requested when the resume failed or the user switched away first.
 */
export function resumeClosedLink(
  dispatch: AppDispatch,
  getState: () => RootState,
  closed: { key: string; title: string },
  jump: LinkJump | null,
): void {
  dispatch(resumeFromHistory({ key: closed.key, title: closed.title })).unwrap().then(payload => {
    if (!jump || !payload.ok || getState().chat.activeSlot !== payload.key) return
    requestMessageJump({ slotKey: payload.key, ts: jump.ts, mid: jump.mid })
  }, () => {})
}
