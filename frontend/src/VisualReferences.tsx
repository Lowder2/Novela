import { useEffect, useId, useRef, useState } from 'react';
import { api, type ChapterSummary, type Model } from './api';
import { encodeFile } from './BibleImport';
import { AnalysisRequest, AnalysisUsage, useProfileAnalysis, type AnalysisPreview, type AnalysisResult, type VisualImage } from './ProfileAnalysis';
import type { ProfileDetails } from './CharacterProfile';

type Observation = {
  field: string; value: string; evidence: string; existing: string[];
  assessment?: 'new' | 'consistent' | 'conflict' | 'uncertain';
  destination?: 'appearance' | 'outfit' | 'presentation';
  field_id?: string | null; ambiguous?: boolean; competing_views?: boolean;
  legacy?: string[]; legacy_evidence?: string; canon_discrepancy?: boolean;
  locked?: boolean; private_match?: boolean; manual_review?: boolean; canon_value?: string | null;
  images?: (VisualImage & { view: number })[];
  image_label?: string; visibility?: string;
};
type Choice = { index: number; value: string; chapter_id: string; phase: 'opening' | 'ending'; approve_conflict: boolean };
type Upload = { id: string; file: File };
const assessments = {
  new: 'New information', consistent: 'Matches existing canon', conflict: 'Conflicting observation', uncertain: 'Uncertain observation',
};
const imageRoute = '/character-images';
const analysisRoute = '/character-analysis/visual';
const acceptedImages = 'image/png,image/jpeg,image/webp';
const mib = 1024 * 1024;
const defaultCompletionBudget = 4096;
const minCompletionBudget = 128;
const visualFormatVersion = 3;

