/** Conversations a backend holds with this harness through `hiveloom serve`. */
import { useEffect, useState } from 'react'
import { api } from '../api'
import type { ServedMessage, ServedSession } from '../types'
import { Label, when } from './common'

export function ServedSessions({ harnessId, onOpenRun }: { harnessId: string; onOpenRun: (id: string) => void }) {
  const [sessions, setSessions] = useState<ServedSession[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.sessions(harnessId).then(setSessions, (exc) => setError(String(exc)))
  }, [harnessId])

  if (error) return <div className="copilot-error">{error}</div>
  if (!sessions.length) return null
  return (
    <section className="use-api">
      <Label>Conversations from your backend</Label>
      <div className="autopilot-cases">
        {sessions.map((session) => (
          <Session key={session.session_id} harnessId={harnessId} session={session} onOpenRun={onOpenRun} />
        ))}
      </div>
    </section>
  )
}

function Session({
  harnessId,
  session,
  onOpenRun,
}: {
  harnessId: string
  session: ServedSession
  onOpenRun: (id: string) => void
}) {
  const [messages, setMessages] = useState<ServedMessage[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  return (
    <details
      onToggle={(event) => {
        if (!event.currentTarget.open) return
        api.sessionMessages(harnessId, session.session_id).then(setMessages, (exc) => setError(String(exc)))
      }}
    >
      <summary title={session.session_id}>
        <span className="ellipsis">{session.first_message || session.external_id || session.session_id}</span>
        <em>
          {session.messages} {session.messages === 1 ? 'message' : 'messages'} · {when(session.updated_at)}
        </em>
      </summary>
      {error && <div className="copilot-error">{error}</div>}
      {messages?.map((message) => (
        <div className="served-message" key={message.message_id}>
          <Label>{message.role === 'user' ? 'Your backend' : 'Harness'}</Label>
          <pre className="canvas-output">{message.content}</pre>
          {message.role === 'assistant' && message.run_id && (
            <button className="v-btn v-btn-ghost v-btn-sm" onClick={() => onOpenRun(message.run_id!)}>
              <i className="ph ph-path" /> Open trace
            </button>
          )}
        </div>
      ))}
    </details>
  )
}
