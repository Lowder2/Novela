import { useEffect, useRef, useState } from 'react';
import { api, errorMessage, streamApproval, type Chapter, type ChapterSummary, type Model } from './api';
import { completionBudgetLabel, previewCostLabel } from './CompletionBudget';

export type VisualImage = { id: string; name: string; label: string; mime: string; width: number; height: number;
  bytes: number; sha256: string; embedded_metadata: boolean; relative_path?: string;
  sent_sha256?: string; sent_width?: number; sent_height?: number; sent_bytes?: number };

export type AnalysisPreview = { approval_id: string; provider_url: string; model: string; structured?: boolean;
  warning?: string; warnings?: string[]; response_label?: string; images?: VisualImage[]; state_chapter_id?: string | null;
  request_preview: object; max_completion_tokens: number | null; estimated_cost_usd: number | null;
  max_cost_usd: number | null; estimated_input_tokens: number; estimated_text_tokens?: number; estimated_image_tokens?: number };
export type AnalysisResult<T> = { run_id: string; status: string; started_at?: string; proposals: T[]; estimated_cost_usd: number | null;
  usage?: Record<string, number | null>; error?: { message: string } | null; format_version?: number; discarded?: number;
  state_chapter_id?: string | null; rejected?: { original: string; reason: string }[] };

export function useProfileAnalysis<T>(workspaceId: string, completionSettingsKey: string, catalog?: Model[] | null) {
  const [refreshed, setModels] = useState<Model[]>();
  const models = refreshed ?? catalog ?? [];
  const [prepared, setPrepared] = useState<{ value: AnalysisPreview; settingsKey: string }>();
  const [result, setResult] = useState<AnalysisResult<T>>();
  const [issue, setIssue] = useState('');
  const [busy, setBusy] = useState(false);
  const [runId, setRunId] = useState('');
  const [activeRequest, setActiveRequest] = useState<AnalysisPreview>();
  const [stopping, setStopping] = useState(false);
  const controller = useRef<AbortController>(null);
  const preview = prepared?.settingsKey === completionSettingsKey ? prepared.value : undefined;

  useEffect(() => () => controller.current?.abort(), [workspaceId]);
  function setPreview(value: AnalysisPreview | undefined) {
    setPrepared(value ? { value, settingsKey: completionSettingsKey } : undefined);
  }
  async function act(task: () => Promise<void>) {
    setBusy(true); setIssue('');
    try { await task(); } catch (error) { setIssue(errorMessage(error)); }
    finally { setBusy(false); }
  }
  async function loadModels() {
    await act(async () => {
      setPreview(undefined);
      setModels((await api<{ models: Model[] }>('/models/refresh', {}, workspaceId)).models);
    });
  }
  async function prepare(path: string, options: object | (() => Promise<object>)) {
    await act(async () => {
      setPreview(undefined); setResult(undefined);
      setPreview(await api<AnalysisPreview>(path, typeof options === 'function' ? await options() : options, workspaceId));
    });
  }
  async function approve() {
    if (!preview || controller.current) return;
    const approval = preview.approval_id;
    setActiveRequest(preview);
    setPreview(undefined);
    const abort = new AbortController();
    controller.current = abort;
    await act(async () => {
      try {
        await streamApproval<AnalysisResult<T>>('/character-analysis', approval, workspaceId, abort.signal, event => {
          if (event.kind === 'start') setRunId(event.data.run_id);
          if (event.kind === 'done') {
            setIssue('');
            setResult(event.data);
          }
        });
      } finally {
        setRunId('');
        setActiveRequest(undefined);
        setStopping(false);
        controller.current = null;
      }
    });
  }
  async function cancel() {
    const activeController = controller.current;
    if (!activeController || !runId || stopping) return;
    setStopping(true);
    setIssue('');
    try {
      await api('/generations/' + runId + '/cancel', {}, workspaceId);
    } catch (error) {
      if (controller.current !== activeController) return;
      setStopping(false);
      setIssue(errorMessage(error));
    }
  }
  return { models, preview, result, issue, busy, runId, activeRequest, stopping,
    loadModels, prepare, approve, cancel, setPreview, setIssue, act };
}

export function AnalysisRequest({ value, sendLabel, onSend, onDiscard, sendDisabled }: {
  value: AnalysisPreview; sendLabel: string; onSend: () => void; onDiscard: () => void; sendDisabled?: boolean;
}) {
  return <div className="notice">
    <p>{value.provider_url} · {value.model} · {value.response_label ?? (value.structured ? 'JSON schema' : 'JSON instructions')}</p>
    <p>Text estimate {(value.estimated_text_tokens ?? value.estimated_input_tokens).toLocaleString()} tokens
      {value.estimated_image_tokens != null && <> · Image estimate {value.estimated_image_tokens.toLocaleString()} tokens
        · {value.estimated_input_tokens.toLocaleString()} estimated input tokens total</>}
      {' · '}{completionBudgetLabel(value.max_completion_tokens)}</p>
    <p className="hint">{previewCostLabel(value.max_completion_tokens, value.estimated_cost_usd, value.max_cost_usd)}</p>
    {value.warnings?.map(warning => <p className="hint" key={warning}>{warning}</p>)}
    <details className="optional" open><summary>Outgoing request</summary>
      <pre className="bible-source-text">{JSON.stringify(value.request_preview, null, 2)}</pre>
    </details>
    <div className="actions"><button className="primary" disabled={sendDisabled} onClick={onSend}>{sendLabel}</button>
      <button onClick={onDiscard}>Discard preview</button></div>
  </div>;
}

