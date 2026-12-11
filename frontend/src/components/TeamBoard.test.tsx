import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import TeamBoard from './TeamBoard';
import type { TeamPart } from '../api';

const parts: TeamPart[] = [
  { name: 'cart-api', status: 'merged', files: ['app/cart/'], model: 'm', note: '3 files merged', dollars: 0.42 },
  { name: 'docs', status: 'building', files: ['README.md', 'docs/'], model: 'm', note: '', dollars: 0 },
  { name: 'checkout', status: 'conflict', files: ['app/checkout.py'], model: 'm', note: 'Passed but not merged', dollars: 0.1 },
];

describe('TeamBoard', () => {
  it('lists every part with how it stands, its files and its cost', () => {
    render(<TeamBoard parts={parts} />);

    expect(screen.getAllByRole('listitem').map(item => item.textContent)).toEqual([
      'Mergedcart-apiapp/cart/$0.42', 'Buildingdocs' + 'README.md, docs/', 'Not mergedcheckoutapp/checkout.py$0.10',
    ]);
    expect(screen.getByText('Not merged')).toHaveClass('conflict');
    expect(screen.getByText('checkout').closest('li')).toHaveAttribute('title', 'Passed but not merged');
  });

  it('shows a part that is waiting for a wider claim as blocked, with the reason', () => {
    render(<TeamBoard parts={[{ name: 'cart', status: 'blocked', files: ['app/cart.py'], model: 'm', note: 'Needs a wider claim: app/tax.py: wrong sign', dollars: 0.02 }]} />);

    expect(screen.getByText('Blocked')).toHaveClass('blocked');
    expect(screen.getByText('cart').closest('li')).toHaveAttribute('title', 'Needs a wider claim: app/tax.py: wrong sign');
  });

  it('is pinned while the team works, and shows nothing when there are no parts', () => {
    const { rerender, container } = render(<TeamBoard parts={parts} pinned />);

    expect(screen.getByRole('list', { name: 'Team task board' })).toHaveClass('pinned');

    rerender(<TeamBoard parts={[]} />);

    expect(container).toBeEmptyDOMElement();
  });
});
