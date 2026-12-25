import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';
import FeedbackForm from './FeedbackForm';
import { getRelevanceFeedback, putRelevanceFeedback } from '../../api';
vi.mock('../../api', () => ({ getRelevanceFeedback: vi.fn(), putRelevanceFeedback: vi.fn() }));
beforeEach(() => { vi.mocked(getRelevanceFeedback).mockResolvedValue({ feedback: null }); });

test('persists a reason and reports acknowledgement', async () => {
  vi.mocked(putRelevanceFeedback).mockResolvedValue({ status: 'saved' });
  render(<FeedbackForm paperId="p" />);
  await waitFor(() => expect(screen.getByLabelText('Relevance')).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText('Relevance'), { target: { value: 'irrelevant' } });
  fireEvent.change(screen.getByLabelText('Feedback reason'), { target: { value: 'Wrong population' } });
  fireEvent.click(screen.getByText('Save feedback'));
  await screen.findByText('Feedback saved.');
  expect(putRelevanceFeedback).toHaveBeenCalledWith('p', 'irrelevant', 'Wrong population');
});

test('shows a failure instead of claiming success', async () => {
  vi.mocked(getRelevanceFeedback).mockResolvedValue({ feedback: { relevance: 'relevant', reason: 'Earlier note' } });
  vi.mocked(putRelevanceFeedback).mockRejectedValue(new Error('offline'));
  render(<FeedbackForm paperId="p" />);
  await screen.findByDisplayValue('Earlier note');
  fireEvent.click(screen.getByText('Save feedback'));
  await screen.findByText('Feedback could not be loaded or saved. Please retry.');
  expect(screen.queryByText('Feedback saved.')).toBeNull();
});
