import { useEffect, useState } from 'react';
import { api, type Project } from './api';

const route = '/bible-import';
const labels = { paige: 'Paige baseline', working: 'Working reference', other: 'Other' };
const categories = {
  character: 'Character', location: 'Location', relationship: 'Relationship', lore: 'Lore', directive: 'Writing rules',
};
type Label = keyof typeof labels;
type Category = keyof typeof categories;
type Source = { name: string; encoded?: string; pasted?: string; encoding?: string; separator?: string;
  keep_whole?: boolean; preserve_raw?: boolean };
type SourceInfo = { name: string; encoding: string | null; bytes: number; sha256: string; pasted: boolean;
  sample?: string; windows_sample?: string; issue?: string };
type Decision = { source: number; start: number; end: number; title: string; category: Category | null; aliases: string[];
  action: 'unassigned' | 'skip' | 'create' | 'separate' | 'link' | 'merge'; existing_path: string | null;
  merged_body: string | null };
type Part = Decision & { text: string; matches: { title: string; path: string; body: string | null }[];
  batch_matches: number[] };
type Saved = Omit<Decision, 'merged_body'> & { path?: string };
type Reviewed = { path: string; sha256: string; title: string; status: string; body: string; reviewed: boolean;
  available_after?: string };
type Snapshot = { id: string; label: Label; sources: SourceInfo[]; parts: Saved[]; entries: Reviewed[];
  archived_at: string };
type Status = { authority: { baseline?: string; owner?: string }; snapshots: Snapshot[]; pending: string[];
  project_sha256: string; comparison_counts: Record<string, number | null> };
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

