import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import FolderModal from './FolderModal';
import * as api from '../api';
import type { FolderBrowse, FolderList } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  browseFolders: vi.fn(),
  trustFolder: vi.fn(),
  putFolderInUse: vi.fn(),
  forgetFolder: vi.fn(),
}));

const none: FolderList = { folders: [], max_folders: 1 };
const shop = { id: 'f-1', path: 'C:\\Projects\\shop', name: 'shop', in_use: true, missing: false };
const home: FolderBrowse = {
  path: 'C:\\Users\\joe', name: 'joe', parent: 'C:\\Users',
  folders: [{ name: 'Projects', path: 'C:\\Users\\joe\\Projects' }],
  roots: [{ name: 'C:\\Users\\joe', path: 'C:\\Users\\joe' }, { name: 'C:\\', path: 'C:\\' }],
};
const projects: FolderBrowse = { path: 'C:\\Users\\joe\\Projects', name: 'Projects', parent: 'C:\\Users\\joe', folders: [{ name: 'shop', path: 'C:\\Users\\joe\\Projects\\shop' }], roots: home.roots };
const shopFolder: FolderBrowse = { path: 'C:\\Users\\joe\\Projects\\shop', name: 'shop', parent: projects.path, folders: [], roots: home.roots };

function open(folders: FolderList = none) {
  const onChange = vi.fn();
  const onClose = vi.fn();
  render(<FolderModal agentId="1" agentName="Luna" folders={folders} onChange={onChange} onClose={onClose} />);
  return { onChange, onClose };
}

beforeEach(() => {
  vi.mocked(api.browseFolders).mockReset().mockImplementation(async path => (path === projects.path ? projects : path === shopFolder.path ? shopFolder : home));
  vi.mocked(api.trustFolder).mockReset();
  vi.mocked(api.putFolderInUse).mockReset();
  vi.mocked(api.forgetFolder).mockReset();
});

describe('FolderModal', () => {
  it('comes back to the same folder after a no to trusting it', async () => {
    const user = userEvent.setup();
    open();

    await user.click(await screen.findByRole('button', { name: 'Projects' }));
    await user.click(await screen.findByRole('button', { name: 'Choose Projects' }));
    await user.click(screen.getByRole('button', { name: 'No, go back' }));

    expect(await screen.findByRole('button', { name: 'shop' })).toBeInTheDocument();
    expect(screen.getByLabelText('Folder path')).toHaveValue(projects.path);
    expect(api.trustFolder).not.toHaveBeenCalled();
  });

  it('browses to a folder and adds it only after a yes to trusting it', async () => {
    vi.mocked(api.trustFolder).mockResolvedValue({ folders: [shop], max_folders: 1 });
    const user = userEvent.setup();
    const { onChange, onClose } = open();

    await user.click(await screen.findByRole('button', { name: 'Projects' }));
    await user.click(await screen.findByRole('button', { name: 'shop' }));
    expect(await screen.findByText('No folders in here.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Choose shop' }));

    expect(screen.getByRole('heading', { name: 'Do you trust this folder?' })).toBeInTheDocument();
    expect(screen.getByText(shopFolder.path)).toBeInTheDocument();
    expect(screen.getByText('The folder itself can never be deleted, and you can stop trusting it at any time.')).toBeInTheDocument();
    expect(api.trustFolder).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Yes, trust this folder' }));

    expect(api.trustFolder).toHaveBeenCalledWith('1', shopFolder.path);
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(onChange).toHaveBeenCalledWith({ folders: [shop], max_folders: 1 });
  });

  it('adds nothing when the answer is no', async () => {
    const user = userEvent.setup();
    const { onChange } = open();

    await user.click(await screen.findByRole('button', { name: 'Choose joe' }));
    await user.click(screen.getByRole('button', { name: 'No, go back' }));

    expect(screen.getByRole('heading', { name: 'Add a folder' })).toBeInTheDocument();
    expect(api.trustFolder).not.toHaveBeenCalled();
    expect(onChange).not.toHaveBeenCalled();
  });

  it('says why a folder was refused and stays on the question', async () => {
    vi.mocked(api.trustFolder).mockRejectedValue(new Error('Your home folder is too much to trust. Choose the folder of one project inside it.'));
    const user = userEvent.setup();
    const { onClose } = open();

    await user.click(await screen.findByRole('button', { name: 'Choose joe' }));
    await user.click(screen.getByRole('button', { name: 'Yes, trust this folder' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Your home folder is too much to trust.');
    expect(onClose).not.toHaveBeenCalled();
  });

  it('goes to a pasted path and up a folder', async () => {
    const user = userEvent.setup();
    open();

    const path = await screen.findByLabelText('Folder path');
    await vi.waitFor(() => expect(path).toHaveValue(home.path));
    await user.clear(path);
    await user.type(path, shopFolder.path);
    await user.click(screen.getByRole('button', { name: 'Go' }));
    expect(await screen.findByRole('button', { name: 'Choose shop' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Up one folder' }));
    expect(await screen.findByRole('button', { name: 'Choose Projects' })).toBeInTheDocument();
  });

  it('shows the trusted folder, and removing it only ends the trust', async () => {
    vi.mocked(api.forgetFolder).mockResolvedValue(none);
    vi.mocked(api.putFolderInUse).mockResolvedValue({ folders: [{ ...shop, in_use: false }], max_folders: 1 });
    const user = userEvent.setup();
    const { onChange } = open({ folders: [shop], max_folders: 1 });

    expect(screen.getByText('shop')).toBeInTheDocument();
    expect(screen.getByText('In use')).toBeInTheDocument();
    expect(screen.getByText('Luna has its one trusted folder. Remove one to add another.')).toBeInTheDocument();
    expect(screen.queryByLabelText('Folder path')).not.toBeInTheDocument();  // at the limit there is nothing to pick

    await user.click(screen.getByRole('button', { name: 'Stop using' }));
    expect(api.putFolderInUse).toHaveBeenCalledWith('1', null);

    expect(screen.getByRole('button', { name: 'Remove' })).toHaveAttribute('title', 'Ends the trust. The folder and its files are not touched');
    await user.click(screen.getByRole('button', { name: 'Remove' }));
    expect(api.forgetFolder).toHaveBeenCalledWith('1', 'f-1');
    await vi.waitFor(() => expect(onChange).toHaveBeenCalledWith(none));
  });

  it('lets another folder be picked when the owner allows more than one', async () => {
    open({ folders: [shop], max_folders: 2 });

    expect(await screen.findByLabelText('Folder path')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Choose joe' })).toBeInTheDocument();
  });
});
