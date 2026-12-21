import { useEffect, useRef, useState } from 'react';
import { api, errorMessage, put, type Chapter } from './api';

export type ContinuityProposal = { index: number; kind: string; subjects: string[]; description: string; evidence: string };
type Detail = Omit<ContinuityProposal, 'index'> & {
  private_note: string; knowledge: string | null; knowers: string[]; reader_reveal_after: string | null;
  available_after: string | null; origin_chapter: string | null; origin_id: string | null;
  development: string | null; dismissed: boolean;
};
type Row = Detail & {
  id: string; chapter_id: string; title: string; sha256: string; source_body_sha256: string;
  eligible: boolean; stale: boolean; status: string; span: [number, number] | null; paragraph: string | null;
  match?: string;
};
export type ContinuityChoice = Pick<Row, 'id' | 'chapter_id' | 'sha256' | 'source_body_sha256'> & {
  excerpt: 'quote' | 'paragraph';
};
type Archive = { records: Row[]; suggestions: Row[]; issues: string[]; file_hashes: Record<string, string> };
const kinds = ['detail', 'promise', 'object', 'trait', 'relationship', 'knowledge', 'foreshadowing'];
const empty: Detail = { kind: 'detail', subjects: [], description: '', evidence: '', private_note: '', knowledge: null,
  knowers: [], reader_reveal_after: null, available_after: null, origin_chapter: null, origin_id: null,
  development: null, dismissed: false };

function fields(row: Row): Detail {
  return Object.fromEntries(Object.keys(empty).map(key => [key, row[key as keyof Detail]])) as Detail;
}

