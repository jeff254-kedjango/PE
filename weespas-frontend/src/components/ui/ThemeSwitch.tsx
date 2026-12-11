/* ==========================================================================
   THEME SWITCH — Light / Sunset (Dark)
   One component, two shapes:
     variant="menu"    navbar: an icon button that opens a two-item menu
     variant="inline"  drawer / settings: both choices visible as a radio group
   Both expose the two choices by their full labels, carry radio semantics
   (aria-checked), are fully keyboard-operable and switch instantly — the
   theme is an attribute on <html>, so nothing reloads or remounts.
   ========================================================================== */

import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import { THEMES, THEME_LABELS, useTheme } from '../../theme/theme';
import type { ThemeName } from '../../theme/theme';
import Icon from './Icon';
import './ThemeSwitch.css';

const THEME_ICONS: Record<ThemeName, 'sun' | 'moon'> = { light: 'sun', sunset: 'moon' };

interface ThemeSwitchProps {
  variant?: 'menu' | 'inline';
  /** Extra class on the root (the navbar passes its icon-button class to the trigger instead). */
  className?: string;
  /** Class for the menu trigger, so it matches its neighbours (e.g. "navbar__icon-btn"). */
  triggerClassName?: string;
}

const ThemeSwitch: React.FC<ThemeSwitchProps> = ({ variant = 'inline', className = '', triggerClassName = '' }) => {
  const { theme, setTheme } = useTheme();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const menuId = useId();

  const close = useCallback((returnFocus: boolean) => {
    setOpen(false);
    if (returnFocus) triggerRef.current?.focus();
  }, []);

  // Close on outside press / Escape while the menu is open.
  useEffect(() => {
    if (!open) return undefined;
    const onPointer = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close(true);
    };
    document.addEventListener('mousedown', onPointer);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onPointer);
      document.removeEventListener('keydown', onKey);
    };
  }, [open, close]);

  // Opening moves focus to the current choice, so arrows / Enter work immediately.
  useEffect(() => {
    if (open) itemRefs.current[THEMES.indexOf(theme)]?.focus();
    // Only on open: re-focusing on every theme change would fight the user's own focus.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const onItemKeyDown = (event: React.KeyboardEvent, index: number) => {
    const last = THEMES.length - 1;
    let next: number | null = null;
    if (event.key === 'ArrowDown' || event.key === 'ArrowRight') next = index === last ? 0 : index + 1;
    else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') next = index === 0 ? last : index - 1;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = last;
    if (next === null) return;
    event.preventDefault();
    itemRefs.current[next]?.focus();
    // A radio group selects on arrow; a menu only moves focus.
    if (variant === 'inline') setTheme(THEMES[next]);
  };

  if (variant === 'inline') {
    return (
      <div className={`theme-switch theme-switch--inline ${className}`.trim()} role="radiogroup" aria-label="Theme">
        {THEMES.map((name, index) => (
          <button
            key={name}
            ref={(el) => { itemRefs.current[index] = el; }}
            type="button"
            role="radio"
            aria-checked={theme === name}
            tabIndex={theme === name ? 0 : -1}
            className={`theme-switch__option ui-press${theme === name ? ' theme-switch__option--on' : ''}`}
            onClick={() => setTheme(name)}
            onKeyDown={(event) => onItemKeyDown(event, index)}
          >
            <Icon name={THEME_ICONS[name]} size={16} />
            <span>{THEME_LABELS[name]}</span>
          </button>
        ))}
      </div>
    );
  }

  return (
    <div className={`theme-switch theme-switch--menu ${className}`.trim()} ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className={`theme-switch__trigger ui-press ${triggerClassName}`.trim()}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={`Theme: ${THEME_LABELS[theme]}`}
        title="Theme"
        onClick={() => setOpen((v) => !v)}
      >
        <Icon name={THEME_ICONS[theme]} size={20} className="theme-switch__glyph" />
      </button>
      {open && (
        <div className="theme-switch__menu" id={menuId} role="menu" aria-label="Theme">
          {THEMES.map((name, index) => (
            <button
              key={name}
              ref={(el) => { itemRefs.current[index] = el; }}
              type="button"
              role="menuitemradio"
              aria-checked={theme === name}
              className={`theme-switch__item${theme === name ? ' theme-switch__item--on' : ''}`}
              onClick={() => { setTheme(name); close(true); }}
              onKeyDown={(event) => onItemKeyDown(event, index)}
            >
              <Icon name={THEME_ICONS[name]} size={16} />
              <span>{THEME_LABELS[name]}</span>
              <Icon name="check" size={14} className="theme-switch__check" />
            </button>
          ))}
        </div>
      )}
    </div>
  );
};

export default ThemeSwitch;
