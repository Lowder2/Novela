import { useEffect, useState } from 'react';
import { api } from './api';
import { encodeFile } from './BibleImport';
import { AnalysisRequest, useProfileAnalysis, type AnalysisResult, type VisualImage } from './ProfileAnalysis';
import type { Profile, ProfileDetails } from './CharacterProfile';

type Action = 'keep' | 'proposed' | 'variant' | 'edit' | 'dismiss';
type Observation = {
  field: string; value: string; evidence: string; image_id: string; image_label: string; image_sha256: string;
  visibility: 'visible' | 'uncertain' | 'obscured'; existing: string[]; group: string;
  review?: { decision: Action; value: string; reviewed_at: string; image_sha256: string; source: string; run_id: string };
};
type Choice = { index: number; action: Action; edited_value: string };
const actions: Record<Action, string> = {
  keep: 'Keep existing', proposed: 'Use as proposed change', variant: 'Save as variant', edit: 'Edit', dismiss: 'Dismiss',
};
const imagesRoute = '/character-images';
const analysisRoute = '/character-analysis/visual';

function Thumbnail({ path, image, workspaceId }: { path: string; image: VisualImage; workspaceId: string }) {
  const url = '/api' + imagesRoute + '/content/' + encodeURIComponent(image.id) +
    '?path=' + encodeURIComponent(path) + '&workspace_id=' + encodeURIComponent(workspaceId) +
    '&sha256=' + encodeURIComponent(image.sha256);
  return <figure className="visual-reference">
    <img src={url} alt={image.label || image.name} />
    <figcaption>{image.label || image.name} · {image.width} × {image.height}<br />
      <small>{image.mime} · {image.bytes.toLocaleString()} bytes</small></figcaption>
  </figure>;
}

