import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, type BibleSummary, type Model, type Project } from './api';
import { EvidenceQuotes, MigrationAnalysis, ReviewMigration, type ImportSourceInfo,
  type MigrationDetail, type MigrationReview, type MigrationState } from './BibleMigration';

const route = '/bible-import';
const labels = { paige: 'Paige baseline', working: 'Working reference', other: 'Other' };
const categories = {
  character: 'Character', location: 'Location', relationship: 'Relationship', lore: 'Lore', directive: 'Writing rules',
};
type Label = keyof typeof labels;
type Category = keyof typeof categories;
type Source = { name: string; encoded?: string; pasted?: string; encoding?: string; separator?: string;
  keep_whole?: boolean; preserve_raw?: boolean };
type SourceInfo = ImportSourceInfo;
type Decision = { source: number; start: number; end: number; title: string; category: Category | null; aliases: string[];
  action: 'unassigned' | 'skip' | 'create' | 'separate' | 'link' | 'merge' | 'update'; existing_path: string | null;
  merged_body: string | null };
type Part = Decision & { text: string; matches: { title: string; path: string; body: string | null }[];
  batch_matches: number[] };
type Saved = Omit<Decision, 'merged_body'> & { path?: string; update?: { details: MigrationDetail[]; replacement_body?: string };
  update_status?: 'ready' | 'applied' | 'changed'; import_details?: MigrationDetail[] };
type Reviewed = BibleSummary & { sha256: string; body: string; reviewed: boolean };
type Snapshot = { id: string; label: Label; sources: SourceInfo[]; parts: Saved[]; entries: Reviewed[];
  archived_at: string; require_availability?: boolean; analysis?: { session: string } };
type Status = { authority: { baseline?: string; owner?: string }; snapshots: Snapshot[]; pending: string[];
  analyses: { session: string; sources: string[] }[]; project_sha256: string; comparison_counts: Record<string, number | null> };
type Preview = { snapshot: string; sources: SourceInfo[]; parts: Part[]; confirmation: string; issues: string[];
  already_imported?: boolean };
type Comparison = { rows: { state: string; baseline: (Saved & { text: string }) | null;
  reference: (Saved & { text: string })[] }[] };
export type ImportOrigin = { snapshot: string; label: Label; source: number; start: number; end: number };

export function encodeFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1]);
    reader.onerror = () => reject(new Error('The file could not be read.'));
    reader.readAsDataURL(file);
  });
}

function SourceText({ text }: { text: string }) {
  return <pre className="bible-source-text">{text}</pre>;
}

export function ViewOriginal({ origin, workspaceId }: { origin: ImportOrigin; workspaceId: string }) {
  const [value, setValue] = useState<string>();
  const [issue, setIssue] = useState('');
  const endpoint = route + '/original/' + origin.snapshot + '/' + origin.source;
  return <details className="optional" onToggle={event => {
    if (event.currentTarget.open && value === undefined) {
      void api<{ text: string }>(endpoint, undefined, workspaceId)
        .then(data => setValue(Array.from(data.text ?? '').slice(origin.start, origin.end).join('')))
        .catch(error => setIssue(error.message));
    }
  }}>
    <summary>View original · {labels[origin.label]}</summary>
    {issue && <p role="alert">{issue}</p>}
    {value !== undefined && <SourceText text={value} />}
    <a href={'/api' + endpoint + '?download=true'}>Download archived bytes</a>
  </details>;
}

function decision(part: Part): Decision {
  const { text: _text, matches: _matches, batch_matches: _batch, ...value } = part;
  return value;
}