export function BibleImport({ project, onClose, onChange }: {
  project: Project; onClose: () => void; onChange: () => Promise<void>;
}) {
  const workspaceId = project.workspace_id;
  const [status, setStatus] = useState<Status>();
  const [label, setLabel] = useState<Label>('other');
  const [sources, setSources] = useState<Source[]>([]);
  const [paste, setPaste] = useState('');
  const [preview, setPreview] = useState<Preview>();
  const [rows, setRows] = useState<Part[]>();
  const [split, setSplit] = useState<Record<number, string>>({});
  const [confirmation, setConfirmation] = useState<{ id: string; transfer: boolean }>();
  const [review, setReview] = useState<Record<string, { available_after: string | null; resolution: boolean }>>({});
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

  function invalidate(reset = false) {
    setPreview(undefined);
    setNotice('');
    if (reset) { setRows(undefined); setSplit({}); }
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
  const payload = { label, sources, parts: rows?.map(decision) };
  const sourceLabel = status?.authority.owner === 'novela' ? 'Novela' :
    status?.authority.baseline ? 'Paige' : 'No Paige baseline selected';
  const selectedEntries = Object.entries(review);
  const baseline = status?.snapshots.find(snapshot => snapshot.id === confirmation?.id);

  return <section className="chapter-editor bible-entry" aria-labelledby="bible-import-heading">
    <h1 id="bible-import-heading">Import Story Bible</h1>
    {issue && <p className="notice" role="alert">{issue}</p>}
    {notice && <p className="notice" role="status">{notice}</p>}
    <fieldset disabled={busy}>
      <div className="actions"><button onClick={onClose}>Back to workspace</button></div>
      <label>Source label <select value={label} onChange={event => { setLabel(event.target.value as Label); invalidate(); }}>
        {Object.entries(labels).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
      </select></label>
      <label>Local files <input type="file" multiple onChange={event => {
        const files = Array.from(event.target.files ?? []);
        event.target.value = '';
        void run(async () => {
          if (files.some(file => file.size > 4 * 1024 * 1024)) throw new Error('Each source is limited to 4 MiB.');
          const incoming = await Promise.all(files.map(async file => ({ name: file.name, encoded: await encodeFile(file) })));
          setSources(previous => [...previous, ...incoming]);
          invalidate(true);
        });
      }} /></label>
      <label>Paste text <textarea rows={4} value={paste} onChange={event => setPaste(event.target.value)} /></label>
      <button disabled={!paste.length} onClick={() => {
        setSources([...sources, { name: 'Pasted text ' + (sources.length + 1), pasted: paste }]);
        setPaste('');
        invalidate(true);
      }}>Add pasted text</button>
      {sources.map((source, index) => {
        const info = preview?.sources?.[index];
        function change(values: Partial<Source>) {
          setSources(sources.map((item, position) => position === index ? { ...item, ...values } : item));
          invalidate(true);
        }
        return <details key={index} className="optional" open>
          <summary>{source.name} {info && ' · ' + info.bytes + ' bytes · ' + (info.encoding ?? 'raw')}</summary>
          {info?.issue && <p role="alert">{info.issue}</p>}
          {info?.sample && <SourceText text={info.sample} />}
          {info?.windows_sample && <><p>Windows-1252 sample</p><SourceText text={info.windows_sample} /></>}
          {!source.pasted && <label>Encoding <select value={source.encoding ?? 'utf-8'} disabled={source.preserve_raw}
            onChange={event => change({ encoding: event.target.value })}>
            <option>utf-8</option><option>windows-1252</option>
          </select></label>}
          {!source.pasted && <label><input type="checkbox" checked={!!source.preserve_raw}
            onChange={event => change({ preserve_raw: event.target.checked })} /> Preserve raw bytes</label>}
          <label><input type="checkbox" checked={!!source.keep_whole}
            onChange={event => change({ keep_whole: event.target.checked })} /> Keep whole</label>
          <label>Separator on its own line <input value={source.separator ?? ''}
            onChange={event => change({ separator: event.target.value || undefined })} /></label>
          <button onClick={() => { setSources(sources.filter((_, position) => position !== index)); invalidate(true); }}>Remove source</button>
        </details>;
      })}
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
          setSources([]); invalidate(true);
          await refresh(); await onChange();
          setNotice('Sources archived. Imported entries are ready for individual review.');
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
          <option value="merge">Create reviewed merge draft</option><option value="skip">Skip</option>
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
        {(row.action === 'link' || row.action === 'merge') && <label>Saved entry <select value={row.existing_path ?? ''}
          onChange={event => update(index, { existing_path: event.target.value || null })}>
          <option value="">Choose a match</option>
          {row.matches.filter(match => match.body !== null).map(match => <option key={match.path} value={match.path}>{match.title} · {match.path}</option>)}
        </select></label>}
        {row.action === 'merge' && <label>Reviewed merge text <textarea rows={6} value={row.merged_body ?? ''}
          onChange={event => update(index, { merged_body: event.target.value })} /></label>}
        <div className="actions">
          <label>Character offset <input type="number" min={1} max={row.end - row.start - 1} value={split[index] ?? ''}
            onChange={event => setSplit({ ...split, [index]: event.target.value })} /></label>
          <button onClick={() => splitAt(index)}>Split here</button>
          <button disabled={rows[index + 1]?.source !== row.source} onClick={() => mergeNext(index)}>Merge with next section</button>
        </div>
      </details>)}
      <h2>Source archive and authority</h2>
      <p>Current authority · {sourceLabel}</p>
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
        {snapshot.parts.filter(part => !part.path).map((part, index) => <p className="hint" key={index}>
          {part.title} · {part.action} · source {part.source + 1}, characters {part.start + 1}–{part.end}
          {part.existing_path && ' · ' + part.existing_path}
        </p>)}
        {snapshot.entries.map(entry => <details className="optional" key={entry.path}>
          <summary>{entry.title} · {entry.status} {entry.reviewed ? '· reviewed' : '· review needed'}</summary>
          {entry.status !== 'missing' && <>
            <SourceText text={entry.body} />
            <label><input type="checkbox" checked={!!review[entry.path]} onChange={event => {
              const next = { ...review };
              if (event.target.checked) next[entry.path] = { available_after: entry.available_after ?? null, resolution: false };
              else delete next[entry.path];
              setReview(next);
            }} /> Select for context approval</label>
            {review[entry.path] && <>
              <label>Available after <select value={review[entry.path].available_after ?? ''} onChange={event =>
                setReview({ ...review, [entry.path]: { ...review[entry.path], available_after: event.target.value || null } })}>
                <option value="">From the beginning</option>
                {project.chapters.map(chapter => <option key={chapter.id} value={chapter.id}>{chapter.title}</option>)}
              </select></label>
              {status.authority.baseline && status.authority.owner !== 'novela' &&
                <label><input type="checkbox" checked={review[entry.path].resolution} onChange={event =>
                  setReview({ ...review, [entry.path]: { ...review[entry.path], resolution: event.target.checked } })} />
                I reviewed this text against the selected Paige baseline and resolved the conflict</label>}
            </>}
          </>}
        </details>)}
      </details>)}
      {selectedEntries.length > 0 && <button className="primary" onClick={() => void run(async () => {
        const entries = status?.snapshots.flatMap(snapshot => snapshot.entries) ?? [];
        setStatus(await api<Status>(route + '/approve', { project_sha256: status?.project_sha256,
          entries: selectedEntries.map(([path, selection]) => ({
            path, sha256: entries.find(entry => entry.path === path)?.sha256, ...selection,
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
    </fieldset>
  </section>;
}
