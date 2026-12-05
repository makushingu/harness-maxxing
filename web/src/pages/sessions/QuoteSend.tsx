// "Send to a session" of the Quote pill: the selected text goes into the composer of another session (as a quote, with
// whatever was already typed there), which then opens. Also used for a quoted file (`📎 /abs/path`) and a passage of a
// document of the file viewer. Nothing is sent: the person writes their message there.
import * as React from 'react'
import { useNavigate } from 'react-router'
import { useSessions } from '@/lib/queries'
import { useT } from '@/i18n'
import { Button, Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, Label } from '@/components/ui'
import { Combobox } from '@/components/ui/combobox'
import { cn } from '@/lib/utils'
import { QuotedFile } from './QuotedFile'
import { seedComposer } from './store'
import { QUOTE_BAR, quotedFile } from './util'

/** `onSent`: after the target session opened (the file viewer closes itself there). */
export function QuoteSendDialog({ text, from, onClose, onSent }: { text: string | null; from: string; onClose: () => void; onSent?: () => void }) {
  const t = useT()
  const navigate = useNavigate()
  const { data: sessions } = useSessions(undefined, false, text != null)
  const recent = React.useMemo(() => [...(sessions || [])].filter((s) => s.id !== from).sort((a, b) => b.updated - a.updated), [sessions, from])
  const [target, setTarget] = React.useState('')
  React.useEffect(() => {
    if (text == null) setTarget('')
  }, [text])
  const go = () => {
    if (!target || text == null) return
    seedComposer(target, { text: '', quotes: [text], attachments: [] })
    onClose()
    navigate(`/sessions/${target}`, { state: { mxPushed: true } })
    onSent?.()
  }
  return (
    <Dialog open={text != null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="md:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t('sessions.quote.sendTitle')}</DialogTitle>
          <DialogDescription>{t('sessions.quote.sendDesc')}</DialogDescription>
        </DialogHeader>
        {text != null && quotedFile(text) ? (
          <div className={cn('pl-2', QUOTE_BAR)}>
            <QuotedFile path={quotedFile(text)!} className="pr-2" />
          </div>
        ) : (
          <blockquote className={cn('max-h-32 overflow-auto pl-3 text-[13px] whitespace-pre-wrap text-muted-foreground', QUOTE_BAR)}>{text}</blockquote>
        )}
        <div className="flex flex-col gap-1.5">
          <Label>{t('sessions.quote.session')}</Label>
          <Combobox
            value={target}
            onChange={setTarget}
            options={() => recent.map((s) => ({ value: s.id, label: s.title || s.id, hint: s.path }))}
            labelOf={(v) => recent.find((s) => s.id === v)?.title || ''}
            placeholder={t('sessions.quote.pick')}
            searchPlaceholder={t('sessions.quote.search')}
          />
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button onClick={go} disabled={!target}>
            {t('sessions.quote.sendGo')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
