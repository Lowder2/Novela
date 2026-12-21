import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';

export function ActionPopover({ children, triggerContent, label, triggerClass, className, panelClass,
  align = 'end', disabled = false }: {
  children: ReactNode;
  triggerContent: ReactNode;
  label?: string;
  triggerClass?: string;
  className?: string;
  panelClass?: string;
  align?: 'start' | 'end';
  disabled?: boolean;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const disclosure = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const focusOnOpen = useRef<'first' | 'last' | null>(null);

  function closeAndFocus() {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  }

  useLayoutEffect(() => {
    if (disabled) setOpen(false);
    const button = trigger.current;
    const panel = popover.current;
    if (!open || disabled || !button || !panel) return;

    const position = () => {
      const { top, left, right, bottom } = button.getBoundingClientRect();
      const { clientWidth, clientHeight } = document.documentElement;
      if (bottom <= 0 || top >= clientHeight) {
        setOpen(false);
        return;
      }
      const gap = 8;
      const above = top - 2 * gap;
      const below = clientHeight - bottom - 2 * gap;
      const placeAbove = below < panel.scrollHeight && above > below;
      const anchor = align === 'start' ? left : right - panel.offsetWidth;
      panel.style.maxHeight = Math.max(0, placeAbove ? above : below) + 'px';
      panel.style.left = Math.max(gap, Math.min(anchor, clientWidth - gap - panel.offsetWidth)) + 'px';
      panel.style.top = placeAbove ? '' : Math.max(gap, bottom + gap) + 'px';
      panel.style.bottom = placeAbove ? Math.max(gap, clientHeight - top + gap) + 'px' : '';
    };

    position();
    if (focusOnOpen.current) {
      const buttons = panel.querySelectorAll<HTMLButtonElement>('button:enabled');
      const next = focusOnOpen.current === 'first' ? buttons[0] : buttons[buttons.length - 1];
      next?.focus();
      focusOnOpen.current = null;
    }
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
    return () => {
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
    };
  }, [open, disabled, align]);

  useEffect(() => {
    if (!open) return;
    function dismiss(event: PointerEvent) {
      if (event.target instanceof Node && !disclosure.current?.contains(event.target)) {
        if (popover.current?.contains(document.activeElement)) {
          trigger.current?.focus({ preventScroll: true });
        }
        setOpen(false);
      }
    }
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [open]);

  return (
    <div ref={disclosure} className={className}
      onBlur={event => {
        if (event.relatedTarget instanceof Node && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}
      onKeyDown={event => {
        if (open && event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          closeAndFocus();
        }
        if (disabled || !['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
        const atTrigger = event.target === trigger.current;
        if (!open && (!atTrigger || !event.key.startsWith('Arrow'))) return;
        event.preventDefault();
        if (!open) {
          focusOnOpen.current = event.key === 'ArrowDown' ? 'first' : 'last';
          setOpen(true);
          return;
        }
        const items = Array.from(popover.current?.querySelectorAll<HTMLButtonElement>('button:enabled') ?? []);
        const current = items.findIndex(item => item === event.target);
        if (event.key === 'Home' || (current < 0 && event.key === 'ArrowDown')) items[0]?.focus();
        else if (event.key === 'End' || current < 0) items.at(-1)?.focus();
        else items[(current + (event.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length]?.focus();
      }}>
      <button type="button" ref={trigger} className={triggerClass} aria-label={label} aria-expanded={open}
        aria-controls={open ? id : undefined} aria-disabled={disabled || undefined} onClick={() => {
          if (!disabled) {
            trigger.current?.focus({ preventScroll: true });
            setOpen(!open);
          }
        }}>
        {triggerContent}
      </button>
      {open && <div id={id} className={panelClass} ref={popover}
        onClick={event => {
          if (event.target instanceof Element && event.target.closest('button:enabled')) closeAndFocus();
        }}>
        {children}
      </div>}
    </div>
  );
}
