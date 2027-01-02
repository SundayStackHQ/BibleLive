import type { CSSProperties, RefObject } from 'react'
import { useI18n } from '../shared/i18nContext'
import {
  dbfsToLevel,
  formatPeak,
  MAX_DBFS,
  MIN_DBFS,
  RED_DBFS,
  YELLOW_DBFS,
} from '../shared/levels'
import type { Form, StartError } from './bridge'
import { Choice } from './Choice'
import { formatElapsed } from './elapsed'
import { Icon } from './Icon'
import { hearsSession, type LauncherData } from './launcherReducer'
import { METER_TICKS, speechTargetPosition } from './levelEnvelope'
import { noSignal } from './noSignal'
import { OpenPages } from './OpenPages'
import type { PortConflict } from './usePortCheck'

interface HeroProps {
  waveRef: RefObject<HTMLDivElement>
  data: LauncherData
  pending: 'start' | 'stop' | null
  stopped: boolean
  error?: string
  portConflict: PortConflict | null
  onSession: () => void
  onOperator: () => void
  onDetails: () => void
}

export function Hero({
  waveRef,
  data,
  pending,
  stopped,
  error,
  portConflict,
  onSession,
  onOperator,
  onDetails,
}: HeroProps) {
  const { t } = useI18n()
  const { state, now, audioWasRunning } = data
  const live = state.session === 'live'
  const starting = state.session === 'starting' || pending === 'start'
  const stopping = state.session === 'stopping' || pending === 'stop'
  const canOpen = live && !stopping
  const listening = canOpen && state.audio === 'running'
  // The heading already says the session is running: only the time is added to it.
  const elapsed =
    (starting || live) && state.started_at !== null ? formatElapsed(state.started_at, now) : null
  const status =
    starting || live
      ? t(live ? 'launcher.listening' : 'launcher.startingServices')
      : t(stopping ? 'launcher.stopping' : stopped ? 'launcher.sessionStopped' : 'launcher.ready')
  const warning =
    state.error?.text ||
    (state.server === 'error'
      ? t('launcher.serverError')
      : state.audio === 'error'
        ? t('launcher.audioError')
        : state.audio === 'starting' && audioWasRunning
          ? t('launcher.audioRestarting')
          : state.speech_fallback
            ? t('launcher.speechFallbackWarning')
            : null)

  return (
    <section className="bl-hero" aria-labelledby="bl-session">
      <div className="bl-hero-copy">
        <div className="bl-status-strip">
          <span className="bl-status">
            {listening && <span className="bl-dot" aria-hidden="true" />}
            {elapsed !== null && <span className="bl-sr-only">{t('launcher.sessionTime')}</span>}
            {elapsed ?? status}
          </span>
          {warning ? (
            <span className="bl-warning">
              <span role="status">{warning}</span>
              <button type="button" onClick={onDetails}>
                {/* A port conflict is fixed in the port field, not by reading the log. */}
                {t(state.error?.port != null ? 'launcher.changePort' : 'launcher.showDetails')}
              </button>
            </span>
          ) : portConflict ? (
            <PortWarning conflict={portConflict} />
          ) : null}
        </div>
        <h1 id="bl-session">
          {t(
            stopping
              ? 'launcher.stopping'
              : live
                ? 'launcher.sessionRunning'
                : starting
                  ? 'launcher.sessionStarting'
                  : 'launcher.sessionTitle'
          )}
        </h1>
        {/* Room for the longer text, so Start and Stop never change the page's height. */}
        <p
          className="bl-hero-help"
          data-reserve={t(live ? 'launcher.sessionHelp' : 'launcher.liveHelp')}
        >
          <span>{t(live ? 'launcher.liveHelp' : 'launcher.sessionHelp')}</span>
        </p>
        <div className="bl-actions">
          <button
            type="button"
            className="bl-button bl-primary"
            onClick={onSession}
            disabled={stopping || (pending === 'start' && state.session === 'idle')}
          >
            <span className="bl-play" aria-hidden="true" />
            {t(
              stopping
                ? 'launcher.stopping'
                : live || state.session === 'starting'
                  ? 'launcher.stop'
                  : starting
                    ? 'launcher.starting'
                    : 'launcher.start'
            )}
          </button>
          <button
            type="button"
            className="bl-button bl-hero-secondary"
            disabled={!canOpen}
            onClick={onOperator}
            title={!canOpen ? t('launcher.operatorUnavailable') : undefined}
          >
            <Icon name="external" /> {t('launcher.openOperator')}
          </button>
        </div>
        {error && (
          <p className="bl-hero-error" role="alert">
            {error}
          </p>
        )}
      </div>
      <OpenPages waveRef={waveRef} listening={listening} starting={starting} stopping={stopping} />
    </section>
  )
}

export function PortWarning({ conflict, id }: { conflict: PortConflict; id?: string }) {
  const { t } = useI18n()
  const key = conflict.bibleLive
    ? 'launcher.portBusyBibleLive'
    : conflict.program
      ? 'launcher.portBusyProgram'
      : 'launcher.portBusy'
  const text = t(key, { port: String(Number(conflict.port)), program: conflict.program ?? '' })
  return (
    <span
      className="bl-warning bl-port-warning"
      id={id}
      role={id ? undefined : 'status'}
      title={text}
    >
      {text}
    </span>
  )
}

