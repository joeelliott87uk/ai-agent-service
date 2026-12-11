import { afterEach, describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import EstimatePill, { estimateReason, estimateText } from './EstimatePill';
import { setCurrency } from '../api';
import type { Estimate } from '../api';

function estimate(changes: Partial<Estimate> = {}): Estimate {
  return { dollars: 0.14, high: 0.21, basis: 'a first guess for a medium job, with no runs to go on yet', runs: 0, cap: 20, price_is_a_guess: false, ...changes };
}

afterEach(() => {
  setCurrency({ code: 'USD', rate: 1 });
});

describe('EstimatePill', () => {
  it('shows a compact range and the cap, and nothing else on the page', () => {
    render(<EstimatePill estimate={estimate()} autonomous />);

    const pill = screen.getByTestId('estimate');

    expect(pill).toHaveTextContent('Est: ~$0.14 – $0.21 · Cap: $20');
    expect(pill.childNodes[0].textContent).toBe('Est: ~$0.14 – $0.21');
  });

  it('keeps the reasoning in a tooltip tied to the pill', () => {
    render(<EstimatePill estimate={estimate()} autonomous />);

    const tip = screen.getByRole('tooltip', { hidden: true });

    expect(tip).toHaveTextContent('Baseline estimate (medium task)Based on initial model defaults. Accuracy improves as you run jobs.');
    expect(screen.getByTestId('estimate')).toHaveAttribute('aria-describedby', tip.id);
    expect(screen.getByTestId('estimate')).toHaveAttribute('tabindex', '0');
  });

  it('leaves the cap out for an agent that has none', () => {
    render(<EstimatePill estimate={estimate({ cap: null })} autonomous={false} />);

    expect(screen.getByTestId('estimate')).not.toHaveTextContent('Cap');
    expect(screen.getByRole('tooltip', { hidden: true })).toHaveTextContent('Baseline estimate (small task)');
  });

  it('shows the user\'s currency, converted', () => {
    setCurrency({ code: 'GBP', rate: 0.75 });
    render(<EstimatePill estimate={estimate()} autonomous />);

    expect(screen.getByTestId('estimate')).toHaveTextContent('Est: ~£0.11 – £0.16 · Cap: £15');
  });
});

describe('estimateText and estimateReason', () => {
  it('shows one figure when the range has no width', () => {
    expect(estimateText(estimate({ dollars: 0.2, high: 0.2 }))).toBe('Est: ~$0.20');
  });

  it('says when the estimate comes from real work', () => {
    const reason = estimateReason(estimate({ runs: 3, basis: '3 earlier autonomous jobs by this agent on this model' }), true);

    expect(reason).toEqual({ title: 'Based on real work', body: 'From 3 earlier autonomous jobs by this agent on this model.' });
  });

  it('warns in the tooltip when the price is a guess', () => {
    expect(estimateReason(estimate({ price_is_a_guess: true }), true).body).toContain('No price is known for this model');
  });
});
