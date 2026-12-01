// Voice tab of the Local models page: the voice models Harness itself runs on this server - dictation (faster-whisper:
// the mic, Telegram voice notes, the voice mode) and reading aloud (Piper: Listen, voice replies). Used by Harness only,
// not served with the API key; set up here, chosen and tuned in Settings -> Voice. Voice models found on a served
// server (LocalAI's whisper, for example) are listed under them.
import { Link } from 'react-router'
import { Download, Settings2 } from 'lucide-react'
import { useT } from '@/i18n'
import { useInstallHarnessVoice } from '@/lib/queries'
import type { LocalModelsStatus } from '@/lib/types'
import { Badge, Button, StatusDot } from '@/components/ui'
import { SettingsCard } from '@/pages/settings/sections/ui'

function State({ ok, text }: { ok: boolean; text: string }) {
  return (
    <span className="flex items-center gap-2 text-[13px] text-muted-foreground">
      <StatusDot tone={ok ? 'ok' : 'idle'} /> {text}
    </span>
  )
}

export function VoicePanel({ st }: { st: LocalModelsStatus }) {
  const t = useT()
  const install = useInstallHarnessVoice()
  const d = st.voice?.dictation
  const r = st.voice?.reading
  const served = (st.models || []).filter((m) => m.kind === 'voice')
  const settings = (
    <Button size="sm" variant="outline" asChild>
      <Link to="/settings/voice"><Settings2 /> {t('local.voice.settings')}</Link>
    </Button>
  )
  const dictRunning = d?.install?.state === 'running'
  const readRunning = r?.install?.state === 'running'
  return (
    <div className="grid gap-4">
      <p className="text-[13px] text-muted-foreground">{t('local.voice.intro')}</p>
      <SettingsCard
        title={t('local.voice.dictation')}
        description={t('local.voice.dictationDesc')}
        actions={<State ok={!!d?.installed} text={d?.installed ? (d.engine === 'local' ? t('local.voice.inUse') : t('local.voice.installedNotUsed')) : t('local.engine.missing')} />}
      >
        <div className="grid gap-3" data-testid="local-voice-dictation">
          {d?.installed ? (
            <div className="divide-y">
              {d.models.filter((m) => m.present).map((m) => (
                <div key={m.id} className="flex flex-wrap items-center gap-3 py-2 text-[13px]">
                  <span className="font-mono">whisper {m.id}</span>
                  {d.model === m.id && <Badge variant="muted">{t('local.voice.chosen')}</Badge>}
                  {d.loaded === m.id && <Badge variant="success">{t('local.models.loaded')}</Badge>}
                  <span className="flex-1 text-[12px] text-muted-foreground">{m.size_mb} MB</span>
                </div>
              ))}
              {!d.models.some((m) => m.present) && <p className="py-2 text-[13px] text-muted-foreground">{t('local.voice.noModel')}</p>}
            </div>
          ) : (
            <div>
              <Button size="sm" disabled={install.isPending || dictRunning} onClick={() => install.mutate('dictation')} data-testid="local-voice-install-dictation">
                <Download /> {dictRunning ? t('local.voice.installing') : t('local.voice.install')}
              </Button>
            </div>
          )}
          <div>{settings}</div>
        </div>
      </SettingsCard>
      <SettingsCard
        title={t('local.voice.reading')}
        description={t('local.voice.readingDesc')}
        actions={<State ok={!!r?.ready} text={r?.ready ? t('local.voice.ready') : t('local.engine.missing')} />}
      >
        <div className="grid gap-3" data-testid="local-voice-reading">
          {r?.voices.length ? (
            <div className="flex flex-wrap gap-2">
              {r.voices.map((v) => (
                <Badge key={v.id} variant="muted">{v.name}{v.lang ? ` · ${v.lang}` : ''}</Badge>
              ))}
            </div>
          ) : (
            <div>
              <Button size="sm" disabled={install.isPending || readRunning} onClick={() => install.mutate('reading')} data-testid="local-voice-install-reading">
                <Download /> {readRunning ? t('local.voice.installing') : t('local.voice.install')}
              </Button>
            </div>
          )}
          <div>{settings}</div>
        </div>
      </SettingsCard>
      {served.length > 0 && (
        <SettingsCard title={t('local.voice.served')} description={t('local.voice.servedDesc')}>
          <div className="divide-y">
            {served.map((m) => (
              <div key={m.id} className="flex flex-wrap items-center gap-3 py-2 text-[13px]">
                <span className="font-mono">{m.id}</span>
                <Badge variant="muted">{m.source}</Badge>
              </div>
            ))}
          </div>
        </SettingsCard>
      )}
    </div>
  )
}