function UploadThumbnail({ file }: { file: File }) {
  const [url, setUrl] = useState('');
  useEffect(() => {
    const next = URL.createObjectURL(file);
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [file]);
  return url && <img src={url} alt={file.name} />;
}

function ImageAnalysisProgress({ request, started, stopping, issue, onStop }: {
  request: AnalysisPreview; started: boolean; stopping: boolean; issue: string; onStop: () => void;
}) {
  const panel = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    panel.current?.focus();
    const start = performance.now();
    const timer = window.setInterval(() => setElapsed(Math.floor((performance.now() - start) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const views = request.images?.length ?? 0;
  const duration = Math.floor(elapsed / 60) + ':' + String(elapsed % 60).padStart(2, '0');
  return <div className="image-analysis-progress" role="group" aria-labelledby={titleId} ref={panel} tabIndex={-1}>
    <span className="record-spinner" aria-hidden="true" />
    <div className="image-analysis-progress-details">
      <div role="status">
        <h4 id={titleId}>{stopping ? 'Stopping image analysis…' : started ? 'Analyzing reference images…' : 'Starting image analysis…'}</h4>
        <p>{stopping ? 'Waiting for the current provider response to finish.' :
          started ? 'Appearance suggestions will appear here when the analysis finishes.' :
          'Preparing to send the approved images to the selected model.'}</p>
      </div>
      <p className="image-analysis-progress-meta">
        {views > 0 && <span>{views} {views === 1 ? 'image' : 'images'}</span>}
        <span>{request.model}</span>
        <span>Elapsed {duration}</span>
      </p>
      {issue && <p role="alert" className="image-analysis-stop-error">Could not stop the analysis. {issue}</p>}
    </div>
    <button type="button" aria-disabled={!started || stopping}
      onClick={() => { if (started && !stopping) onStop(); }}>Stop image analysis</button>
  </div>;
}

const resultStatus: Record<string, string> = {
  completed: 'Analysis complete',
  cancelled: 'Analysis stopped',
  incomplete: 'Analysis incomplete',
  failed: 'Analysis failed',
};

export function VisualReferences({ path, workspaceId, completionSettingsKey, models, preferredModel, chapters,
  chapterId, canApply, onApply }: {
  path: string; workspaceId: string; completionSettingsKey: string; models: Model[] | null; preferredModel: string;
  chapters: ChapterSummary[]; chapterId: string; canApply: boolean; onApply: (result: ProfileDetails) => Promise<void>;
}) {
  const analysis = useProfileAnalysis<Observation>(workspaceId, completionSettingsKey, models);
  const [retained, setRetained] = useState<VisualImage[]>([]);
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [chosenModel, setChosenModel] = useState<string>();
  const [effort, setEffort] = useState('');
  const [instruction, setInstruction] = useState('');
  const [stateChapterId, setStateChapterId] = useState('');
  const [resize, setResize] = useState('');
  const [budget, setBudget] = useState(String(defaultCompletionBudget));
  const [dragging, setDragging] = useState(false);
  const [notice, setNotice] = useState('');
  const [runs, setRuns] = useState<AnalysisResult<Observation>[]>([]);
  const [run, setRun] = useState<AnalysisResult<Observation>>();
  const [choices, setChoices] = useState<Record<number, Choice>>({});
  const [appliedRuns, setAppliedRuns] = useState<string[]>([]);
  const fileInput = useRef<HTMLInputElement>(null);
  const resultHeading = useRef<HTMLHeadingElement>(null);
  const heading = useId();
  const query = '?path=' + encodeURIComponent(path);
  const workspaceQuery = '&workspace_id=' + encodeURIComponent(workspaceId);
  const canonical = chapters.filter(chapter => chapter.canon_status === 'canonical');
  const selectedStateChapter = canonical.find(chapter => chapter.id === stateChapterId);
  const previewStateChapter = canonical.find(chapter => chapter.id === analysis.preview?.state_chapter_id);
  const runStateChapter = canonical.find(chapter => chapter.id === run?.state_chapter_id);
  const modelOptions = analysis.models.filter(item => item.offline !== true && !!item.vision_image_limit);
  const model = modelOptions.find(item => item.id === (chosenModel ?? preferredModel.trim()));
  const effortOptions = model?.reasoning_effort_options ?? [];
  const selectedEffort = effortOptions.includes(effort) ? effort : '';
  const count = selected.length + uploads.length;
  const tooMany = !!model && count > (model.vision_image_limit ?? 0);
  const completionBudget = Number(budget);
  const validBudget = /^[0-9]+$/.test(budget) && Number.isSafeInteger(completionBudget)
    && completionBudget >= minCompletionBudget;
  const canPrepare = canApply && !!model && count > 0 && !tooMany && validBudget;
  const selectableChoices = run?.format_version === visualFormatVersion ? run.proposals.flatMap((item, index): Choice[] =>
    item.value && !item.ambiguous && !item.locked && !item.private_match && !item.canon_discrepancy
      && !item.manual_review && !(item.field_id && item.assessment === 'consistent')
      && !(item.canon_value && item.competing_views) ? [{
      index, value: item.canon_value ?? item.value, chapter_id: item.destination !== 'appearance' ? runStateChapter?.id ?? '' : '',
      phase: 'opening', approve_conflict: false,
    }] : []) : [];
  const defaultChoices = Object.fromEntries(selectableChoices.map(choice => [choice.index, choice]));
  const decisions = Object.values(choices);
  const allSelected = selectableChoices.length > 0 && decisions.length === selectableChoices.length;
  const readyToSave = run && decisions.length > 0 && decisions.every(choice => {
    const item = run.proposals[choice.index];
    return choice.value.trim() && (!item.field_id || (choice.approve_conflict && choice.chapter_id))
      && (item.destination === 'appearance' || choice.chapter_id);
  });

  useEffect(() => {
    void analysis.act(async () => {
      const [references, history] = await Promise.all([
        api<{ images: VisualImage[] }>(imageRoute + query, undefined, workspaceId),
        api<{ runs: AnalysisResult<Observation>[] }>(analysisRoute + '/history' + query, undefined, workspaceId),
      ]);
      setRetained(references.images);
      setRuns(history.runs);
    });
  }, [path, workspaceId]);

  useEffect(() => {
    if (!analysis.result) return;
    const result = analysis.result;
    setRun(result);
    setRuns(previous => [result, ...previous.filter(item => item.run_id !== result.run_id)]);
    setChoices({});
  }, [analysis.result]);

  useEffect(() => {
    if (run && run === analysis.result && document.activeElement === document.body) {
      resultHeading.current?.focus();
    }
  }, [run, analysis.result]);

  function invalidate() { analysis.setPreview(undefined); setNotice(''); }
  function addFiles(files: File[]) {
    if (analysis.busy || !files.length) return;
    if (files.some(file => !file.size || file.size > 8 * mib ||
      (file.type && !acceptedImages.split(',').includes(file.type)))) {
      analysis.setIssue('Choose PNG, JPEG, or WebP images up to 8 MiB each.');
      return;
    }
    if (count + files.length > 40) {
      analysis.setIssue('Choose up to 40 images.');
      return;
    }
    analysis.setIssue('');
    invalidate();
    setUploads(previous => [...previous, ...files.map(file => ({ id: crypto.randomUUID(), file }))]);
  }

  function retain(upload: Upload) {
    void analysis.act(async () => {
      const row = await api<VisualImage>(imageRoute, { path, name: upload.file.name,
        encoded: await encodeFile(upload.file) }, workspaceId);
      setUploads(previous => previous.filter(item => item.id !== upload.id));
      setRetained(previous => [...previous, row]);
      setSelected(previous => [...previous, row.id]);
      invalidate();
      setNotice('Reference image saved in this workspace.');
    });
  }

  async function prepare() {
    if (!canPrepare || !model) return;
    if (uploads.reduce((total, item) => total + item.file.size, 0) > 12 * mib) {
      analysis.setIssue('Choose up to 12 MiB of uploaded images per request.');
      return;
    }
    invalidate();
    setRun(undefined);
    setChoices({});
    await analysis.prepare(analysisRoute + '/preview', async () => ({
      path, model: model.id, images: selected, instruction, state_chapter_id: selectedStateChapter?.id ?? null,
      resize_to: resize ? Number(resize) : null, max_completion_tokens: completionBudget,
      reasoning_effort: selectedEffort || null,
      uploads: await Promise.all(uploads.map(async ({ file }) => ({ name: file.name, encoded: await encodeFile(file) }))),
    }));
  }

  function changeChoice(index: number, update: Partial<Choice>) {
    setChoices(previous => ({ ...previous, [index]: { ...previous[index], ...update } }));
  }

  return <section className="optional appearance-analysis" aria-labelledby={heading} onPaste={event => {
    if (!event.clipboardData.files.length || analysis.busy) return;
    event.preventDefault();
    addFiles(Array.from(event.clipboardData.files));
  }}>
    <h3 id={heading} tabIndex={-1}>Analyze character appearance</h3>
    {analysis.issue && !analysis.activeRequest && <p role="alert" className="notice">{analysis.issue}</p>}
    {notice && <p role="status" className="notice">{notice}</p>}
    <fieldset disabled={analysis.busy}>
      <div className="image-drop" data-dragging={dragging}
        onDragOver={event => { event.preventDefault(); if (!analysis.busy) setDragging(true); }}
        onDragLeave={() => setDragging(false)}
        onDrop={event => {
          event.preventDefault(); setDragging(false); addFiles(Array.from(event.dataTransfer.files));
        }}>
        <input className="visually-hidden" ref={fileInput} type="file" accept={acceptedImages}
          tabIndex={-1} aria-label="Reference image files" multiple={model?.vision_image_limit !== 1}
          onChange={event => { addFiles(Array.from(event.target.files ?? [])); event.target.value = ''; }} />
        <button type="button" onClick={() => fileInput.current?.click()}>Choose reference images</button>
        <small className="hint">Drop PNG, JPEG, or WebP images here, or paste an image from the clipboard.</small>
      </div>
      {uploads.length > 0 && <div className="visual-references">
        {uploads.map(upload => <figure className="visual-reference optional" key={upload.id}>
          <UploadThumbnail file={upload.file} />
          <figcaption>{upload.file.name}</figcaption>
          <div className="actions">
            <button type="button" onClick={() => retain(upload)}>Keep locally</button>
            <button type="button" aria-label={'Remove ' + upload.file.name} onClick={() => {
              setUploads(uploads.filter(item => item.id !== upload.id)); invalidate();
            }}>Remove</button>
          </div>
        </figure>)}
      </div>}
      {retained.length > 0 && <details className="optional" open>
        <summary>Saved reference images</summary>
        <div className="visual-references">
          {retained.map(image => <figure className="visual-reference optional" key={image.id}>
            <img loading="lazy" alt={image.label || image.name} src={'/api' + imageRoute + '/content/' + image.id +
              query + workspaceQuery + '&sha256=' + encodeURIComponent(image.sha256)} />
            <label className="context-choice"><input type="checkbox" checked={selected.includes(image.id)}
              onChange={event => {
                setSelected(event.target.checked ? [...selected, image.id] : selected.filter(id => id !== image.id));
                invalidate();
              }} />{image.label || image.name}</label>
            <button type="button" onClick={() => void analysis.act(async () => {
              await api(imageRoute + '/remove', { path, image_id: image.id }, workspaceId);
              setRetained(previous => previous.filter(item => item.id !== image.id));
              setSelected(previous => previous.filter(id => id !== image.id));
              invalidate();
            })}>Remove local copy</button>
          </figure>)}
        </div>
      </details>}
      <div className="appearance-options">
        <label>Vision model <select value={model?.id ?? ''} onChange={event => { setChosenModel(event.target.value); setEffort(''); invalidate(); }}>
          <option value="">Select a vision model</option>
          {modelOptions.map(item => <option key={item.id} value={item.id}>{item.id} · up to {item.vision_image_limit} images</option>)}
        </select></label>
        <label>Resize for this request <select value={resize} onChange={event => { setResize(event.target.value); invalidate(); }}>
          <option value="">Original dimensions</option>
          {[512, 768, 1024, 1536, 2048].map(size => <option key={size} value={size}>{size} px longest side</option>)}
        </select></label>
      </div>
      <details className="optional">
        <summary>Advanced settings</summary>
        <div className="appearance-options">
          <label>Completion budget (tokens) <input type="number" min={minCompletionBudget} value={budget} aria-invalid={!validBudget}
            onChange={event => { setBudget(event.target.value); invalidate(); }} />
            {!validBudget && <small className="hint">Enter a whole number of at least {minCompletionBudget} tokens.</small>}
          </label>
          {effortOptions.length > 0 && <label>Reasoning effort <select value={selectedEffort}
            onChange={event => { setEffort(event.target.value); invalidate(); }}>
            <option value="">Model default</option>
            {effortOptions.map(option => <option key={option} value={option}>{option}</option>)}
          </select></label>}
        </div>
      </details>
      <div className="actions">
        <button type="button" onClick={() => void analysis.loadModels()}>{analysis.models.length ? 'Refresh models' : 'Load vision models'}</button>
        <span className="hint" role="status">{count} selected{model ? ' · up to ' + model.vision_image_limit : ''}</span>
      </div>
      {tooMany && <p className="notice">Remove images or choose a model that supports this many views.</p>}
      {!modelOptions.length && <p className="hint">Load the provider catalog to see available vision models.</p>}
      <label className="appearance-state-chapter">Chapter for clothing, accessories, equipment, and presentation
        <select value={selectedStateChapter?.id ?? ''} disabled={!canonical.length} onChange={event => {
          setStateChapterId(event.target.value); invalidate();
        }}>
          <option value="">{canonical.length ? 'Skip chapter-state suggestions' : 'No canonical chapters available'}</option>
          {canonical.map(chapter => <option key={chapter.id} value={chapter.id}>{chapter.title}</option>)}
        </select>
      </label>
      <label>Additional instructions (optional) <textarea rows={3} value={instruction} maxLength={2000}
        onChange={event => { setInstruction(event.target.value); invalidate(); }} /></label>
      {!canApply && <p className="hint">Save your character edits before preparing an analysis of the saved appearance.</p>}
      {!analysis.activeRequest && <button type="button" className="primary" disabled={!canPrepare}
        onClick={() => void prepare()}>Preview analysis request</button>}
      {analysis.preview && <>
        {previewStateChapter && <p className="hint">Chapter-state suggestions for {previewStateChapter.title}</p>}
        <div className="visual-references">
          {analysis.preview.images?.map((image, index) => <figure className="visual-reference" key={image.id}>
            <img alt={image.label || image.name} src={'/api' + analysisRoute + '/preview/' + analysis.preview?.approval_id +
              '/images/' + index + '?workspace_id=' + encodeURIComponent(workspaceId)} />
            <figcaption>View {index + 1} · {image.label || image.name}
              <small className="hint">{image.sent_width} × {image.sent_height} px sent
                {image.sent_sha256 !== image.sha256 && ' · resized copy'}</small>
            </figcaption>
          </figure>)}
        </div>
        <details className="optional appearance-digests">
          <summary>Outgoing image digests</summary>
          <ol>{analysis.preview.images?.map(image => <li key={image.id}><code>{image.sent_sha256}</code></li>)}</ol>
        </details>
        <AnalysisRequest value={analysis.preview} sendLabel="Approve paid request and analyze images"
          onSend={() => void analysis.approve()} onDiscard={invalidate} sendDisabled={!canApply} />
      </>}
    </fieldset>
    {analysis.activeRequest && <ImageAnalysisProgress request={analysis.activeRequest} started={!!analysis.runId}
      stopping={analysis.stopping} issue={analysis.issue} onStop={() => void analysis.cancel()} />}
    {!analysis.activeRequest && runs.length > 0 && <label>Past image analyses <select value={run?.run_id ?? ''} disabled={analysis.busy}
      onChange={event => { setRun(runs.find(item => item.run_id === event.target.value)); setChoices({}); }}>
      <option value="">Choose a run</option>
      {runs.map(item => <option key={item.run_id} value={item.run_id}>
        {item.started_at?.slice(0, 19).replace('T', ' ')} · {item.status} · {item.run_id.slice(0, 8)}
      </option>)}
    </select></label>}
    {run && <section className="optional">
      <h4 ref={resultHeading} tabIndex={-1}>Appearance suggestions</h4>
      <p role="status">{resultStatus[run.status] ?? run.status}{run.error?.message && ' · ' + run.error.message}
        <AnalysisUsage result={run} /></p>
      {!!run.rejected?.length ? <details className="optional">
        <summary>Skipped observations ({run.rejected.length})</summary>
        <ol>{run.rejected.map(({ reason, original }, index) => <li key={index}>
          <p>{reason}</p><pre className="bible-source-text">{original}</pre>
        </li>)}</ol>
      </details> : !!run.discarded && <p className="hint">Skipped {run.discarded} observations.</p>}
      {run.status === 'completed' && !run.proposals.length && <p>No usable features were observed.</p>}
      {run.format_version !== visualFormatVersion && run.proposals.length > 0 &&
        <p className="hint">Prepare a fresh analysis to apply suggestions with current canon checks.</p>}
      <fieldset disabled={analysis.busy || appliedRuns.includes(run.run_id)}>
        {selectableChoices.length > 0 && <label className="context-choice">
          <input type="checkbox" checked={allSelected} ref={input => {
            if (input) input.indeterminate = decisions.length > 0 && !allSelected;
          }} onChange={event => {
            const checked = event.target.checked;
            setChoices(previous => checked ? { ...defaultChoices, ...previous } : {});
          }} />Select all suggestions
        </label>}
        {run.proposals.map((item, index) => {
          const choice = choices[index];
          const state = item.destination !== 'appearance';
          const defaultChoice = defaultChoices[index];
          return <div className="appearance-observation" key={index}>
            <div className="actions">
              <strong>{item.field}</strong>
              <span className="hint">{state && item.destination
                ? 'Chapter state' + (runStateChapter ? ' · ' + runStateChapter.title : '')
                : item.assessment ? assessments[item.assessment] : item.visibility}</span>
            </div>
            <div className="bible-comparison visual-comparison">
              {item.existing.length > 0 && <div><h5>Saved appearance</h5><p>{item.existing.join(' · ')}</p></div>}
              {(!!item.legacy?.length || item.legacy_evidence) && <div><h5>Legacy appearance</h5>
                {item.legacy?.map(value => <p key={value}>{value}</p>)}
                {item.legacy_evidence && <blockquote>{item.legacy_evidence}</blockquote>}
              </div>}
              <div><h5>Image observation</h5><p>{item.value || 'Obscured in these views'}</p>
                <small>{item.images?.map(image => 'View ' + image.view + ' · ' + (image.label || image.name)).join(', ') || item.image_label}</small>
                <p className="hint">{item.evidence}</p></div>
            </div>
            {item.canon_discrepancy && <p className="notice">Saved appearance values disagree. Review the saved appearance in the character editor.</p>}
            {item.locked && <p className="hint">This saved value is locked for image analysis.</p>}
            {item.private_match && <p className="hint">This observation matches a private field label.</p>}
            {item.manual_review && !item.canon_discrepancy && <p className="hint">Review this legacy detail in the character editor.</p>}
            {item.canon_value && !item.competing_views && <p className="hint">Copy existing legacy canon into a new structured field.</p>}
            {item.ambiguous && <p className="hint">Several saved fields match. Resolve the duplicate labels in Edit appearance.</p>}
            {item.competing_views && <p className="hint">Other selected views show a different value.</p>}
            {defaultChoice && <label className="context-choice"><input type="checkbox" checked={!!choice} onChange={event => {
              const checked = event.target.checked;
              setChoices(previous => {
                const next = { ...previous };
                if (checked) next[index] = defaultChoice;
                else delete next[index];
                return next;
              });
            }} />{item.field_id ? 'Review change to ' + item.field : (item.canon_value ? 'Copy saved ' : 'Include ') + item.field}</label>}
            {choice && <>
              <label>Value for {item.field} <textarea rows={2} maxLength={1000} value={choice.value} readOnly={!!item.canon_value}
                onChange={event => changeChoice(index, { value: event.target.value })} /></label>
              {(state || item.field_id) && <label>{state ? 'Available from chapter' : 'Record change after chapter'}
                <select value={choice.chapter_id} onChange={event => changeChoice(index, { chapter_id: event.target.value })}>
                  <option value="">Choose a canonical chapter</option>
                  {canonical.map(chapter => <option key={chapter.id} value={chapter.id}>{chapter.title}</option>)}
                </select>
              </label>}
              {state && <label>Chapter phase <select value={choice.phase}
                onChange={event => changeChoice(index, { phase: event.target.value as Choice['phase'] })}>
                <option value="opening">Opening</option><option value="ending">Ending</option>
              </select></label>}
              {item.field_id && <label className="context-choice"><input type="checkbox" checked={choice.approve_conflict}
                onChange={event => changeChoice(index, { approve_conflict: event.target.checked })} />Approve this dated change to {item.field}</label>}
            </>}
          </div>;
        })}
        {run.format_version === visualFormatVersion && selectableChoices.length > 0 && <>
          {!canApply && <p className="hint">Save or discard your character edits before applying suggestions.</p>}
          <button className="primary" type="button" disabled={!canApply || !readyToSave} onClick={() =>
            void analysis.act(async () => {
              const result = await api<ProfileDetails>(analysisRoute + '/apply/' + run.run_id, {
                decisions: decisions.map(choice => ({ ...choice, chapter_id: choice.chapter_id || null })),
                view_chapter_id: chapterId || null,
              }, workspaceId);
              setAppliedRuns(previous => [...previous, run.run_id]);
              setChoices({});
              await onApply(result);
              setNotice('Selected suggestions saved to the character.');
            })}>Save selected suggestions</button>
        </>}
      </fieldset>
    </section>}
  </section>;
}
