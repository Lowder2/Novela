import type { BibleSummary, ChapterSummary } from './api';

export type StateKind = 'outfit' | 'presentation' | 'condition' | 'relationship';
type Source = { id: string; chapter_id: string; evidence?: string | null; source_body_sha256?: string | null };
export type StateChange = Source & {
  kind: StateKind; phase: 'opening' | 'ending'; label: string;
  value?: string | null; outfit_id?: string | null; other_path?: string | null;
};
export type ReferenceNote = Source & { available_after?: string | null; category: typeof noteCategories[number]; value: string };
export type CharacterHistory = { changes: StateChange[]; notes: ReferenceNote[] };
type Incoming = StateChange & { character: string; path: string };
type LinkedNote = BibleSummary & { body: string; source_chapter?: string | null };
export type HistoryDetails = {
  history: CharacterHistory;
  chapter_state: Record<'opening' | 'ending', StateChange[]>;
  incoming: Incoming[];
  incoming_state?: Record<'opening' | 'ending', Incoming[]>;
  linked_notes: LinkedNote[];
  characters: BibleSummary[];
};

const noteCategories = ['background', 'history', 'training', 'ability', 'possession', 'discovery', 'other'] as const;
const relationshipLabels = ['Trust', 'Friendship', 'Loyalty', 'Romance', 'Rivalry', 'Hostility', 'Family', 'Professional'];
const stateKinds: Record<StateKind, string> = {
  outfit: 'Outfit', presentation: 'Presentation', condition: 'Temporary condition', relationship: 'Relationship',
};

function SourceEvidence({ evidence }: { evidence?: string | null }) {
  if (!evidence) return null;
  return <details className="optional"><summary>Original manuscript evidence</summary><blockquote>{evidence}</blockquote></details>;
}

