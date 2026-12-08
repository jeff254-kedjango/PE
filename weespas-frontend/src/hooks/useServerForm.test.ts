// useServerForm: a form follows the server while untouched, is never wiped while a person is editing it, and
// becomes the server's answer after a save.
import { describe, it, expect } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { useServerForm } from './useServerForm';

type Settings = { delivery: boolean; minutes: string };
const hook = (initial: Settings | undefined) =>
  renderHook(({ server }: { server: Settings | undefined }) => useServerForm(server), { initialProps: { server: initial } });

describe('useServerForm', () => {
  it('is empty until the server answers, then holds the answer', () => {
    const { result, rerender } = hook(undefined);
    expect(result.current[0]).toBeUndefined();
    rerender({ server: { delivery: false, minutes: '20' } });
    expect(result.current[0]).toEqual({ delivery: false, minutes: '20' });
  });

  it('while untouched it follows a re-read that carries different values', () => {
    const { result, rerender } = hook({ delivery: false, minutes: '20' });
    rerender({ server: { delivery: true, minutes: '25' } });
    expect(result.current[0]).toEqual({ delivery: true, minutes: '25' });
  });

  it('a re-read that lands while the person is editing does NOT wipe what they entered', () => {
    const { result, rerender } = hook({ delivery: true, minutes: '25' });
    act(() => result.current[1]({ delivery: false, minutes: '25' }));          // the person unticks a box …
    rerender({ server: { delivery: true, minutes: '25' } });                   // … an equal re-read lands …
    rerender({ server: { delivery: true, minutes: '30' } });                   // … and one with other values
    expect(result.current[0]).toEqual({ delivery: false, minutes: '25' });     // their input is still there
  });

  it('after a save the form is the server’s answer and follows the server again', () => {
    const { result, rerender } = hook({ delivery: true, minutes: '25' });
    act(() => result.current[1]({ delivery: false, minutes: '5' }));
    act(() => result.current[2]({ delivery: false, minutes: '5' }));            // the save's answer
    expect(result.current[0]).toEqual({ delivery: false, minutes: '5' });
    rerender({ server: { delivery: false, minutes: '7' } });                   // changed elsewhere, form untouched
    expect(result.current[0]).toEqual({ delivery: false, minutes: '7' });
  });

  it('a refused save leaves the person’s input in place (nothing is accepted)', () => {
    const { result, rerender } = hook({ delivery: true, minutes: '25' });
    act(() => result.current[1]({ delivery: false, minutes: '25' }));
    rerender({ server: { delivery: true, minutes: '25' } });                   // the re-read after the refusal
    expect(result.current[0]).toEqual({ delivery: false, minutes: '25' });
  });
});