function ArchivedUpdate({ part, snapshot, project, reconcile, onApply }: {
  part: Saved; snapshot: Snapshot; project: Project; reconcile: boolean; onApply: (body: object) => void;
}) {
  const [availability, setAvailability] = useState('');
  const [approve, setApprove] = useState(false);
  const [resolution, setResolution] = useState(false);
  const [body, setBody] = useState(part.update?.replacement_body ?? '');
  const details = part.update?.details ?? [];
  const conflicts = details.some(detail => detail.confirm_conflict);
  const replacement = details.some(detail => detail.kind === 'content' && detail.state === 'conflict');
  return <details className="optional">
    <summary>{part.title} · {part.update_status === 'applied' ? 'Update applied' : 'Saved update proposal'}</summary>
    <p className="hint">{part.existing_path}</p>
    {details.map(detail => <div className="optional" key={detail.id}>
      <p><strong>{detail.label}</strong> · {detail.value}</p>
      {detail.established.length > 0 && <p className="hint">Saved value {detail.established.join(' · ')}</p>}
      <EvidenceQuotes citations={detail.citations} sources={snapshot.sources} />
    </div>)}
    {part.update_status === 'changed' && <p className="notice">The saved entry changed. Use the Story Bible editor to reconcile this proposal with the current entry.</p>}
    {part.update_status === 'ready' && <>
      <label>Availability for permanent details <select value={availability} onChange={event => setAvailability(event.target.value)}>
        <option value="">Choose availability</option><option value="*">From the beginning</option>
        {project.chapters.filter(chapter => chapter.canon_status === 'canonical').map(chapter =>
          <option key={chapter.id} value={chapter.id}>{chapter.title}</option>)}
      </select></label>
      {replacement && <label>Reviewed replacement for the full saved reference <textarea rows={6} value={body}
        onChange={event => setBody(event.target.value)} /></label>}
      {conflicts && <label><input type="checkbox" checked={approve} onChange={event => setApprove(event.target.checked)} />
        Approve the conflicting changes to the saved entry</label>}
      {reconcile && <label><input type="checkbox" checked={resolution} onChange={event => setResolution(event.target.checked)} />
        I reconciled this update with the selected source authority</label>}
      <button disabled={!availability || (conflicts && !approve) || (reconcile && !resolution) || (replacement && !body.trim())}
        onClick={() => onApply({ availability, approve_conflicts: approve, reconcile_source: resolution,
          ...(replacement ? { replacement_body: body } : {}) })}>Apply reviewed update</button>
    </>}
  </details>;
}

