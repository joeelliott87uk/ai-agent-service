import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import LiveView from './LiveView';

// The panel the page is shown in is 1000 by 600 here
let measured: (entries: { contentRect: { width: number; height: number } }[]) => void = () => {};

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class {
    constructor(told: typeof measured) { measured = told; }
    observe() { act(() => measured([{ contentRect: { width: 1000, height: 600 } }])); }
    disconnect() {}
  });
});

const frame = () => screen.getByTitle('Live view') as HTMLIFrameElement;

describe('LiveView', () => {
  it('shows the server that is running, filling the panel', () => {
    render(<LiveView addresses={[{ name: 'React (frontend)', address: 'http://localhost:5174/' }]} />);

    expect(frame()).toHaveAttribute('src', 'http://localhost:5174/');
    expect(screen.getByRole('combobox', { name: 'Screen' })).toHaveValue('fit');
    expect(screen.getByText('100%')).toBeInTheDocument();
  });

  it('waits for a server when none is running, and shows the first one to come up', () => {
    const shown = render(<LiveView addresses={[]} />);

    expect(screen.getByText('Start a server and its page shows here, or type an address above.')).toBeInTheDocument();

    shown.rerender(<LiveView addresses={[{ name: 'Site', address: 'http://localhost:4173/' }]} />);

    expect(frame()).toHaveAttribute('src', 'http://localhost:4173/');
  });

  it('draws a phone at its real size, and a screen bigger than the panel smaller so all of it fits', async () => {
    const user = userEvent.setup();
    render(<LiveView addresses={[{ name: 'Site', address: 'http://localhost:4173/' }]} />);

    await user.selectOptions(screen.getByRole('combobox', { name: 'Screen' }), 'Small phone · 320 × 568');

    expect(frame()).toHaveStyle({ width: '320px', height: '568px', transform: 'scale(1)' });

    await user.selectOptions(screen.getByRole('combobox', { name: 'Screen' }), 'Ultra-wide · 3440 × 1440');

    expect(frame()).toHaveStyle({ width: '3440px', height: '1440px' });  // every pixel of it is there
    expect(screen.getByText('29%')).toBeInTheDocument();  // 1000 across out of 3440
    expect(frame().parentElement).toHaveStyle({ width: '1000px' });
  });

  it('takes any size that is typed, and turns the screen on its side', async () => {
    const user = userEvent.setup();
    render(<LiveView addresses={[{ name: 'Site', address: 'http://localhost:4173/' }]} />);

    await user.selectOptions(screen.getByRole('combobox', { name: 'Screen' }), 'Phone · 390 × 844');
    await user.click(screen.getByRole('button', { name: 'Turn the screen on its side' }));

    expect(frame()).toHaveStyle({ width: '844px', height: '390px' });
    expect(screen.getByRole('combobox', { name: 'Screen' })).toHaveDisplayValue('Phone · 390 × 844');  // still that phone

    await user.clear(screen.getByLabelText('Width in pixels'));
    await user.type(screen.getByLabelText('Width in pixels'), '700');

    expect(frame()).toHaveStyle({ width: '700px', height: '390px' });
    expect(screen.getByRole('combobox', { name: 'Screen' })).toHaveDisplayValue('Your own size');
  });

  it('goes to an address that is typed, adding what it starts with when that is left off', async () => {
    const user = userEvent.setup();
    render(<LiveView addresses={[]} />);

    await user.type(screen.getByLabelText('Address'), 'localhost:8080/docs{Enter}');

    expect(frame()).toHaveAttribute('src', 'http://localhost:8080/docs');
  });
});

describe('why the live view has no page to show', () => {
  const site = [{ name: 'Site', address: 'http://127.0.0.1:8000' }];

  it('shows the page once its address answers', async () => {
    const ask = vi.fn().mockResolvedValue({ answers: true, status: 200, shows_inside: true });
    render(<LiveView addresses={site} ask={ask} />);

    expect(await screen.findByTitle('Live view')).toHaveAttribute('src', 'http://127.0.0.1:8000');
    expect(ask).toHaveBeenCalledWith('http://127.0.0.1:8000');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('says nothing is answering, keeps asking, and shows the page by itself when the server is up', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const ask = vi.fn().mockResolvedValueOnce({ answers: false, status: null, shows_inside: false }).mockResolvedValue({ answers: true, status: 200, shows_inside: true });
    render(<LiveView addresses={site} ask={ask} />);

    expect(await screen.findByText('Nothing is answering at http://127.0.0.1:8000 yet.')).toBeInTheDocument();
    expect(screen.queryByTitle('Live view')).not.toBeInTheDocument();

    await act(() => vi.advanceTimersByTimeAsync(2000));

    expect(await screen.findByTitle('Live view')).toBeInTheDocument();
    expect(ask).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });

  it('says so when the page will not be shown inside another page, and offers the browser', async () => {
    const user = userEvent.setup();
    const opened = vi.spyOn(window, 'open').mockReturnValue(null);
    render(<LiveView addresses={site} ask={vi.fn().mockResolvedValue({ answers: true, status: 200, shows_inside: false })} />);

    expect(await screen.findByText('This page does not let itself be shown inside another page.')).toBeInTheDocument();
    expect(screen.queryByTitle('Live view')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Open it in the browser' }));

    expect(opened).toHaveBeenCalledWith('http://127.0.0.1:8000', '_blank', 'noopener');
  });

  it('shows what the server sent and says so when it answered with an error, as an API does at its top', async () => {
    render(<LiveView addresses={site} ask={vi.fn().mockResolvedValue({ answers: true, status: 404, shows_inside: true })} />);

    expect(await screen.findByRole('status')).toHaveTextContent('The server answered 404 here, so there may be no page at this address.');
    expect(screen.getByTitle('Live view')).toBeInTheDocument();
  });

  it('simply shows an address it can know nothing about', async () => {
    render(<LiveView addresses={[{ name: 'Elsewhere', address: 'https://example.com/' }]} ask={vi.fn().mockRejectedValue(new Error('Only an address on this computer can be looked at.'))} />);

    expect(await screen.findByTitle('Live view')).toHaveAttribute('src', 'https://example.com/');
  });
});