export function VisualReferences({ path, workspaceId, profile, canAdopt, onAdopt }: {
  path: string; workspaceId: string; profile: Profile | null; canAdopt: boolean;
  onAdopt: (details: ProfileDetails) => Promise<void>;
}) {
  const analysis = useProfileAnalysis<Observation>(workspaceId);
  const [images, setImages] = useState<VisualImage[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [fields, setFields] = useState<string[]>([]);
  const [files, setFiles] = useState<File[]>([]);
  const [label, setLabel] = useState('');
  const [model, setModel] = useState('');
  const [showAnalysis, setShowAnalysis] = useState(false);
  const [runs, setRuns] = useState<AnalysisResult<Observation>[]>([]);
  const [run, setRun] = useState<AnalysisResult<Observation>>();
  const [decisions, setDecisions] = useState<Record<number, Choice>>({});
  const [notice, setNotice] = useState('');
  const [adopted, setAdopted] = useState(false);
  const modelOptions = analysis.models.filter(item => item.offline !== true && !!item.vision_image_limit &&
    analysis.models.filter(candidate => candidate.id === item.id).length === 1);
  const imageLimit = modelOptions.find(item => item.id === model)?.vision_image_limit ?? 0;
  const availableFields = profile?.fields.filter(field => field.visibility !== 'private') ?? [];
  const options = selected.flatMap(id => images.filter(item => item.id === id));
  const workspaceQuery = '?path=' + encodeURIComponent(path);

  async function refresh() {
    const response = await api<{ images: VisualImage[] }>(imagesRoute + workspaceQuery, undefined, workspaceId);
    setImages(response.images);
  }
  async function history() {
    const response = await api<{ runs: AnalysisResult<Observation>[] }>(analysisRoute + '/history' + workspaceQuery, undefined, workspaceId);
    setRuns(response.runs);
  }
  useEffect(() => { void analysis.act(async () => { await Promise.all([refresh(), history()]); }); }, [path, workspaceId]);
  useEffect(() => {
    if (analysis.result) {
      setRun(analysis.result);
      setRuns(previous => [analysis.result!, ...previous.filter(item => item.run_id !== analysis.result?.run_id)]);
      setDecisions({});
    }
    setAdopted(false);
  }, [analysis.result]);

  function invalidate() { analysis.setPreview(undefined); setNotice(''); }
  function attach() {
    void analysis.act(async () => {
      for (const file of files) {
        if (!file.size || file.size > 8 * 1024 * 1024) throw new Error('Choose PNG or JPEG images of up to 8 MiB.');
      }
      try {
        for (const file of files) await api(imagesRoute, {
          path, name: file.name, label: label.trim(), encoded: await encodeFile(file),
        }, workspaceId);
      } finally {
        await refresh();
        setFiles([]);
      }
      setLabel(''); invalidate(); setNotice('Local visual references saved.');
    });
  }

  return <details className="optional">
    <summary>Visual references</summary>
    {analysis.issue && <p role="alert" className="notice">{analysis.issue}</p>}
    {notice && <p role="status" className="notice">{notice}</p>}
    <fieldset disabled={analysis.busy}>
      <label>Reference images <input type="file" accept="image/png,image/jpeg" multiple onChange={event =>
        setFiles(Array.from(event.target.files ?? []))} /></label>
      <label>View label (optional) <input value={label} maxLength={120} placeholder="Front, side, costume"
        onChange={event => setLabel(event.target.value)} /></label>
      <button disabled={!files.length} onClick={attach}>Attach local images</button>
      {images.length > 0 && <div className="visual-references">
        {images.map(image => <div className="optional" key={image.id}>
          <Thumbnail path={path} image={image} workspaceId={workspaceId} />
          <label className="context-choice"><input type="checkbox" checked={selected.includes(image.id)}
            onChange={event => {
              setSelected(event.target.checked ? [...selected, image.id] : selected.filter(item => item !== image.id));
              invalidate();
            }} />Select {image.label || image.name}</label>
          <button onClick={() => void analysis.act(async () => {
            await api(imagesRoute + '/remove', { path, image_id: image.id }, workspaceId);
            setSelected(previous => previous.filter(id => id !== image.id));
            await refresh(); invalidate();
          })}>Remove local copy</button>
        </div>)}
      </div>}
      {!showAnalysis && <button disabled={!selected.length} onClick={() => {
        setShowAnalysis(true); void analysis.loadModels();
      }}>Analyze selected images</button>}
      {showAnalysis && <div className="optional">
        <h3>Image analysis</h3>
        <p>Choose a model and review the selected views in order. Approving sends the displayed PNG or JPEG copies to the provider.
          The local copies have embedded source metadata removed.</p>
        <div className="visual-references">{options.map(image =>
          <Thumbnail key={image.id} path={path} image={image} workspaceId={workspaceId} />)}</div>
        <label>Vision model <select value={model} onChange={event => { setModel(event.target.value); invalidate(); }}>
          <option value="">Select a confirmed vision model</option>
          {modelOptions.map(item => <option key={item.id} value={item.id}>{item.id} · up to {item.vision_image_limit} selected</option>)}
        </select></label>
        {!modelOptions.length && <p className="hint">The current catalog has no confirmed vision model.</p>}
        <button onClick={() => void analysis.loadModels()}>Refresh vision models</button>
        {availableFields.length > 0 && <details className="optional"><summary>Optional comparison fields</summary>
          {availableFields.map(field => <label className="context-choice" key={field.id}>
            <input type="checkbox" checked={fields.includes(field.id)} onChange={event => {
              setFields(event.target.checked ? [...fields, field.id] : fields.filter(id => id !== field.id)); invalidate();
            }} />{field.label}
          </label>)}
        </details>}
        <p className="hint">{selected.length} image{selected.length === 1 ? '' : 's'} selected.
          {imageLimit && selected.length > imageLimit ? ' This model supports fewer selected images.' : ''}</p>
        <button disabled={!model || !selected.length || selected.length > imageLimit}
          onClick={() => void analysis.prepare(analysisRoute + '/preview', { path, model, images: selected, compare_fields: fields })}>
          Preview image analysis</button>
        {analysis.preview && <>
          <p className="hint">{analysis.preview.warning}</p>
          <ol>{analysis.preview.images?.map(image => <li key={image.id}>
            <Thumbnail path={path} image={image} workspaceId={workspaceId} />
            <small className="visual-digest">{image.sha256}</small>
          </li>)}</ol>
          <AnalysisRequest value={analysis.preview} sendLabel="Approve and send selected images"
            onSend={() => void analysis.approve()} onDiscard={invalidate} />
        </>}
      </div>}
    </fieldset>
    {analysis.runId && <button onClick={() => void analysis.cancel()}>Stop image analysis</button>}
    {runs.length > 0 && <label>Past image analyses <select value={run?.run_id ?? ''} onChange={event => {
      setRun(runs.find(item => item.run_id === event.target.value)); setDecisions({}); setAdopted(false);
    }}>
      <option value="">Choose a run</option>
      {runs.map(item => <option key={item.run_id} value={item.run_id}>
        {item.started_at?.slice(0, 19).replace('T', ' ')} · {item.status} · {item.run_id.slice(0, 8)}
      </option>)}
    </select></label>}
    {run && <section className="optional">
      <h3>Compare observations</h3>
      <p role="status">{run.status} {run.error?.message}
        {run.usage?.prompt_tokens != null && ' · ' + run.usage.prompt_tokens + ' reported input tokens'}
        {run.usage?.completion_tokens != null && ' · ' + run.usage.completion_tokens + ' output tokens'}
        {run.estimated_cost_usd != null && ' · estimated $' + run.estimated_cost_usd.toFixed(6)}</p>
      <fieldset disabled={analysis.busy}>
        {run.proposals.map((item, index) => {
          const choice = decisions[index];
          return <details className="optional" open key={index}>
            <summary>{item.field} · {item.image_label || item.image_id.slice(0, 8)} · {item.visibility}</summary>
            <div className="bible-comparison visual-comparison">
              <div><h4>Existing profile</h4><p>{item.existing.length ? item.existing.join(' · ') : 'No saved value'}</p></div>
              <div><h4>Image observation</h4><p>{item.value || 'Unknown in this view'}</p><p>{item.evidence}</p></div>
            </div>
            {item.review && <p className="hint">Saved · {actions[item.review.decision]} · {item.review.value}</p>}
            <label>Review decision <select value={choice?.action ?? ''} onChange={event => {
              const action = event.target.value as Action;
              if (action) setDecisions({ ...decisions, [index]: { index, action, edited_value: item.value } });
              else { const next = { ...decisions }; delete next[index]; setDecisions(next); }
            }}>
              <option value="">Leave open</option>
              {Object.entries(actions).filter(([key]) => item.visibility !== 'obscured' || key === 'keep' || key === 'dismiss')
                .map(([key, action]) => <option key={key} value={key}>{action}</option>)}
            </select></label>
            {choice?.action === 'edit' && <label>Proposed value <textarea rows={3} value={choice.edited_value}
              onChange={event => setDecisions({ ...decisions, [index]: { ...choice, edited_value: event.target.value } })} /></label>}
          </details>;
        })}
        {run.proposals.length > 0 && <button className="primary" disabled={!Object.keys(decisions).length} onClick={() =>
          void analysis.act(async () => {
            const updated = await api<AnalysisResult<Observation>>(analysisRoute + '/review/' + run.run_id,
              { decisions: Object.values(decisions) }, workspaceId);
            setRun(updated); setRuns(previous => previous.map(item => item.run_id === updated.run_id ? updated : item));
            setDecisions({}); setNotice('Review decisions saved with their image sources.');
          })}>Save selected review decisions</button>}
        {run.proposals.some(item => item.review && ['proposed', 'variant', 'edit'].includes(item.review.decision)) &&
          <button disabled={!canAdopt || adopted || Object.keys(decisions).length > 0} onClick={() =>
            void analysis.act(async () => {
              const indices = run.proposals.flatMap((item, index) =>
                item.review && ['proposed', 'variant', 'edit'].includes(item.review.decision) ? [index] : []);
              const detail = await api<ProfileDetails>(analysisRoute + '/adopt/' + run.run_id, { indices }, workspaceId);
              await onAdopt(detail); setAdopted(true);
              setNotice('Reviewed observations added as selection-only fields or variants. Review the writing reference before using it.');
            })}>Add reviewed observations to profile</button>}
      </fieldset>
    </section>}
  </details>;
}