type TextProfileProposal = { field: string; value: string; evidence: string; scope: string; group: string;
  source: string; speaker: string };

export function AnalysisUsage({ result }: { result: AnalysisResult<unknown> }) {
  return <>
    {result.usage?.prompt_tokens != null && <> · {result.usage.prompt_tokens.toLocaleString()} reported input tokens</>}
    {result.usage?.image_tokens != null && <> ({result.usage.image_tokens.toLocaleString()} reported image tokens)</>}
    {result.usage?.completion_tokens != null && <> · {result.usage.completion_tokens.toLocaleString()} output tokens</>}
    {result.usage?.reasoning_tokens != null && <> ({result.usage.reasoning_tokens.toLocaleString()} reasoning)</>}
    {result.estimated_cost_usd != null && <> · Estimated USD {result.estimated_cost_usd.toFixed(8)}</>}
  </>;
}

export function TextProfileAnalysis({ path, original, chapters, workspaceId, completionSettingsKey, onUse }: {
  path: string; original: string; chapters: ChapterSummary[]; workspaceId: string; completionSettingsKey: string;
  onUse: (item: TextProfileProposal) => void;
}) {
  const analysis = useProfileAnalysis<TextProfileProposal>(workspaceId, completionSettingsKey);
  const [model, setModel] = useState('');
  const [chapter, setChapter] = useState('');
  const [source, setSource] = useState(original);
  const [speaker, setSpeaker] = useState('');
  const [span, setSpan] = useState<[number, number]>([0, 0]);
  const [applied, setApplied] = useState<number[]>([]);
  function discard() { analysis.setPreview(undefined); }
  return <details className="optional">
    <summary>Suggest profile fields</summary>
    <p className="hint">Select an excerpt. Approving the preview sends that excerpt to your chosen provider for extraction.</p>
    {analysis.issue && <p role="alert">{analysis.issue}</p>}
    <fieldset disabled={analysis.busy}>
      <label>Source <select value={chapter} onChange={event => {
        const next = event.target.value;
        setChapter(next); setSpan([0, 0]); discard();
        if (!next) setSource(original);
        else void analysis.act(async () => {
          setSource('');
          const data = await api<Chapter>('/chapters/' + encodeURIComponent(next), undefined, workspaceId);
          if (data.manuscript.metadata.canon_status !== 'canonical') throw new Error('Choose a canonical chapter.');
          setSource(data.manuscript.body);
        });
      }}>
        <option value="">Character original</option>
        {chapters.map(item => <option value={item.id} key={item.id}>{item.title}</option>)}
      </select></label>
      {chapter && <label>Speaker or viewpoint <input value={speaker} onChange={event => {
        setSpeaker(event.target.value); discard();
      }} /></label>}
      <label>Select passage <textarea readOnly value={source} rows={6}
        onSelect={event => {
          const { value, selectionStart, selectionEnd } = event.currentTarget;
          setSpan([Array.from(value.slice(0, selectionStart)).length, Array.from(value.slice(0, selectionEnd)).length]);
          discard();
        }} /></label>
      <button onClick={() => void analysis.loadModels()}>Load analysis models</button>
      <label>Analysis model <select value={model} onChange={event => { setModel(event.target.value); discard(); }}>
        <option value="">Select a model</option>
        {analysis.models.filter(item => item.offline !== true).map(item => <option key={item.id} value={item.id}>{item.id}</option>)}
      </select></label>
      <button disabled={!model || span[0] === span[1] || (!!chapter && !speaker.trim())} onClick={() => {
        setApplied([]);
        void crypto.subtle.digest('SHA-256', new TextEncoder().encode(source)).then(buffer =>
          analysis.prepare('/character-analysis/text/preview', {
            path, model, chapter_id: chapter || null, speaker, start: span[0], end: span[1],
            source_sha256: Array.from(new Uint8Array(buffer), byte => byte.toString(16).padStart(2, '0')).join(''),
          })).catch(error => analysis.setIssue(errorMessage(error)));
      }}>Preview selected text analysis</button>
      {analysis.preview && <AnalysisRequest value={analysis.preview} onSend={() => void analysis.approve()}
        onDiscard={discard} sendLabel="Approve and send selected text" />}
    </fieldset>
    {analysis.runId && <button type="button" disabled={analysis.stopping} onClick={() => void analysis.cancel()}>
      {analysis.stopping ? 'Stopping profile analysis…' : 'Stop profile analysis'}
    </button>}
    {analysis.result && <>
      <p role="status">{analysis.result.status} {analysis.result.error?.message}<AnalysisUsage result={analysis.result} /></p>
      {analysis.result.proposals.map((item, index) => <div className="notice" key={index}>
        <p>{item.field} · {item.scope.replaceAll('_', ' ')} · {item.speaker || item.source}</p>
        <p>{item.value}</p><blockquote>{item.evidence}</blockquote>
        <button disabled={applied.includes(index)} onClick={() => {
          onUse(item); setApplied([...applied, index]);
        }}>Use as proposed field</button>
      </div>)}
    </>}
  </details>;
}
