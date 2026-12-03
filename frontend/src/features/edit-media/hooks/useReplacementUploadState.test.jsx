import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook } from '@testing-library/react';
import { REPLACEMENT_UPLOAD_QUERY_KEY, useReplacementUploadState } from './useReplacementUploadState';

function renderWithPhase(phase) {
	const queryClient = new QueryClient();
	queryClient.setQueryData(REPLACEMENT_UPLOAD_QUERY_KEY, { phase, name: 'film.mp4', progress: 40, error: '' });
	return renderHook(useReplacementUploadState, {
		wrapper: ({ children }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>,
	});
}

describe('useReplacementUploadState', () => {
	it('counts a replacement that waits for its file as an unfinished upload', () => {
		const { result } = renderWithPhase('file-needed');

		expect(result.current.uploadBusy).toBe(true);
		expect(result.current.hasUnsavedUpload).toBe(true);
	});
});
