import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';
import { usePaperActions } from './usePaperActions';
import { getArchive, dismissPaper, restorePaper, savePaper } from '../../api';
import type { DigestEntry } from '../../types';
vi.mock('../../api', () => ({ getArchive: vi.fn(), dismissPaper: vi.fn(), restorePaper: vi.fn(), savePaper: vi.fn() }));
const entry = { paper: { uid: 'p', source_id: 'p' } } as DigestEntry;
beforeEach(() => { vi.mocked(getArchive).mockResolvedValue({ items: [] }); });

test('failed dismissal stays visible, successful dismissal can be restored', async () => {
  vi.mocked(dismissPaper).mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ status: 'dismissed' });
  vi.mocked(restorePaper).mockResolvedValue({ status: 'restored' });
  const { result } = renderHook(usePaperActions);
  await act(async () => { await result.current.dismiss(entry); });
  expect(result.current.dismissed.has('p')).toBe(false);
  expect(result.current.error).toContain('Could not dismiss');
  await act(async () => { await result.current.dismiss(entry); });
  expect(result.current.dismissed.has('p')).toBe(true);
  await act(async () => { await result.current.restore(entry); });
  expect(result.current.dismissed.has('p')).toBe(false);
});

test('save is acknowledged once and does not offer a fake unsave', async () => {
  vi.mocked(savePaper).mockResolvedValue({ status: 'saved', id: 'p' });
  const { result } = renderHook(usePaperActions);
  await waitFor(() => expect(getArchive).toHaveBeenCalled());
  await act(async () => { await result.current.toggleSave(entry); });
  await act(async () => { await result.current.toggleSave(entry); });
  expect(result.current.saved.has('p')).toBe(true);
  expect(savePaper).toHaveBeenCalledTimes(1);
});