export function BibleImport({ project, models, initialModel, catalogLoading, catalogError, completionSettingsKey,
  completionLimitsEnabled, renderMarkdown, onRefreshModels, onClose, onChange, onOpenEntry }: {
  project: Project; models: Model[] | null; initialModel: string; catalogLoading: boolean; catalogError: string;
  completionSettingsKey: string; onRefreshModels: () => Promise<void>;
  completionLimitsEnabled: boolean; renderMarkdown: (value: string) => ReactNode;
  onClose: () => void; onChange: () => Promise<void>; onOpenEntry: (entry: BibleSummary) => void;
}) {
  const workspaceId = project.workspace_id;
  const [status, setStatus] = useState<Status>();
  const [label, setLabel] = useState<Label>('other');
  const [sources, setSources] = useState<Source[]>([]);
  const [sourceInfo, setSourceInfo] = useState<SourceInfo[]>();
  const [paste, setPaste] = useState('');
  const [dragging, setDragging] = useState(false);
  const [mode, setMode] = useState<'ai' | 'manual'>('ai');
  const [stage, setStage] = useState(1);
  const [model, setModel] = useState(initialModel);
  const [migration, setMigration] = useState<MigrationState>();
  const [draftReview, setDraftReview] = useState<MigrationReview>();
  const [analysisActive, setAnalysisActive] = useState(false);
  const archivePanel = useRef<HTMLDetailsElement>(null);
  const stageHeading = useRef<HTMLHeadingElement>(null);
  const [preview, setPreview] = useState<Preview>();
  const [rows, setRows] = useState<Part[]>();
  const [split, setSplit] = useState<Record<number, string>>({});
  const [confirmation, setConfirmation] = useState<{ id: string; transfer: boolean }>();
  const [review, setReview] = useState<Record<string, { availability: string; resolution: boolean }>>({});
  const [comparison, setComparison] = useState<Comparison>();
  const [issue, setIssue] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [rollback, setRollback] = useState<string>();
  const [original, setOriginal] = useState<{ name: string; text: string | null; url: string }>();

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setIssue('');
    setNotice('');
    try { await action(); } catch (error) { setIssue((error as Error).message); }
    finally { setBusy(false); }
  }
  async function refresh() {
    setStatus(await api<Status>(route, undefined, workspaceId));
  }
  useEffect(() => { void run(refresh); }, [workspaceId]);
  useEffect(() => { if (stage > 1) stageHeading.current?.focus(); }, [stage]);

  function invalidate(reset = false) {
    setPreview(undefined);
    setNotice('');
    if (reset) {
      setRows(undefined); setSplit({}); setMigration(undefined); setDraftReview(undefined); setSourceInfo(undefined);
    }
  }
  async function addFiles(files: File[]) {
    if (!files.length) return;
    await run(async () => {
      if (sources.length + files.length > 12) throw new Error('Add up to 12 sources per import.');
      if (files.some(file => file.size > 4 * 1024 * 1024)) throw new Error('Each source is limited to 4 MiB.');
      const incoming = await Promise.all(files.map(async file => ({ name: file.name, encoded: await encodeFile(file) })));
      setSources(previous => [...previous, ...incoming]);
      invalidate(true);
    });
  }
  async function begin() {
    await run(async () => {
      if (mode === 'ai') {
        const next = await api<MigrationState>(route + '/analysis', { label, sources }, workspaceId);
        setSourceInfo(next.sources);
        if (next.already_imported) {
          setNotice('These exact sources already have an archived snapshot.');
          if (archivePanel.current) archivePanel.current.open = true;
        } else if (next.session) {
          setMigration(next);
          setStage(2);
        } else {
          setIssue('Resolve the source issues in Advanced settings.');
        }
      } else {
        const next = await api<Preview>(route + '/preview', { label, sources, require_availability: true }, workspaceId);
        setSourceInfo(next.sources);
        if (next.already_imported) {
          setNotice('These exact sources already have an archived snapshot.');
          if (archivePanel.current) archivePanel.current.open = true;
        } else if (next.sources.some(source => source.issue)) {
          setIssue('Resolve the source issues in Advanced settings.');
        } else {
          setPreview(next);
          setRows(next.parts);
          setStage(2);
        }
      }
    });
  }
  async function imported() {
    setSources([]);
    invalidate(true);
    setStage(1);
    await refresh();
    await onChange();
    if (archivePanel.current) archivePanel.current.open = true;
    setNotice('Sources archived. Open imported entries in the Story Bible or choose availability and approve them below.');
  }
  function update(index: number, changes: Partial<Part>) {
    setRows(rows?.map((part, position) => position === index ? { ...part, ...changes } : part));
    invalidate();
  }
  function splitAt(index: number) {
    const row = rows?.[index];
    const offset = Number(split[index]);
    if (!row || !Number.isInteger(offset) || offset < 1 || offset >= row.end - row.start) return;
    const text = Array.from(row.text);
    const rest = text.slice(offset).join('');
    setRows(rows?.flatMap((part, position) => position === index ? [
      { ...part, end: part.start + offset, text: text.slice(0, offset).join('') },
      { ...part, start: part.start + offset, text: rest, title: rest.trim().split(/\r?\n/, 1)[0].replace(/^#+\s*/, '').slice(0, 240),
        action: 'unassigned', existing_path: null, merged_body: null, matches: [], batch_matches: [] },
    ] : [part]));
    setSplit({});
    invalidate();
  }
  function mergeNext(index: number) {
    if (!rows || rows[index + 1]?.source !== rows[index].source) return;
    const next = rows[index + 1];
    setRows(rows.flatMap((part, position) => position === index ? [
      { ...part, end: next.end, text: part.text + next.text, action: 'unassigned' as const },
    ] : position === index + 1 ? [] : [part]));
    setSplit({});
    invalidate();
  }
  const payload = { label, sources, parts: rows?.map(decision), require_availability: true };
  const sourceLabel = status?.authority.owner === 'novela' ? 'Novela' :
    status?.authority.baseline ? 'Paige' : 'No Paige baseline selected';
  const selectedEntries = Object.entries(review);
  const baseline = status?.snapshots.find(snapshot => snapshot.id === confirmation?.id);
  const stages = ['Add sources', 'Analyze sources', 'Review and import drafts'];

  return <section className="chapter-editor bible-entry" aria-labelledby="bible-import-heading">
    <h1 id="bible-import-heading">Import Story Bible</h1>
    {issue && <p className="notice" role="alert">{issue}</p>}
    {notice && <p className="notice" role="status">{notice}</p>}
    <fieldset disabled={busy}>
      <div className="actions"><button disabled={analysisActive} onClick={onClose}>Back to workspace</button></div>
      <ol className="import-stages" aria-label="Import workflow">{stages.map((label, index) =>
        <li key={label} aria-current={stage === index + 1 ? 'step' : undefined}>{label}</li>)}</ol>
      {stage === 1 && <section aria-labelledby="import-sources">
        <h2 id="import-sources">Add sources</h2>
        <div className="actions import-mode" aria-label="Import mode">
          <label><input type="radio" name="bible-import-mode" checked={mode === 'ai'} onChange={() => {
            setMode('ai'); invalidate(true);
          }} /> AI-assisted import</label>
          <label><input type="radio" name="bible-import-mode" checked={mode === 'manual'} onChange={() => {
            setMode('manual'); invalidate(true);
          }} /> Manual import</label>
        </div>
        <div className={'import-drop' + (dragging ? ' import-drop-active' : '')}
          onDragOver={event => {
            if (event.dataTransfer.types.includes('Files')) { event.preventDefault(); setDragging(true); }
          }}
          onDragLeave={event => {
            if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragging(false);
          }}
          onDrop={event => { event.preventDefault(); setDragging(false); void addFiles(Array.from(event.dataTransfer.files)); }}>
          <label>Add Markdown or TXT files <input type="file" multiple onChange={event => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = '';
            void addFiles(files);
          }} /></label>
          <p className="hint">Drop files here or choose up to 12 sources.</p>
        </div>
        <label>Paste text <textarea rows={4} value={paste} onChange={event => setPaste(event.target.value)} /></label>
        <button disabled={!paste.trim() || sources.length >= 12} onClick={() => {
          setSources([...sources, { name: 'Pasted text ' + (sources.length + 1), pasted: paste }]);
          setPaste('');
          invalidate(true);
        }}>Add pasted text</button>
        {sources.length > 0 && <ul className="import-source-list">{sources.map((source, index) => <li key={index}>
          <div><strong>{source.name}</strong>{sourceInfo?.[index]?.issue && <p role="alert">{sourceInfo[index].issue}</p>}</div>
          <button aria-label={'Remove ' + source.name} onClick={() => {
            setSources(sources.filter((_, position) => position !== index)); invalidate(true);
          }}>Remove</button>
        </li>)}</ul>}
        <details className="optional" open={sourceInfo?.some(source => source.issue) || undefined}>
          <summary>Advanced settings</summary>
          <label>Source label <select value={label} onChange={event => { setLabel(event.target.value as Label); invalidate(true); }}>
            {Object.entries(labels).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
          </select></label>
          <button onClick={() => { if (archivePanel.current) archivePanel.current.open = true; archivePanel.current?.scrollIntoView(); }}>
            Manage source authority
          </button>
          {sources.map((source, index) => {
        const info = sourceInfo?.[index];
        function change(values: Partial<Source>) {
          setSources(sources.map((item, position) => position === index ? { ...item, ...values } : item));
          invalidate(true);
        }
        return <details key={index} className="optional" open={!!info?.issue || undefined}>
          <summary>{source.name} {info && ' · ' + info.bytes + ' bytes · ' + (info.encoding ?? 'raw')}</summary>
          {info?.issue && <p role="alert">{info.issue}</p>}
          {info?.sample && <SourceText text={info.sample} />}
          {info?.windows_sample && <><p>Windows-1252 sample</p><SourceText text={info.windows_sample} /></>}
          {!source.pasted && <label>Encoding <select value={source.encoding ?? 'utf-8'} disabled={source.preserve_raw}
            onChange={event => change({ encoding: event.target.value })}>
            <option>utf-8</option><option>windows-1252</option>
          </select></label>}
          {!source.pasted && <label><input type="checkbox" checked={!!source.preserve_raw}
            onChange={event => change({ preserve_raw: event.target.checked })} /> Archive raw bytes only</label>}
          <label><input type="checkbox" checked={!!source.keep_whole}
            onChange={event => change({ keep_whole: event.target.checked })} /> Keep whole</label>
          <label>Separator on its own line <input value={source.separator ?? ''}
            onChange={event => change({ separator: event.target.value || undefined })} /></label>
        </details>;
      })}
        </details>
        <div className="actions"><button className="primary" disabled={!sources.length} onClick={() => void begin()}>Continue to analysis</button></div>
      </section>}
      {stage === 2 && <section aria-labelledby="import-analysis">
        <h2 id="import-analysis" tabIndex={-1} ref={stageHeading}>Analyze sources</h2>
        {mode === 'ai' && migration && <MigrationAnalysis state={migration} workspaceId={workspaceId} models={models}
          model={model} selectModel={setModel} onRefresh={onRefreshModels} catalogLoading={catalogLoading}
          catalogError={catalogError} completionSettingsKey={completionSettingsKey} completionLimitsEnabled={completionLimitsEnabled}
          onState={setMigration} onActive={setAnalysisActive} />}
        {mode === 'manual' && <p className="hint">{rows?.length ?? 0} local sections found across {sources.length} sources. Manual import uses no provider requests.</p>}
        <div className="actions">
          <button disabled={analysisActive} onClick={() => setStage(1)}>Back to sources</button>
          <button className="primary" disabled={analysisActive || !!migration?.already_imported} onClick={() => void run(async () => {
            if (mode === 'ai') {
              if (!migration?.session) return;
              setDraftReview(await api<MigrationReview>(route + '/analysis/' + migration.session + '/review', undefined, workspaceId));
            }
            setStage(3);
          })}>Continue to draft review</button>
        </div>
      </section>}
      {stage === 3 && <div className="actions">
        <button onClick={() => setStage(2)}>Back to analysis</button>
      </div>}
      {stage === 3 && <h2 tabIndex={-1} ref={stageHeading}>Review and import drafts</h2>}
      {mode === 'ai' && draftReview && <div hidden={stage !== 3}>
        <ReviewMigration key={draftReview.confirmation} review={draftReview} chapters={project.chapters} renderMarkdown={renderMarkdown}
          incomplete={!!migration?.batches?.some(batch => !batch.successful)} onCommit={body => void run(async () => {
            await api(route + '/analysis/' + migration?.session + '/commit', body, workspaceId);
            await imported();
          })} />
      </div>}
      {mode === 'manual' && stage === 3 && <>
      <div className="actions">
        <button disabled={!sources.length} onClick={() => void run(async () => {
          const next = await api<Preview>(route + '/preview', payload, workspaceId);
          setPreview(next);
          if (next.already_imported) {
            setRows(undefined);
            setNotice('These exact sources already have an archived snapshot.');
          } else setRows(next.parts);
        })}>{rows ? 'Preview decisions' : 'Preview sources'}</button>
        <button className="primary" disabled={!preview || preview.already_imported || preview.issues.length > 0 ||
          preview.sources.some(source => source.issue)} onClick={() => void run(async () => {
          await api(route + '/commit', { ...payload, confirmation: preview?.confirmation }, workspaceId);
          await imported();
        })}>Archive sources and create drafts</button>
      </div>
      {preview?.issues?.map(text => <p key={text} className="hint">{text}</p>)}
      {rows?.map((row, index) => <details className="optional" key={row.source + ':' + row.start}>
        <summary>{row.title || 'Untitled section'} · {row.action} · characters {row.start + 1}–{row.end}</summary>
        <SourceText text={row.text} />
        <label>Edit title <input value={row.title} maxLength={240} onChange={event => update(index, { title: event.target.value })} /></label>
        <label>Aliases, one per line <textarea rows={2} value={row.aliases.join('\n')}
          onChange={event => update(index, { aliases: event.target.value.split('\n') })} /></label>
        <label>Set category <select value={row.category ?? ''} onChange={event =>
          update(index, { category: (event.target.value as Category) || null })}>
          <option value="">Unassigned</option>
          {Object.entries(categories).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
        </select></label>
        <label>Decision <select value={row.action} onChange={event => update(index, { action: event.target.value as Part['action'] })}>
          <option value="unassigned">Leave unassigned</option><option value="create">Create draft</option>
          <option value="separate">Keep separate</option><option value="link">Link existing</option>
          <option value="update">Propose update to existing entry</option><option value="skip">Skip</option>
        </select></label>
        {row.category === 'directive' && <p className="hint">Writing rules become a draft directive when you choose to create them.</p>}
        {row.batch_matches.map(match => <details className="optional" key={match}>
          <summary>Possible batch match · {rows[match]?.title}</summary>
          <div className="bible-comparison"><SourceText text={row.text} /><SourceText text={rows[match]?.text ?? ''} /></div>
        </details>)}
        {row.matches.map(match => <details className="optional" key={match.path}>
          <summary>Possible saved match · {match.title}</summary>
          <div className="bible-comparison"><SourceText text={row.text} /><SourceText text={match.body ?? 'Markdown unavailable.'} /></div>
        </details>)}
        {(row.action === 'link' || row.action === 'update') && <label>Saved entry <select value={row.existing_path ?? ''}
          onChange={event => update(index, { existing_path: event.target.value || null })}>
          <option value="">Choose a match</option>
          {row.matches.filter(match => match.body !== null).map(match => <option key={match.path} value={match.path}>{match.title} · {match.path}</option>)}
        </select></label>}
        {row.action === 'update' && <label>Proposed replacement text <textarea rows={6} value={row.merged_body ?? ''}
          onChange={event => update(index, { merged_body: event.target.value })} /></label>}
        <div className="actions">
          <label>Character offset <input type="number" min={1} max={row.end - row.start - 1} value={split[index] ?? ''}
            onChange={event => setSplit({ ...split, [index]: event.target.value })} /></label>
          <button onClick={() => splitAt(index)}>Split here</button>
          <button disabled={rows[index + 1]?.source !== row.source} onClick={() => mergeNext(index)}>Merge with next section</button>
        </div>
      </details>)}
      </>}
      <details className="optional" ref={archivePanel}>
      <summary>Source archive and authority</summary>
      <p>Current authority · {sourceLabel}</p>
      {status?.analyses.map(item => <div className="actions" key={item.session}>
        <button disabled={analysisActive} onClick={() => void run(async () => {
          const saved = await api<MigrationState>(route + '/analysis/' + item.session, undefined, workspaceId);
          setMode('ai'); setMigration(saved); setDraftReview(undefined); setStage(2);
        })}>Resume analysis · {item.sources.join(', ')}</button>
      </div>)}
      {status?.pending.map(id => <div className="notice" key={id}>
        <p>Interrupted import · {id.slice(0, 12)}</p>
        <button onClick={() => void run(async () => {
          await api(route + '/resume/' + id, {}, workspaceId); await refresh(); await onChange();
        })}>Resume staged import</button>
        {rollback === id ? <>
          <p>Roll back generated drafts and retain the archived source bytes.</p>
          <button onClick={() => void run(async () => {
            await api(route + '/rollback/' + id, {}, workspaceId); setRollback(undefined); await refresh(); await onChange();
          })}>Confirm rollback</button>
          <button onClick={() => setRollback(undefined)}>Cancel</button>
        </> : <button onClick={() => setRollback(id)}>Roll back staged import</button>}
      </div>)}
      {status?.snapshots.map(snapshot => <details className="optional" key={snapshot.id} open>
        <summary>{labels[snapshot.label]} · {snapshot.archived_at.slice(0, 19).replace('T', ' ')}
          {snapshot.id === status.authority.baseline ? ' · Selected baseline' : ''}</summary>
        <div className="actions">
          {snapshot.label === 'paige' && status.authority.owner !== 'novela' &&
            snapshot.id !== status.authority.baseline && <button onClick={() =>
              setConfirmation({ id: snapshot.id, transfer: false })}>Select as Paige baseline</button>}
          {snapshot.id === status.authority.baseline && status.authority.owner !== 'novela' &&
            <button onClick={() => setConfirmation({ id: snapshot.id, transfer: true })}>Make Novela the source of truth</button>}
          {status.authority.baseline && snapshot.id !== status.authority.baseline && <button onClick={() => void run(async () =>
            setComparison(await api<Comparison>(route + '/compare/' + snapshot.id, undefined, workspaceId)))}>Compare with Paige baseline</button>}
        </div>
        {snapshot.sources.map((source, index) => <button key={index} onClick={() => void run(async () => {
          const endpoint = route + '/original/' + snapshot.id + '/' + index;
          const data = await api<{ text: string | null }>(endpoint, undefined, workspaceId);
          setOriginal({ name: source.name, text: data.text, url: '/api' + endpoint + '?download=true' });
        })}>View original · {source.name}</button>)}
        {snapshot.analysis && <button onClick={() => void run(async () => {
          setMode('ai'); setStage(2); setDraftReview(undefined);
          setMigration(await api<MigrationState>(route + '/analysis/' + snapshot.analysis?.session, undefined, workspaceId));
        })}>View saved analysis batches</button>}
        {snapshot.parts.map((part, index) => part.update ? <ArchivedUpdate key={index} part={part} snapshot={snapshot}
          project={project} reconcile={status.authority.owner !== 'novela' && (!!status.authority.baseline || snapshot.label !== 'other')}
          onApply={body => void run(async () => {
            await api(route + '/update/' + snapshot.id + '/' + index, body, workspaceId);
            await refresh(); await onChange(); setNotice('Reviewed changes applied to the existing entry.');
          })} /> : !part.path && <p className="hint" key={index}>
          {part.title} · {part.action} · source {part.source + 1}, characters {part.start + 1}–{part.end}
          {part.existing_path && ' · ' + part.existing_path}
        </p>)}
        {snapshot.entries.map(entry => <details className="optional" key={entry.path}>
          <summary>{entry.title} · {entry.status} {entry.reviewed ? '· reviewed' : '· review needed'}</summary>
          {entry.status !== 'missing' && <>
            {entry.category && <button onClick={() => onOpenEntry(entry)}>Open in Story Bible</button>}
            <SourceText text={entry.body} />
            {snapshot.parts.find(part => part.path === entry.path)?.import_details?.map(detail =>
              <details className="optional" key={detail.id}><summary>{detail.label} · source evidence</summary>
                <EvidenceQuotes citations={detail.citations} sources={snapshot.sources} />
              </details>)}
            <label><input type="checkbox" checked={!!review[entry.path]} onChange={event => {
              const next = { ...review };
              if (event.target.checked) next[entry.path] = {
                availability: entry.available_after ?? (entry.reviewed || !(snapshot.analysis || snapshot.require_availability) ? '*' : ''),
                resolution: false,
              };
              else delete next[entry.path];
              setReview(next);
            }} /> Select for context approval</label>
            {review[entry.path] && <>
              <label>Available after <select value={review[entry.path].availability} onChange={event =>
                setReview({ ...review, [entry.path]: { ...review[entry.path], availability: event.target.value } })}>
                <option value="">Choose availability</option>
                <option value="*">From the beginning</option>
                {project.chapters.filter(chapter => chapter.canon_status === 'canonical' || chapter.id === entry.available_after)
                  .map(chapter => <option key={chapter.id} value={chapter.id}>{chapter.title}</option>)}
              </select></label>
              {status.authority.baseline && status.authority.owner !== 'novela' &&
                <label><input type="checkbox" checked={review[entry.path].resolution} onChange={event =>
                  setReview({ ...review, [entry.path]: { ...review[entry.path], resolution: event.target.checked } })} />
                I reviewed this text against the selected Paige baseline and resolved the conflict</label>}
            </>}
          </>}
        </details>)}
      </details>)}
      {selectedEntries.length > 0 && <button className="primary" disabled={selectedEntries.some(([, item]) => !item.availability)}
        onClick={() => void run(async () => {
        const entries = status?.snapshots.flatMap(snapshot => snapshot.entries) ?? [];
        setStatus(await api<Status>(route + '/approve', { project_sha256: status?.project_sha256,
          entries: selectedEntries.map(([path, selection]) => ({
            path, sha256: entries.find(entry => entry.path === path)?.sha256,
            available_after: selection.availability === '*' ? null : selection.availability,
            availability_confirmed: !!selection.availability, resolution: selection.resolution,
          })) }, workspaceId));
        setReview({}); await onChange(); setNotice('Selected references approved.');
      })}>Approve selected for context ({selectedEntries.length})</button>}
      {confirmation && baseline && <div className="notice">
        <h2>{confirmation.transfer ? 'Confirm transfer to Novela' : 'Confirm Paige baseline'}</h2>
        <p>{baseline.sources.map(source => source.name).join(', ')} · {baseline.archived_at}</p>
        <p className="hint">{baseline.id}</p>
        <p>{Object.values(status?.comparison_counts ?? {}).reduce<number>((total, count) => total + (count ?? 0), 0)} differences, omissions, additions or uncertain matches across comparison snapshots.</p>
        <p>{status?.snapshots.reduce((count, snapshot) => count + snapshot.parts.filter(part => !part.path).length, 0)} unassigned, skipped or linked sections ·
          {' '}{status?.snapshots.flatMap(snapshot => snapshot.entries).filter(entry => !entry.reviewed).length} references awaiting review.</p>
        <p>{confirmation.transfer
          ? 'Novela will govern future local review. Existing drafts still require individual approval. Open discrepancies and archived source versions are preserved.'
          : 'Previously reviewed imports will require review against this version before they can be used again.'}</p>
        <div className="actions">
          <button className="primary" onClick={() => void run(async () => {
            setStatus(await api<Status>(route + (confirmation.transfer ? '/transfer' : '/baseline'),
              { baseline: confirmation.id, confirmed: true, project_sha256: status?.project_sha256 }, workspaceId));
            setConfirmation(undefined); setComparison(undefined); setReview({}); await onChange();
          })}>Confirm {confirmation.transfer ? 'transfer' : 'baseline'}</button>
          <button onClick={() => setConfirmation(undefined)}>Cancel</button>
        </div>
      </div>}
      {comparison && <section className="optional">
        <h2>Compare with Paige baseline</h2>
        <button onClick={() => setComparison(undefined)}>Close comparison</button>
        {comparison.rows.map((row, index) => <details className="optional" key={index} open={row.state !== 'same'}>
          <summary>{row.baseline?.title ?? row.reference[0]?.title} · {row.state}</summary>
          <div className="bible-comparison"><div><h3>Paige baseline</h3><SourceText text={row.baseline?.text ?? 'Absent'} /></div>
            <div><h3>Comparison source</h3>{row.reference.length ? row.reference.map((item, position) =>
              <SourceText key={position} text={item.text} />) : <SourceText text="Absent" />}</div></div>
        </details>)}
      </section>}
      {original && <section className="optional">
        <h2>{original.name}</h2><button onClick={() => setOriginal(undefined)}>Close original</button>
        <SourceText text={original.text ?? 'Raw snapshot'} /><a href={original.url}>Download archived bytes</a>
      </section>}
      </details>
    </fieldset>
  </section>;
}
