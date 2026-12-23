import { describe, expect, it } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import AppLayout from './AppLayout';

function renderAt(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/" element={<AppLayout />}>
          <Route path="code" element={<div>projects</div>} />
          <Route path="code/:projectId" element={<div>one project</div>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

describe('AppLayout', () => {
  it('has Code in the menu, straight under Agents', () => {
    renderAt('/code');

    const links = within(screen.getByRole('navigation')).getAllByRole('link');

    expect(links.map(link => link.textContent)).toEqual(['Home', 'Agents', 'Code']);
    expect(links[2]).toHaveAttribute('href', '/code');
    expect(links[2]).toHaveClass('active');
  });

  it('names the page Code at the top, inside a project too', () => {
    renderAt('/code/p-1');

    expect(screen.getByText('one project')).toBeInTheDocument();
    expect(document.querySelector('.breadcrumb')).toHaveTextContent('Code');
    expect(within(screen.getByRole('navigation')).getByRole('link', { name: 'Code' })).toHaveClass('active');
  });
});
