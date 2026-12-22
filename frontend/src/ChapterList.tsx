import { useEffect, useRef, useState, type DragEvent } from 'react';
import type { ChapterSummary, Project } from './api';
import { TrashIcon } from './TrashIcon';
import { AddIcon } from './SidebarActionIcons';

export function chapterRemovalIssue(chapter: ChapterSummary, count: number) {
  if (chapter.status.trim().toLowerCase() === 'locked') return 'Unlock this chapter first';
  if (count === 1) return 'Add another chapter first';
}

export function ChapterList({ project, selected, disabled, removalDisabled, onSelect, onAdd, onMove, onRemove }: {
  project: Project;
  selected: string;
  disabled: boolean;
  removalDisabled: boolean;
  onSelect: (id: string) => void;
  onAdd: (position: number) => void;
  onMove: (id: string, destination: number) => void;
  onRemove: (chapter: ChapterSummary) => void;
}) {
  const { chapters } = project;
  const [dragged, setDragged] = useState<string | null>(null);
  const [dropSlot, setDropSlot] = useState<number | null>(null);
  const list = useRef<HTMLElement>(null);

  useEffect(() => {
    const nav = list.current;
    const row = nav?.querySelector('[aria-current="true"]');
    if (!nav || !row) return;
    const bounds = nav.getBoundingClientRect();
    const item = row.getBoundingClientRect();
    if (item.bottom > bounds.bottom) nav.scrollTop += item.bottom - bounds.bottom;
    else if (item.top < bounds.top) nav.scrollTop -= bounds.top - item.top;
  }, [selected]);

  function endDrag() {
    setDragged(null);
    setDropSlot(null);
  }

  function insertionSlot(event: DragEvent, index: number) {
    const bounds = event.currentTarget.getBoundingClientRect();
    return event.clientY < bounds.top + bounds.height / 2 ? index : index + 1;
  }

  return <section className="chapter-list">
    <div className="sidebar-section-heading">
      <h3>Chapters</h3>
      <button type="button" className="sidebar-action" aria-label="Add chapter" disabled={disabled}
        onClick={() => onAdd(chapters.findIndex(item => item.id === selected) + 1)}>
        <AddIcon /> Add
      </button>
    </div>
    <nav ref={list} aria-label="Chapters" className="chapter-scroll" onDragEnd={endDrag}
      onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropSlot(null); }}>
      {chapters.map((chapter, index) => {
        const removalIssue = chapterRemovalIssue(chapter, chapters.length);
        return <div key={chapter.id} className="chapter-row" data-drop-before={dropSlot === index || undefined}
          data-drop-after={index === chapters.length - 1 && dropSlot === chapters.length || undefined}
          onDragOver={event => {
            if (disabled || !dragged) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = 'move';
            setDropSlot(insertionSlot(event, index));
          }}
          onDrop={event => {
            if (disabled || !dragged) return;
            event.preventDefault();
            const from = chapters.findIndex(item => item.id === dragged);
            const slot = insertionSlot(event, index);
            if (from >= 0) onMove(dragged, slot > from ? slot - 1 : slot);
            endDrag();
          }}>
          <button type="button" className="chapter-link" aria-current={chapter.id === selected ? 'true' : undefined}
            disabled={disabled} onClick={() => onSelect(chapter.id)} draggable={!disabled && chapters.length > 1}
            onDragStart={event => {
              event.dataTransfer.effectAllowed = 'move';
              event.dataTransfer.setData('text/plain', chapter.id);
              setDragged(chapter.id);
            }}>
            <span>{chapter.title}</span>
            <small>{chapter.status}{chapter.canon_status === 'noncanonical' ? ' · noncanonical' : ''}
              {project.context_review_chapters.includes(chapter.id) ? ' · Review context' : ''}</small>
          </button>
          {chapters.length > 1 && <div className="chapter-arrows">
            <button type="button" disabled={disabled || index === 0} title="Move up" aria-label={'Move ' + chapter.title + ' up'}
              onClick={() => onMove(chapter.id, index - 1)}>↑</button>
            <button type="button" disabled={disabled || index === chapters.length - 1} title="Move down" aria-label={'Move ' + chapter.title + ' down'}
              onClick={() => onMove(chapter.id, index + 1)}>↓</button>
          </div>}
          <button type="button" className="remove-row" disabled={removalDisabled || !!removalIssue}
            aria-label={'Remove chapter: ' + chapter.title} title={removalIssue ?? 'Remove chapter'} onClick={() => onRemove(chapter)}>
            <TrashIcon />
          </button>
        </div>;
      })}
      <button type="button" className="chapter-add-last sidebar-action" disabled={disabled} onClick={() => onAdd(chapters.length)}>
        <AddIcon /> Add at end
      </button>
    </nav>
  </section>;
}

export function AddChapterDialog({ after, disabled, error, onClose, onAdd }: {
  after?: string;
  disabled: boolean;
  error: string;
  onClose: () => void;
  onAdd: (title: string, notes: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [title, setTitle] = useState('');
  const [notes, setNotes] = useState('');
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="workspace-dialog add-chapter-dialog" aria-labelledby="add-chapter-heading"
    onCancel={event => { event.preventDefault(); if (!disabled) onClose(); }}>
    <form onSubmit={event => { event.preventDefault(); if (title.trim()) onAdd(title.trim(), notes); }}>
      <h2 id="add-chapter-heading">Add chapter</h2>
      {after && <p className="hint">After {after}</p>}
      <fieldset disabled={disabled}>
        <label htmlFor="new-chapter-title">Chapter title</label>
        <input id="new-chapter-title" required autoFocus maxLength={240} value={title} onChange={event => setTitle(event.target.value)} />
        <label htmlFor="opening-notes">Opening notes (optional)</label>
        <textarea id="opening-notes" rows={3} value={notes} onChange={event => setNotes(event.target.value)} />
        {error && <p role="alert">{error}</p>}
        <div className="actions">
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="primary" disabled={!title.trim()}>Add chapter</button>
        </div>
      </fieldset>
    </form>
  </dialog>;
}
