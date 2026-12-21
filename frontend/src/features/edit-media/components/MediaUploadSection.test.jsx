const tus = vi.hoisted(() => ({ create: null }));
vi.mock('../../shared/utils/tusUpload', async (importOriginal) => ({
	...(await importOriginal()),
	createTusUploader: (options) => tus.create(options),
}));

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MediaUploadSection } from './MediaUploadSection';

import { REPLACEMENT_UPLOAD_QUERY_KEY } from '../hooks/useReplacementUploadState';

const CONFIG = {
	allowedExtensions: ['mp4'],
	csrfToken: 'csrf-token',
	media: {
		currentMediaFile: {
			name: 'current.mp4',
			url: '/media/current.mp4',
		},
	},
	uploadCancelEndpoint: '/upload/cancel/media-token/',
	uploadEndpoint: '/upload/',
	uploadMaxSize: 1000,
};

function renderMediaUploadSection(status) {
	const queryClient = new QueryClient({
		defaultOptions: {
			queries: {
				retry: false,
			},
		},
	});

	queryClient.setQueryData(REPLACEMENT_UPLOAD_QUERY_KEY, status);

	return render(
		<QueryClientProvider client={queryClient}>
			<MediaUploadSection config={CONFIG} />
		</QueryClientProvider>
	);
}

