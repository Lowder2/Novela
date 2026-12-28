import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { Attribute } from './CharacterProfile';

type AttributeInput = Pick<Attribute, 'group' | 'label' | 'value' | 'visibility' | 'available_after' | 'locked'>;
type Visibility = Attribute['visibility'];
type AvailabilityChapter = { id: string; title: string };

const attributeVisibility: Record<Visibility, string> = {
  eligible: 'Eligible for writing and review', selected: 'Only when selected', private: 'Private',
};

function key(value: string) {
  return value.normalize('NFKC').toLowerCase().trim().replace(/\s+/gu, ' ');
}

function matches(first: AttributeInput, second: AttributeInput) {
  return !!first.label.trim() && key(first.label) === key(second.label) && key(first.group) === key(second.group);
}

function AttributeSettings({ attribute, onChange, proposal, chapters, canLock }: {
  attribute: AttributeInput; onChange: (changes: Partial<AttributeInput>) => void; proposal?: boolean;
  chapters?: AvailabilityChapter[];
  canLock?: boolean;
}) {
  return <details className="optional attribute-settings">
    <summary>{proposal ? 'Group' : canLock ? 'Attribute settings' : 'Group and visibility'}</summary>
    <div className="attribute-settings-fields">
      <label>Group <input value={attribute.group} maxLength={120}
        onChange={event => onChange({ group: event.target.value })} /></label>
      {!proposal && <label>Visibility <select value={attribute.visibility}
        onChange={event => onChange({ visibility: event.target.value as Visibility })}>
        {Object.entries(attributeVisibility).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>}
      {canLock && <label className="context-choice">
        <input type="checkbox" checked={attribute.locked ?? false}
          onChange={event => onChange({ locked: event.target.checked })} />Lock for image analysis
      </label>}
      {chapters && <label>Available after <select value={attribute.available_after ?? ''} onChange={event =>
        onChange({ available_after: event.target.value || null })}>
        <option value="">From the beginning</option>
        {chapters.map(chapter => <option key={chapter.id} value={chapter.id}>{chapter.title}</option>)}
      </select></label>}
    </div>
  </details>;
}

export function ProfileAttributes({ title, attributes, allAttributes, suggestions, historicalFields,
  requestedField, renderMarkdown, onAdd, onUpdate, onRemove, onMove, renderProposal, availabilityChapters, headingAction }: {
  title: 'Appearance' | 'Personality';
  attributes: Attribute[];
  allAttributes: Attribute[];
  suggestions: Record<string, string[]>;
  historicalFields: ReadonlySet<string>;
  requestedField?: { id: string };
  renderMarkdown: (value: string) => ReactNode;
  onAdd?: (attribute: AttributeInput) => void;
  onUpdate: (attribute: Attribute) => void;
  onRemove?: (id: string) => void;
  onMove?: (id: string, neighborId: string) => void;
  renderProposal?: (attribute: Attribute) => ReactNode;
  availabilityChapters?: AvailabilityChapter[];
  headingAction?: ReactNode;
}) {
  const newAttribute: AttributeInput = { label: '', value: '', group: title, visibility: 'eligible' };
  const [editing, setEditing] = useState(false);
  const [openField, setOpenField] = useState<string>();
  const [draft, setDraft] = useState<AttributeInput>(newAttribute);
  const nameInput = useRef<HTMLInputElement>(null);
  const valueInput = useRef<HTMLTextAreaElement>(null);
  const requestedValue = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (!requestedField) return;
    setEditing(true);
    setOpenField(requestedField.id);
  }, [requestedField]);
  useEffect(() => {
    if (requestedField?.id === openField) requestedValue.current?.focus();
  }, [requestedField, openField]);
  const present = (item: Attribute) => !!item.label.trim() && !!item.value.trim();
  const displayed = editing ? attributes : attributes.filter(present);
  const suggested = Object.entries(suggestions).map(([group, labels]) => [
    group, labels.filter(label => !allAttributes.some(field => matches({ ...newAttribute, group, label }, field))),
  ] as const).filter(([, labels]) => labels.length);

  return <section className="profile-attributes" aria-label={title + ' attributes'}>
    <div className="profile-attributes-heading">
      <h3>{title}</h3>
      <div className="actions">
        {headingAction}
        <button type="button" onClick={() => {
          setEditing(!editing);
          setOpenField(undefined);
        }}>{editing ? 'Done' : 'Edit ' + title.toLowerCase()}</button>
      </div>
    </div>
    {displayed.length > 0 && <dl className="profile-attribute-list">
      {displayed.map((field, index) => {
        const duplicate = allAttributes.some(other => other.id !== field.id && matches(field, other));
        const label = field.label.trim() || 'Untitled attribute';
        return <div className="profile-attribute-row" key={field.id}>
          <dt>
            <span>{label}</span>
            {field.group && field.group !== title && <small className="hint">{field.group}</small>}
          </dt>
          <dd>
            {field.value.trim() ? renderMarkdown(field.value) : <span className="hint">No value</span>}
            {!renderProposal && field.visibility !== 'eligible' && <small className="hint">{attributeVisibility[field.visibility]}</small>}
            {field.locked && <small className="hint">Locked for image analysis</small>}
            {field.available_after && <small className="hint">Available after {
              availabilityChapters?.find(chapter => chapter.id === field.available_after)?.title ?? field.available_after
            }</small>}
            {duplicate && <p className="notice attribute-warning">Duplicate attribute name in this group.</p>}
            {renderProposal?.(field)}
          </dd>
          {editing && <dd className="profile-attribute-actions">
            <button type="button" aria-label={'Edit ' + label} aria-expanded={openField === field.id}
              onClick={() => setOpenField(openField === field.id ? undefined : field.id)}>Edit</button>
            {onMove && <><button type="button" title="Move up" aria-label={'Move ' + label + ' up'} disabled={index === 0}
              onClick={() => onMove(field.id, attributes[index - 1].id)}>↑</button>
            <button type="button" title="Move down" aria-label={'Move ' + label + ' down'} disabled={index === attributes.length - 1}
              onClick={() => onMove(field.id, attributes[index + 1].id)}>↓</button></>}
            {onRemove && <button type="button" aria-label={'Remove ' + label + (historicalFields.has(field.id) ? ' and its timeline changes' : '')}
              onClick={() => onRemove(field.id)}>{historicalFields.has(field.id) ? 'Remove with history' : 'Remove'}</button>}
          </dd>}
          {editing && openField === field.id && <dd className="profile-attribute-editor">
            <label>Attribute name <input value={field.label} maxLength={120}
              onChange={event => onUpdate({ ...field, label: event.target.value })} /></label>
            <label>Value <textarea ref={requestedField?.id === field.id ? requestedValue : undefined}
              rows={3} value={field.value} maxLength={12000}
              onChange={event => onUpdate({ ...field, value: event.target.value })} /></label>
            <AttributeSettings canLock={title === "Appearance" && !renderProposal} attribute={field} proposal={!!renderProposal} chapters={availabilityChapters}
              onChange={changes => onUpdate({ ...field, ...changes })} />
          </dd>}
        </div>;
      })}
    </dl>}
    {editing && onAdd && <div className="profile-attribute-editor profile-attribute-add">
      <h4>Add attribute</h4>
      {suggested.length > 0 && <label>Suggested attributes
        <select value="" onChange={event => {
          if (!event.target.value) return;
          const [group, label] = JSON.parse(event.target.value) as [string, string];
          setDraft({ ...draft, group, label, visibility: group === 'Adult anatomy' || label === 'Measurements'
            ? 'selected' : draft.visibility });
          valueInput.current?.focus();
        }}>
          <option value="">Choose a suggestion</option>
          {suggested.map(([group, labels]) => <optgroup key={group} label={group}>
            {labels.map(label => <option key={label} value={JSON.stringify([group, label])}>{label}</option>)}
          </optgroup>)}
        </select>
      </label>}
      <label>Attribute name <input ref={nameInput} value={draft.label} maxLength={120}
        placeholder={title === 'Appearance' ? 'e.g. Tail markings' : 'e.g. Personal boundaries'}
        onChange={event => setDraft({ ...draft, label: event.target.value })} /></label>
      <label>Value <textarea ref={valueInput} rows={3} value={draft.value} maxLength={12000}
        onChange={event => setDraft({ ...draft, value: event.target.value })} /></label>
      <AttributeSettings attribute={draft} onChange={changes => setDraft({ ...draft, ...changes })} />
      {allAttributes.some(field => matches(draft, field)) &&
        <p className="notice attribute-warning" role="status">Duplicate attribute name in this group.</p>}
      <button type="button" disabled={!draft.label.trim() || !draft.value.trim() || !draft.group.trim()} onClick={() => {
        onAdd({ ...draft, label: draft.label.trim(), group: draft.group.trim() });
        setDraft(newAttribute);
        nameInput.current?.focus();
      }}>Add attribute</button>
    </div>}
  </section>;
}
