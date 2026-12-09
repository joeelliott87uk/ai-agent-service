import { describe, expect, it } from 'vitest';
import { MAX_HISTORY_MESSAGES, trimHistory } from './history';

function conversation(exchanges: number) {
  return Array.from({ length: exchanges }, (_, i) => [
    { role: 'user', content: `question ${i}` },
    { role: 'assistant', content: `answer ${i}` },
  ]).flat();
}

describe('trimHistory', () => {
  it('leaves a short conversation alone', () => {
    const history = conversation(3);

    expect(trimHistory(history)).toEqual(history);
  });

  it('keeps only the most recent messages once the limit is passed', () => {
    const history = conversation(80);

    const trimmed = trimHistory(history);

    expect(trimmed).toHaveLength(MAX_HISTORY_MESSAGES);
    expect(trimmed[trimmed.length - 1]).toEqual({ role: 'assistant', content: 'answer 79' });
  });

  it('never starts with an assistant message', () => {
    const history = [...conversation(50), { role: 'user', content: 'one more' }];

    const trimmed = trimHistory(history);

    expect(trimmed[0].role).toBe('user');
    expect(trimmed.length).toBeLessThanOrEqual(MAX_HISTORY_MESSAGES);
  });

  it('returns nothing when there is no user message to start from', () => {
    expect(trimHistory([{ role: 'assistant', content: 'hello' }])).toEqual([]);
  });
});