describe('MediaUploadSection', () => {
	afterEach(() => {
		vi.restoreAllMocks();
	});

	it('keeps the staged replacement visible when server cancel fails', async () => {
		const user = userEvent.setup();
		vi.spyOn(window, 'fetch').mockResolvedValue({ ok: false });

		renderMediaUploadSection({
			phase: 'complete',
			name: 'replacement.mp4',
			progress: 100,
			error: '',
			size: 512,
			id: 7,
		});

		await user.click(screen.getByRole('button', { name: 'Delete' }));

		await waitFor(() => {
			expect(screen.getByText('Could not remove the replacement upload. Please try again.')).toBeInTheDocument();
		});
		expect(screen.getByText('replacement.mp4')).toBeInTheDocument();
		expect(screen.queryByLabelText('Choose media file')).not.toBeInTheDocument();
	});

	describe('discarding a replacement', () => {
		let uploader;

		beforeEach(() => {
			vi.spyOn(window, 'fetch').mockResolvedValue({ ok: true });
			window.CinemataAnalytics = { uploadEvent: vi.fn() };
			tus.create = ({ callbacks }) => {
				// Mirrors the engine's itemLimit: 1 bookkeeping.
				let itemCount = 0;
				let nextId = 0;
				uploader = {
					callbacks,
					addFiles([file]) {
						if (itemCount >= 1) return;
						const id = nextId++;
						itemCount += 1;
						callbacks.onSubmitted(id, file.name);
					},
					cancel: vi.fn((id) => {
						itemCount -= 1;
						callbacks.onCancel(id);
					}),
					reset: vi.fn(() => {
						itemCount = 0;
					}),
					getSize: () => 512,
				};
				return uploader;
			};
		});

		afterEach(() => {
			delete window.CinemataAnalytics;
			tus.create = null;
		});

		async function startReplacement(user) {
			renderMediaUploadSection({ phase: 'idle', name: '', progress: 0, error: '', size: null });
			await user.upload(
				screen.getByLabelText('Choose media files'),
				new File(['video'], 'replacement.mp4', { type: 'video/mp4' })
			);
		}

		function trackedActions() {
			return window.CinemataAnalytics.uploadEvent.mock.calls.map(([action]) => action);
		}

		it('does not count a finished upload as cancelled', async () => {
			const user = userEvent.setup();
			await startReplacement(user);
			act(() => uploader.callbacks.onComplete(0, 'replacement.mp4', { media_url: '/view?m=token' }));

			await user.click(await screen.findByRole('button', { name: 'Delete' }));

			await waitFor(() => expect(trackedActions()).toContain('discard'));
			expect(uploader.cancel).not.toHaveBeenCalled();
			expect(trackedActions()).toEqual(['start', 'complete', 'discard']);
		});

		it('accepts a new file after a finished upload is deleted', async () => {
			const user = userEvent.setup();
			await startReplacement(user);
			act(() => uploader.callbacks.onComplete(0, 'replacement.mp4', { media_url: '/view?m=token' }));

			await user.click(await screen.findByRole('button', { name: 'Delete' }));
			await user.upload(
				await screen.findByLabelText('Choose media files'),
				new File(['video'], 'second.mp4', { type: 'video/mp4' })
			);

			expect(await screen.findByText('second.mp4')).toBeInTheDocument();
		});

		it('stops a transfer that is still running', async () => {
			const user = userEvent.setup();
			await startReplacement(user);

			await user.click(screen.getByRole('button', { name: /cancel/i }));

			await waitFor(() => expect(trackedActions()).toContain('discard'));
			expect(uploader.cancel).toHaveBeenCalledWith(0);
			expect(trackedActions()).toEqual(['start', 'cancel', 'discard']);
		});
	});

	describe('a replacement that waits for the user', () => {
		let uploader;

		beforeEach(() => {
			tus.create = ({ callbacks }) => {
				uploader = {
					callbacks,
					addFiles: ([file]) => callbacks.onSubmitted(0, file.name),
					continueUpload: vi.fn(() => true),
					selectFileAgain: vi.fn(() => true),
					cancel: vi.fn(),
					reset: vi.fn(),
					getSize: () => 512,
				};
				return uploader;
			};
		});

		afterEach(() => {
			tus.create = null;
			delete window.CinemataAnalytics;
		});

		async function startReplacement(user) {
			renderMediaUploadSection({ phase: 'idle', name: '', progress: 0, error: '', size: null });
			await user.upload(
				screen.getByLabelText('Choose media files'),
				new File(['video'], 'replacement.mp4', { type: 'video/mp4' })
			);
		}

		it('links to the sign-in page while the replacement waits for a sign-in', async () => {
			const user = userEvent.setup();
			await startReplacement(user);

			act(() => uploader.callbacks.onStatusChange(0, 'awaiting-sign-in', 'Sign in again.'));

			expect(await screen.findByText('Sign in again.')).toBeInTheDocument();
			expect(screen.getByRole('link', { name: 'Sign in (opens in a new tab)' })).toHaveAttribute(
				'href',
				'/accounts/login/'
			);

			await user.click(screen.getByRole('button', { name: 'Continue' }));

			expect(uploader.continueUpload).toHaveBeenCalledExactlyOnceWith(0);
			expect(screen.queryByRole('link', { name: /Sign in/ })).not.toBeInTheDocument();
		});

		it('continues a replacement the browser can no longer read with the file selected again', async () => {
			const user = userEvent.setup();
			await startReplacement(user);
			vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(() => {});
			const uploadEvent = vi.fn();
			window.CinemataAnalytics = { uploadEvent };

			act(() => uploader.callbacks.onStatusChange(0, 'file-needed', 'Select it again.'));

			expect(await screen.findByText('Select it again.')).toBeInTheDocument();

			await user.click(screen.getByRole('button', { name: 'Select file' }));
			const selected = new File(['video'], 'replacement.mp4', { type: 'video/mp4' });
			fireEvent.change(
				screen.getByText('replacement.mp4').closest('article').querySelector('input[type="file"]'),
				{ target: { files: [selected] } }
			);

			expect(uploader.selectFileAgain).toHaveBeenCalledExactlyOnceWith(0, selected);
			expect(uploadEvent).toHaveBeenCalledExactlyOnceWith('resume', 0);
		});

		it('deletes the stored part when a replacement that waits for its file is cancelled', async () => {
			const user = userEvent.setup();
			vi.spyOn(window, 'fetch').mockResolvedValue({ ok: true });
			await startReplacement(user);

			act(() => uploader.callbacks.onStatusChange(0, 'file-needed', 'Select it again.'));
			await user.click(await screen.findByRole('button', { name: 'Cancel' }));

			await waitFor(() => expect(uploader.cancel).toHaveBeenCalledExactlyOnceWith(0));
		});
	});
});