export function Continuity({ chapter, chapterId, workspace, instruction, summaries, choices, onChoices, onOpen,
  disabled, proposal, onCancelProposal, onSavedProposal, titles, destinationQuery }: {
  chapter: Chapter; chapterId: string; workspace: string; instruction: string; summaries: string[];
  choices: ContinuityChoice[]; onChoices: (value: ContinuityChoice[]) => void; onOpen: (id: string) => void;
  titles: [string, string][]; disabled: boolean; proposal?: ContinuityProposal;
  onCancelProposal?: () => void; onSavedProposal?: () => void; destinationQuery?: string;
}) {
  const [archive, setArchive] = useState<Archive | null>(null);
  const [query, setQuery] = useState('');
  const [browse, setBrowse] = useState(false);
  const [openOnly, setOpenOnly] = useState(false);
  const [edit, setEdit] = useState<Detail | null>(proposal ? {
    ...empty, kind: proposal.kind, evidence: proposal.evidence, description: proposal.description, subjects: proposal.subjects,
  } : null);
  const [editingId, setEditingId] = useState<string>();
  const [span, setSpan] = useState<[number, number]>();
  const [quote, setQuote] = useState('');
  const [error, setError] = useState('');
  const [working, setWorking] = useState(false);
  const source = useRef<HTMLTextAreaElement>(null);
  const body = chapter.manuscript.body;
  const normalized = body.replace(/\r\n/g, '\n');

  const listKey = JSON.stringify(summaries);
  const route = '/chapters/' + encodeURIComponent(chapterId) + '/continuity';
  const archiveRoute = route + (destinationQuery ? '?' + destinationQuery : '');

  useEffect(() => {
    let ignore = false;
    api<Archive>(archiveRoute, { instruction, summaries: JSON.parse(listKey) }, workspace).then(data => {
      if (!ignore) setArchive(data);
    }).catch(err => { if (!ignore) setError(errorMessage(err)); });
    return () => { ignore = true; };
  }, [archiveRoute, instruction, listKey, workspace, body]);

  function selectOffsets(start: number, end: number) {
    const boundaries = [...body.matchAll(/\r\n|[\s\S]/gu)].map(match => match.index!);
    boundaries.push(body.length);
    const first = boundaries.indexOf(start), last = boundaries.indexOf(end);
    if (first === -1 || last === -1) return;
    setSpan([first, last]);
    setQuote(body.slice(start, end));
    requestAnimationFrame(() => {
      source.current?.focus();
      source.current?.setSelectionRange(body.slice(0, start).replace(/\r\n/g, '\n').length,
        body.slice(0, end).replace(/\r\n/g, '\n').length);
    });
  }

  useEffect(() => {
    if (!proposal) return;
    const at = body.indexOf(proposal.evidence);
    if (at >= 0 && body.indexOf(proposal.evidence, at + 1) < 0) {
      selectOffsets(at, at + proposal.evidence.length);
    }
  }, [proposal, body]);

  function readSelection() {
    const input = source.current;
    if (!input || input.selectionStart === input.selectionEnd) return;
    const selection: [number, number] = [Array.from(normalized.slice(0, input.selectionStart)).length,
      Array.from(normalized.slice(0, input.selectionEnd)).length];
    const chars = body.match(/\r\n|[\s\S]/gu) ?? [];
    setSpan(selection);
    setQuote(chars.slice(...selection).join(''));
  }

  async function update(action: () => Promise<unknown>) {
    setWorking(true); setError('');
    try {
      await action();
      const refreshed = await api<Archive>(route, { instruction, summaries }, workspace);
      setArchive(refreshed);
      onChoices(choices.filter(choice => refreshed.records.some(row =>
        row.id === choice.id && row.sha256 === choice.sha256 && row.eligible)));
    } catch (err) { setError(errorMessage(err)); }
    finally { setWorking(false); }
  }

  const active = disabled || working;
  const origins = archive?.records.filter(row => !row.dismissed && !row.origin_id && row.chapter_id !== chapterId) ?? [];
  const suggested = archive?.suggestions ?? [];
  const attached = archive?.records.filter(row => choices.some(choice => choice.chapter_id === row.chapter_id
    && choice.id === row.id) && !suggested.some(item => item.chapter_id === row.chapter_id && item.id === row.id)) ?? [];
  const displayed = browse ? archive?.records.filter(row =>
    (!openOnly || row.status === 'open') && [row.title, row.evidence, row.kind, row.description, ...row.subjects]
      .join(' ').normalize('NFKC').toLowerCase().includes(query.normalize('NFKC').toLowerCase())) : [...suggested, ...attached];
  return <section className={proposal ? 'continuity-panel chapter-editor' : 'continuity-panel'}>
    {proposal && <h3>Review continuity detail</h3>}
    {error && <p role="alert">{error}</p>}
    {archive?.issues.map(issue => <p className="notice" key={issue}>{issue}</p>)}
    {edit && proposal && <fieldset disabled={active}>
      <label htmlFor="continuity-source">Select the exact passage in the saved manuscript</label>
      <textarea id="continuity-source" ref={source} rows={7} readOnly value={normalized} onSelect={readSelection} />
      <form onSubmit={event => {
        event.preventDefault();
        if (!span) return;
        void update(async () => {
          await put(route, { id: editingId, sha256: archive?.file_hashes[chapterId] ?? null, source_body_sha256: chapter.source_body_sha256,
            selection: span, detail: { ...edit, evidence: quote } }, workspace);
          if (!editingId) onSavedProposal?.();
          setEdit(null); setEditingId(undefined);
        });
      }}>
        {quote && <blockquote>{quote}</blockquote>}
        {!editingId && !quote && <p>Select the correct occurrence of “{proposal.evidence}”.</p>}
        <label>Kind <select value={edit.kind} onChange={e => setEdit({ ...edit, kind: e.target.value })}>
          {kinds.map(kind => <option key={kind} value={kind}>{kind[0].toUpperCase() + kind.slice(1)}</option>)}</select></label>
        <label>Description <input maxLength={600} value={edit.description} onChange={e => setEdit({ ...edit, description: e.target.value })} /></label>
        <label>Subjects <input placeholder="Comma-separated names" defaultValue={edit.subjects.join(', ')}
          onChange={e => setEdit({ ...edit, subjects: e.target.value.split(',').map(s => s.trim()).filter(Boolean) })} /></label>
        <label>Private note <textarea maxLength={2000} value={edit.private_note} onChange={e => setEdit({ ...edit, private_note: e.target.value })} /></label>
        <details>
          <summary>Timeline and knowledge</summary>
          <label>Original record <select value={edit.origin_id ?? ''} onChange={e => {
            const origin = origins.find(row => row.id === e.target.value);
            setEdit({ ...edit, origin_chapter: origin?.chapter_id ?? null, origin_id: origin?.id ?? null,
              development: origin ? 'fulfillment' : null });
          }}>
            <option value="">New detail</option>
            {origins.map(row => <option key={row.id} value={row.id}>{row.title} · {row.evidence.slice(0, 90)}</option>)}
          </select></label>
          {edit.origin_id && <label>Development <select value={edit.development ?? ''} onChange={e => setEdit({ ...edit, development: e.target.value })}>
            {['fulfillment', 'abandonment', 'correction', 'change', 'discovery'].map(kind => <option key={kind}>{kind}</option>)}
          </select></label>}
          <label>Knowledge <select value={edit.knowledge ?? ''} onChange={e => setEdit({ ...edit, knowledge: e.target.value || null })}>
            <option value="">Unspecified</option><option value="claim">Reported claim</option>
            <option value="belief">Belief</option><option value="fact">Established fact</option>
          </select></label>
          <label>Knowers <input defaultValue={edit.knowers.join(', ')} onChange={e =>
            setEdit({ ...edit, knowers: e.target.value.split(',').map(s => s.trim()).filter(Boolean) })} /></label>
          <label>Reader reveal after <select value={edit.reader_reveal_after ?? ''} onChange={e =>
            setEdit({ ...edit, reader_reveal_after: e.target.value || null })}>
            <option value="">Unspecified</option>{titles.map(([id, title]) => <option key={id} value={id}>{title}</option>)}
          </select></label>
        </details>
        <div className="actions"><button type="submit" disabled={!quote.trim() || !archive}>Save detail</button>
          <button type="button" onClick={onCancelProposal}>Cancel</button></div>
      </form>
    </fieldset>}
    <div className="actions">
      <button type="button" disabled={active} onClick={() => setBrowse(!browse)}>{browse ? 'Show suggestions' : 'Browse archive'}</button>
      {browse && <label><input type="checkbox" checked={openOnly} onChange={e => setOpenOnly(e.target.checked)} /> Open promises</label>}
    </div>
    {browse && <label>Search continuity <input value={query} onChange={e => setQuery(e.target.value)} /></label>}
    {archive && !displayed?.length && <p className="hint">{browse ? 'No matching records.' : 'No local matches. Browse the archive for other marked details.'}</p>}
    {displayed?.map(row => {
      const selected = choices.find(choice => choice.id === row.id && choice.chapter_id === row.chapter_id);
      const excerpt = selected?.excerpt === 'paragraph' ? row.paragraph ?? row.evidence : row.evidence;
      const tokens = Math.ceil(new TextEncoder().encode(excerpt).length / 4);
      return <article className="notice" key={row.chapter_id + '/' + row.id}>
        <strong>{row.title} · {row.kind} · {row.status}</strong>
        {row.subjects.length > 0 && <p>{row.subjects.join(', ')}</p>}
        {row.match && <p className="hint">Matched {row.match}</p>}
        {row.kind === 'knowledge' && <p className="hint">{row.knowledge ?? 'Unspecified knowledge'} · {row.knowers.join(', ') || 'Knowers unspecified'}</p>}
        <blockquote>{excerpt}</blockquote>
        {browse && row.description && <p>{row.description}</p>}
        {browse && row.private_note && <p>Private note · {row.private_note}</p>}
        <div className="actions">
          <button type="button" disabled={active} onClick={() => onOpen(row.chapter_id)}>Open source</button>
          {(row.eligible || selected) && <label><input type="checkbox" checked={!!selected} disabled={active}
            onChange={e => onChoices(e.target.checked ? [...choices, { chapter_id: row.chapter_id, id: row.id,
              sha256: row.sha256, source_body_sha256: row.source_body_sha256, excerpt: 'quote' }]
              : choices.filter(choice => choice !== selected))} /> Include excerpt · about {tokens} tokens</label>
          }
          {!row.eligible && <small>{row.stale ? 'Source changed. Select and confirm the passage again.' : 'Ineligible at this point in the story.'}</small>}
          {selected && row.paragraph && row.paragraph !== row.evidence && <label>Excerpt <select value={selected.excerpt}
            onChange={e => onChoices(choices.map(item => item === selected ?
              { ...item, excerpt: e.target.value as ContinuityChoice['excerpt'] } : item))}>
            <option value="quote">Quotation</option><option value="paragraph">Containing paragraph</option>
          </select></label>}
          {proposal && row.chapter_id === chapterId && !row.dismissed && <>
            <button disabled={active} onClick={() => {
              setEditingId(row.id); setEdit(fields(row)); setSpan(undefined); setQuote('');
              if (row.span) {
                const chars = Array.from(body);
                selectOffsets(chars.slice(0, row.span[0]).join('').length, chars.slice(0, row.span[1]).join('').length);
              }
            }}>{row.stale ? 'Reconfirm or reselect' : 'Edit detail'}</button>
            <button disabled={active} onClick={() => void update(() => api(route + '/' + row.id + '/dismiss',
              { sha256: row.sha256 }, workspace))}>Dismiss</button>
          </>}
        </div>
      </article>;
    })}
  </section>;
}