function MicMeter({
  meterRef,
  measuring,
  quiet,
  meterError,
}: {
  meterRef: RefObject<HTMLDivElement>
  /** False while a session holds the microphone and sends no levels: an unlit bar would
      look like a muted microphone, so only the caption stays, at the same height. */
  measuring: boolean
  quiet: boolean
  meterError: string | null
}) {
  const { t } = useI18n()
  const label = t(measuring ? 'launcher.micLevel' : 'launcher.micInUse')
  const warning = quiet ? t('launcher.noSignal') : meterError
  const details = quiet ? t('launcher.noSignalDetails') : undefined
  const target = t('launcher.speechTarget')
  const { start, end } = speechTargetPosition()
  return (
    <div className="bl-mic-meter" data-measuring={measuring} ref={meterRef}>
      <div className="bl-meter-label">
        <span className="bl-meter-caption" role="status" data-warning={Boolean(warning)}>
          <Icon name={warning ? 'warning' : 'speech'} />
          <span aria-hidden={measuring && !warning} title={details ?? meterError ?? undefined}>
            {warning || label}
          </span>
        </span>
        <span className="bl-meter-readout" aria-hidden="true">
          {formatPeak(0)}
        </span>
      </div>
      {details && (
        <span id="bl-meter-details" hidden>
          {details}
        </span>
      )}
      <span id="bl-meter-target" hidden>
        {target}
      </span>
      <div
        className="bl-meter-track"
        style={
          {
            '--meter-yellow-start': `${dbfsToLevel(YELLOW_DBFS) * 100}%`,
            '--meter-red-start': `${dbfsToLevel(RED_DBFS) * 100}%`,
          } as CSSProperties
        }
        role="meter"
        aria-label={label}
        aria-describedby={details ? 'bl-meter-details bl-meter-target' : 'bl-meter-target'}
        title={target}
        aria-valuemin={MIN_DBFS}
        aria-valuemax={MAX_DBFS}
        aria-valuenow={MIN_DBFS}
        aria-valuetext={t('launcher.meterSilence')}
      >
        <span className="bl-meter-fill" />
        <span className="bl-meter-peak" />
      </div>
      <div
        className="bl-meter-scale"
        aria-hidden="true"
        style={
          {
            '--speech-target-start': `${start}%`,
            '--speech-target-end': `${100 - end}%`,
          } as CSSProperties
        }
      >
        {METER_TICKS.map(({ db, position }) => (
          <span key={db} style={{ left: `${position}%` }}>
            {db}
          </span>
        ))}
      </div>
    </div>
  )
}

interface SetupProps {
  meterRef: RefObject<HTMLDivElement>
  data: LauncherData
  form: Form
  locked: boolean
  canProject: boolean
  error: StartError | null
  onChange: <K extends keyof Form>(key: K, value: Form[K]) => void
  onMicrophone: (device: Form['input_device']) => void
  onRefresh: () => void
  onProjector: () => void
  onIdentify: () => void
  /** The audience QR toggle; absent when the displays cannot show one (no network address). */
  audienceQr?: { shown: boolean; busy: boolean; onToggle: () => void }
}

export function Setup({
  meterRef,
  data,
  form,
  locked,
  canProject,
  error,
  onChange,
  onMicrophone,
  onRefresh,
  onProjector,
  onIdentify,
  audienceQr,
}: SetupProps) {
  const { t } = useI18n()
  const { levels, meter, meterError, now, options } = data
  const problem = error?.field === 'input_device' ? error.text : null
  return (
    <section className="bl-setup" aria-labelledby="bl-setup-heading">
      <div className="bl-section-head">
        <h2 id="bl-setup-heading">{t('launcher.setup')}</h2>
        <button type="button" className="bl-button bl-quiet" disabled={locked} onClick={onRefresh}>
          <Icon name="refresh" /> {t('launcher.refreshDevices')}
        </button>
      </div>
      <div className="bl-sources">
        <Choice
          label={
            <>
              <Icon name="language" /> {t('launcher.spokenLanguage')}
            </>
          }
          value={form.language}
          options={options.language}
          disabled={locked}
          onChange={value => value !== null && onChange('language', value)}
        />
        <div className="bl-mic-field">
          <Choice
            label={
              <>
                <Icon name="mic" /> {t('launcher.microphone')}
              </>
            }
            value={form.input_device}
            options={options.microphone}
            disabled={locked}
            onChange={onMicrophone}
            errorId={problem ? 'bl-input-error' : undefined}
          />
          {problem && (
            <p id="bl-input-error" className="bl-error" role="alert">
              {problem}
            </p>
          )}
        </div>
        <div className="bl-projector-field">
          <Choice
            label={
              <>
                <Icon name="monitor" /> {t('launcher.projector')}
              </>
            }
            value={form.projector_monitor}
            options={options.projector}
            disabled={locked}
            showSelectedTitle
            onChange={value => onChange('projector_monitor', value)}
          />
          <button
            type="button"
            className="bl-button bl-show-projector"
            disabled={!canProject}
            aria-label={t('launcher.showProjector')}
            title={t(canProject ? 'launcher.showProjectorHint' : 'launcher.projectorUnavailable')}
            onClick={onProjector}
          >
            <Icon name="monitor" />
          </button>
          {data.state.has_monitors && (
            <button
              type="button"
              className="bl-button"
              aria-label={t('launcher.identifyScreens')}
              title={t('launcher.identifyScreens')}
              onClick={onIdentify}
            >
              <Icon name="identify" />
            </button>
          )}
          {audienceQr && (
            <button
              type="button"
              className="bl-button"
              disabled={!canProject || audienceQr.busy}
              aria-label={t('launcher.audienceQr')}
              aria-pressed={audienceQr.shown}
              title={t('launcher.audienceQrHint')}
              onClick={audienceQr.onToggle}
            >
              <Icon name="qr" />
            </button>
          )}
        </div>
      </div>
      <MicMeter
        meterRef={meterRef}
        measuring={!locked || (canProject && hearsSession(data))}
        quiet={!locked && noSignal(meter, levels, now)}
        meterError={meter === 'error' ? meterError : null}
      />
    </section>
  )
}
