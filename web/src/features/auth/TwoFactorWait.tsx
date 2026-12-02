import * as React from 'react'
import { Send } from 'lucide-react'
import { pollTwoFactor } from '@/lib/queries'
import { errorMessage, isApiError } from '@/lib/api'
import { useT } from '@/i18n'
import { Button, Checkbox, CodeBlock, FormField, Input, Label, Spinner } from '@/components/ui'
import type { TwoFactorChallenge } from '@/lib/types'

const POLL_MS = 1500

/** Waits for Allow in Telegram (polling) or the code of the message typed by hand.
 *  `onDone(null)` = approved; `onDone(message)` = denied / expired / cancelled (message to show, or ''). */
export function TwoFactorWait({ challenge, trustOption = false, onDone }: { challenge: TwoFactorChallenge; trustOption?: boolean; onDone: (error: string | null) => void }) {
  const t = useT()
  const [left, setLeft] = React.useState(challenge.expires_in)
  const [code, setCode] = React.useState('')
  const [codeError, setCodeError] = React.useState<string | null>(null)
  const [checking, setChecking] = React.useState(false)
  const [trust, setTrust] = React.useState(true)
  const trustRef = React.useRef(trust)
  trustRef.current = trust
  const done = React.useRef(false)
  // a typed code: the poll waits while it is checked, and a poll failure answered after it was typed is ignored (the
  // server used the request for the code: the poll would say "expired" before the code's own "approved"). A poll that
  // says "approved" always wins: the server already consumed the request and set the cookie, the code would get "expired".
  const typing = React.useRef(false)
  const typed = React.useRef(0)
  const deadline = React.useRef(Date.now() + challenge.expires_in * 1000)
  const finish = React.useCallback(
    (err: string | null) => {
      if (done.current) return
      done.current = true
      onDone(err)
    },
    [onDone],
  )
  const outcome = React.useCallback(
    (e: unknown) => {
      if (isApiError(e, 'denied')) finish(t('twofa.denied'))
      else if (isApiError(e, 'expired')) finish(t('twofa.expired'))
      else return false
      return true
    },
    [finish, t],
  )

  React.useEffect(() => {
    let stop = false
    let timer: ReturnType<typeof setTimeout>
    const tick = async () => {
      const seen = typed.current
      if (!typing.current) {
        try {
          const r = await pollTwoFactor(challenge.challenge, undefined, trustRef.current)
          if (r.status === 'approved') return finish(null)
          if (typed.current === seen) {
            if (typeof r.expires_in === 'number') {
              setLeft(r.expires_in)
              deadline.current = Date.now() + r.expires_in * 1000
            }
          }
        } catch (e) {
          if (typed.current === seen) {
            if (outcome(e)) return
            // signed out meanwhile, or the server keeps failing past the end of the request: the wait ends
            if (isApiError(e, 'auth_required')) return finish(errorMessage(e))
            if (Date.now() > deadline.current + 2 * POLL_MS) return finish(t('twofa.expired'))
          }
        }
      }
      if (!stop && !done.current) timer = setTimeout(tick, POLL_MS)
    }
    timer = setTimeout(tick, POLL_MS)
    const clock = setInterval(() => setLeft((s) => Math.max(0, s - 1)), 1000)
    return () => {
      stop = true
      clearTimeout(timer)
      clearInterval(clock)
    }
  }, [challenge.challenge, finish, outcome, t])

  // what answers this request: the Telegram message (older servers say nothing), an authenticator app
  const telegram = !challenge.methods || challenge.methods.includes('telegram')
  const app = !!challenge.methods?.includes('totp')

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    // 6 digits (Telegram or app), or a recovery code (16 letters and digits)
    const c = /[a-z]/i.test(code) ? code.replace(/[\s-]/g, '') : code.replace(/\D/g, '')
    if (c.length !== 6 && c.length !== 16) return setCodeError(t('twofa.codeLength'))
    setChecking(true)
    setCodeError(null)
    typing.current = true
    typed.current += 1
    try {
      const r = await pollTwoFactor(challenge.challenge, c, trust)
      if (r.status === 'approved') finish(null)
    } catch (err) {
      if (!outcome(err)) setCodeError(isApiError(err, 'bad_code') ? t('twofa.badCode') : isApiError(err, 'codes_paused') ? t('twofa.codesPaused') : errorMessage(err))
      setCode('')
    } finally {
      typing.current = false
      setChecking(false)
    }
  }

  const mm = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`
  return (
    <div className="grid gap-5">
      {telegram && (
        <div className="flex gap-3 rounded-lg border bg-muted p-4 text-sm">
          <Send className="mt-0.5 size-5 shrink-0 text-primary" />
          <div className="grid gap-1">
            <p className="font-medium">{t('twofa.check')}</p>
            <p className="text-[13px] text-muted-foreground">{t('twofa.checkDesc')}</p>
            <p className="flex items-center gap-2 text-[13px] text-muted-foreground" aria-live="polite">
              <Spinner className="size-3.5" /> {t('twofa.waiting', { time: mm })}
            </p>
          </div>
        </div>
      )}
      <form onSubmit={submit} className="grid gap-3" noValidate>
        <FormField label={t(telegram ? 'twofa.code' : 'twofa.appCode')} hint={app ? t(telegram ? 'twofa.appHint' : 'twofa.recHint') : undefined} error={codeError || undefined}>
          <Input
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/[^a-z\d -]/gi, '').slice(0, 24))}
            inputMode={app ? 'text' : 'numeric'}
            autoCapitalize="off"
            autoCorrect="off"
            spellCheck={false}
            autoComplete="one-time-code"
            autoFocus={!telegram}
            placeholder="123456"
            className="font-mono tracking-widest"
          />
        </FormField>
        {trustOption && (
          <Label className="gap-2 font-normal pointer-coarse:min-h-10">
            <Checkbox checked={trust} onCheckedChange={(v) => setTrust(v === true)} /> {t('twofa.trust')}
          </Label>
        )}
        <div className="flex gap-2">
          <Button type="submit" loading={checking} className="flex-1">
            {t('twofa.verify')}
          </Button>
          <Button type="button" variant="ghost" onClick={() => finish('')}>
            {t('common.cancel')}
          </Button>
        </div>
      </form>
      <details className="text-[13px] text-muted-foreground">
        <summary className="cursor-pointer list-none text-center hover:text-foreground pointer-coarse:flex pointer-coarse:min-h-10 pointer-coarse:items-center pointer-coarse:justify-center">{t(telegram ? 'twofa.noAnswer' : 'twofa.noCode')}</summary>
        <div className="mt-3 grid gap-2">
          <p>{t('twofa.noAnswerHelp')}</p>
          <CodeBlock inline code="maxxing 2fa off" />
        </div>
      </details>
    </div>
  )
}
