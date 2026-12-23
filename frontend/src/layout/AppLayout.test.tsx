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

  it('names the page Code at the top', () => {
    renderAt('/code');

    expect(document.querySelector('.breadcrumb')).toHaveTextContent('Code');
  });

  it('gives the whole window to a project: no menu and no bar across the top', () => {
    renderAt('/code/p-1');

    expect(screen.getByText('one project')).toBeInTheDocument();
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument();
    expect(document.querySelector('.breadcrumb')).toBeNull();
  });
});
