import { afterEach, describe, expect, it, vi } from 'vitest';
import { announce, askToNotify, titleWhile } from './notify';

function browser(permission: string, hidden: boolean) {
  const shown: { title: string; body?: string }[] = [];

  class Fake {
    static permission = permission;
    static requestPermission = vi.fn();
    onclick: (() => void) | null = null;
    constructor(title: string, options?: { body?: string }) { shown.push({ title, body: options?.body }); }
    close() {}
  }

  vi.stubGlobal('Notification', Fake);
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });

  return { shown, Fake };
}

afterEach(() => vi.unstubAllGlobals());

describe('telling the user a card is waiting', () => {
  it('notifies when the page is in the background and the browser allows it', () => {
    const { shown } = browser('granted', true);

    expect(announce('MacKenzie needs your approval', 'To run command.')).toBe(true);
    expect(shown).toEqual([{ title: 'MacKenzie needs your approval', body: 'To run command.' }]);
  });

  it('stays quiet when the user is looking at the page or has not allowed it', () => {
    expect(browser('granted', false).shown.length + Number(announce('x', 'y'))).toBe(0);
    expect(browser('denied', true).shown.length + Number(announce('x', 'y'))).toBe(0);
  });

  it('asks for permission only when the browser has not been asked', () => {
    const fresh = browser('default', false);
    askToNotify();
    expect(fresh.Fake.requestPermission).toHaveBeenCalledTimes(1);

    const settled = browser('denied', false);
    askToNotify();
    expect(settled.Fake.requestPermission).not.toHaveBeenCalled();
  });

  it('puts the message in the tab title and takes it away again', () => {
    document.title = 'AI Agent Service';
    const undo = titleWhile('(2) Approval needed');

    expect(document.title).toBe('(2) Approval needed · AI Agent Service');
    undo();
    expect(document.title).toBe('AI Agent Service');
    expect(titleWhile(null)()).toBeUndefined();
  });
});