export function CharacterHistoryEditor({ mode, details, history, chapters, chapterId, outfits, onChange, onOpenEntry }: {
  mode: 'Chapter state' | 'Reference notes'; details: HistoryDetails; history: CharacterHistory;
  chapters: ChapterSummary[]; chapterId: string; outfits: { id: string; name: string }[];
  onChange: (history: CharacterHistory) => void; onOpenEntry: (entry: BibleSummary) => void;
}) {
  const title = (id: string) => chapters.find(item => item.id === id)?.title ?? id;
  const chapterOptions = chapters.map(chapter => <option key={chapter.id} value={chapter.id}>{chapter.title}</option>);
  const characterName = (path: string) => details.characters.find(item => item.path === path)?.title ?? 'Unavailable character';
  const stateLabel = (item: StateChange) => item.other_path
    ? item.label + ' toward ' + characterName(item.other_path) : item.label || stateKinds[item.kind];
  const stateValue = (item: StateChange) => item.outfit_id
    ? outfits.find(outfit => outfit.id === item.outfit_id)?.name ?? 'Unavailable outfit' : item.value || 'Cleared';

  if (mode === 'Reference notes') return <>
    {noteCategories.map(category => {
      const notes = history.notes.filter(note => note.category === category);
      if (!notes.length) return null;
      return <section key={category}><h3 className="character-category">{category}</h3>{notes.map(note => {
        function edit(values: Partial<ReferenceNote>) {
          onChange({ ...history, notes: history.notes.map(item => item.id === note.id ? { ...note, ...values } : item) });
        }
        return <details className="optional" key={note.id}>
          <summary>{note.value.slice(0, 95) || 'New reference note'} · after {title(note.available_after ?? note.chapter_id)}</summary>
          <label>Category <select value={note.category} onChange={e => edit({ category: e.target.value as ReferenceNote['category'] })}>
            {noteCategories.map(value => <option key={value}>{value}</option>)}
          </select></label>
          <label>Source chapter <select value={note.chapter_id} disabled={!!note.evidence}
            onChange={e => edit({ chapter_id: e.target.value, available_after: null })}>{chapterOptions}</select></label>
          <label>Available after <select value={note.available_after ?? ''} onChange={e => edit({ available_after: e.target.value || null })}>
            <option value="">Source chapter</option>
            {chapters.slice(chapters.findIndex(chapter => chapter.id === note.chapter_id) + 1).map(chapter =>
              <option key={chapter.id} value={chapter.id}>{chapter.title}</option>)}
          </select></label>
          <label>Reference note <textarea rows={3} value={note.value} onChange={e => edit({ value: e.target.value })} /></label>
          <SourceEvidence evidence={note.evidence} />
          <button type="button" onClick={() => onChange({ ...history, notes: history.notes.filter(item => item.id !== note.id) })}>
            Remove note
          </button>
        </details>;
      })}</section>;
    })}
    <button type="button" onClick={() => onChange({ ...history, notes: [...history.notes,
      { id: crypto.randomUUID(), chapter_id: chapterId, category: 'other', value: '' }] })}>Add reference note</button>
    {!!details.linked_notes.length && <section><h3>Linked lore</h3>
      {details.linked_notes.map(note => <details className="optional" key={note.path}>
        <summary>{note.title} · {note.status ?? 'Untagged'}</summary>
        {note.source_chapter && <p className="hint">Source chapter · {title(note.source_chapter)}</p>}
        {note.available_after && <p className="hint">Available after {title(note.available_after)}</p>}
        <pre className="bible-source-text">{note.body}</pre>
        <button type="button" onClick={() => onOpenEntry(note)}>Open linked lore entry</button>
      </details>)}
    </section>}
  </>;

  function editChange(item: StateChange, values: Partial<StateChange>) {
    onChange({ ...history, changes: history.changes.map(change => change.id === item.id ? { ...item, ...values } : change) });
  }
  return <>
    <h3>{title(chapterId)}</h3>
    <div className="character-state-grid">
      {(['opening', 'ending'] as const).map(phase => <section className="optional" key={phase}>
        <h4>{phase === 'opening' ? 'Opening state' : 'Ending state'}</h4>
        {details.chapter_state[phase]?.length ? <ul>{details.chapter_state[phase].map(item =>
          <li key={item.id}><strong>{stateLabel(item)}</strong> · {stateValue(item)}</li>,
        )}</ul> : <p className="hint">No saved state for this point in the chapter.</p>}
        {!!details.incoming_state?.[phase]?.length && <ul>{details.incoming_state[phase].map(item =>
          <li key={item.id}><strong>{item.label} from {item.character}</strong> · {stateValue(item)}</li>,
        )}</ul>}
      </section>)}
    </div>
    <h3>State changes</h3>
    {[...history.changes].sort((a, b) => chapters.findIndex(chapter => chapter.id === b.chapter_id)
      - chapters.findIndex(chapter => chapter.id === a.chapter_id)).map(item =>
      <details className="optional" key={item.id} open={!item.label && !item.outfit_id || undefined}>
        <summary>{stateLabel(item)} · {title(item.chapter_id)} · {item.phase}</summary>
        <label>Chapter <select value={item.chapter_id} disabled={!!item.evidence}
          onChange={e => editChange(item, { chapter_id: e.target.value })}>{chapterOptions}</select></label>
        <label>Applies at <select value={item.phase} onChange={e => editChange(item, { phase: e.target.value as StateChange['phase'] })}>
          <option value="opening">Opening</option><option value="ending">Ending</option>
        </select></label>
        <label>State type <select value={item.kind} onChange={e => {
          const kind = e.target.value as StateKind;
          editChange(item, { kind, label: kind === 'relationship' ? 'Trust' : '', outfit_id: null, other_path: null });
        }}>{Object.entries(stateKinds).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label>
        {item.kind === 'relationship' ? <>
          <label>Toward <select value={item.other_path ?? ''} onChange={e => editChange(item, { other_path: e.target.value || null })}>
            <option value="">Choose a character</option>
            {details.characters.map(other => <option key={other.path} value={other.path}>{other.title}</option>)}
          </select></label>
          <label>Relationship <select value={item.label} onChange={e => editChange(item, { label: e.target.value })}>
            {relationshipLabels.map(value => <option key={value}>{value}</option>)}
          </select></label>
        </> : item.kind === 'outfit' ? <>
          <label>Outfit variant <select value={item.outfit_id ?? ''}
            onChange={e => editChange(item, { outfit_id: e.target.value || null, value: null })}>
            <option value="">Chapter-specific description</option>
            {outfits.map(outfit => <option key={outfit.id} value={outfit.id}>{outfit.name}</option>)}
          </select></label>
          {!item.outfit_id && <label>Outfit name <input value={item.label} onChange={e => editChange(item, { label: e.target.value })} /></label>}
        </> : <label>Label <input value={item.label} onChange={e => editChange(item, { label: e.target.value })} /></label>}
        {!item.outfit_id && <label>State value <textarea rows={3} value={item.value ?? ''}
          onChange={e => editChange(item, { value: e.target.value || null })} />
          <small className="hint">Leave blank to clear the inherited value at this point.</small>
        </label>}
        <SourceEvidence evidence={item.evidence} />
        <button type="button" onClick={() => onChange({ ...history, changes: history.changes.filter(change => change.id !== item.id) })}>
          Remove change
        </button>
      </details>,
    )}
    <button type="button" onClick={() => onChange({ ...history, changes: [...history.changes,
      { id: crypto.randomUUID(), chapter_id: chapterId, phase: 'opening', kind: 'outfit', label: '' }] })}>Add state change</button>
    {!!details.incoming.length && <details className="optional">
      <summary>Relationship history from other characters</summary>
      <ul>{details.incoming.map(item => <li key={item.path + item.id}>
        <strong>{item.character} · {item.label}</strong> · {title(item.chapter_id)} · {item.phase} · {stateValue(item)}
        {details.characters.filter(entry => entry.path === item.path).map(entry =>
          <button type="button" key={entry.path} onClick={() => onOpenEntry(entry)}>Open {entry.title}</button>,
        )}
      </li>)}</ul>
    </details>}
  </>;
}
