import { act, renderHook } from '@testing-library/react';
import useBulkUploadStore from '../useBulkUploadStore';
import { useBulkUpload } from './useBulkUpload';

const tus = vi.hoisted(() => ({ create: null }));
vi.mock('../../../shared/utils/tusUpload', async (importOriginal) => ({
	...(await importOriginal()),
	createTusUploader: (options) => tus.create(options),
}));

describe('useBulkUpload engine bookkeeping', () => {
	let callbacks;
	let uploader;

	beforeEach(() => {
		tus.create = (options) => {
			callbacks = options.callbacks;
			uploader = {
				addFiles: vi.fn(),
				remove: vi.fn(),
				cancel: vi.fn(),
				cancelAll: vi.fn(),
				confirmResume: vi.fn(),
				getFile: (id) => new File(['video'], `film-${id}.mp4`),
				getSize: () => 5,
			};
			return uploader;
		};
		vi.stubGlobal(
			'fetch',
			vi.fn(async () => ({ ok: true, json: async () => ({}) }))
		);
	});

	afterEach(() => {
		useBulkUploadStore.getState().reset();
		tus.create = null;
		vi.unstubAllGlobals();
	});

	function startTwoUploads() {
		const hook = renderHook(useBulkUpload);
		act(() => {
			callbacks.onSubmitted(0, 'film-0.mp4');
			callbacks.onSubmitted(1, 'film-1.mp4');
		});
		return hook;
	}

	it('keeps the engine files of rows that are still listed', () => {
		startTwoUploads();

		expect(uploader.remove).not.toHaveBeenCalled();
	});

	it('releases the engine file when a row is removed from the store', () => {
		startTwoUploads();

		act(() => useBulkUploadStore.getState().removeFile(1));

		expect(uploader.remove).toHaveBeenCalledExactlyOnceWith(1);
	});

	it('releases every engine file when the store is reset', () => {
		startTwoUploads();

		act(() => useBulkUploadStore.getState().reset());

		expect(uploader.remove.mock.calls).toEqual([[0], [1]]);
	});

	it('lists the files the server already holds part of, and starts them all on confirm', () => {
		const { result } = startTwoUploads();
		act(() => {
			callbacks.onResumeFound(0, 'film-0.mp4', 2, 5);
			callbacks.onResumeFound(1, 'film-1.mp4', 3, 5);
		});

		expect(useBulkUploadStore.getState().resumeNotices).toEqual([
			{ id: 0, name: 'film-0.mp4', storedBytes: 2, totalBytes: 5 },
			{ id: 1, name: 'film-1.mp4', storedBytes: 3, totalBytes: 5 },
		]);

		act(() => result.current.confirmResumes());

		expect(uploader.confirmResume.mock.calls).toEqual([[0], [1]]);
		expect(useBulkUploadStore.getState().resumeNotices).toEqual([]);
	});

	it('releases the old file before a reupload adds its replacement', () => {
		const { result } = startTwoUploads();
		const order = [];
		uploader.remove.mockImplementation((id) => order.push(['remove', id]));
		uploader.addFiles.mockImplementation(([file]) => order.push(['add', file.name]));

		act(() => result.current.reupload(1));

		expect(order).toEqual([
			['remove', 1],
			['add', 'film-1.mp4'],
		]);
	});

	const row = (id) => useBulkUploadStore.getState().files.find((file) => file.id === id);

	it('marks a row that waits for a sign-in, and clears the mark when it continues', () => {
		const { result } = startTwoUploads();
		uploader.continueUpload = vi.fn(() => true);

		act(() => callbacks.onStatusChange(0, 'awaiting-sign-in', 'Sign in again.'));

		expect(row(0)).toMatchObject({ uploadStatus: 'paused', error: 'Sign in again.', awaitingSignIn: true });
		expect(row(1).awaitingSignIn).toBeFalsy();

		act(() => result.current.resume(0));

		expect(row(0)).toMatchObject({ uploadStatus: 'uploading', error: null, awaitingSignIn: false });
	});

	it('asks for a file the browser can no longer read, and continues with the file selected again', () => {
		const { result } = startTwoUploads();
		uploader.selectFileAgain = vi.fn(() => true);
		const uploadEvent = vi.fn();
		vi.stubGlobal('CinemataAnalytics', { uploadEvent });

		act(() => callbacks.onStatusChange(0, 'file-needed', 'Select it again.'));

		expect(row(0)).toMatchObject({ uploadStatus: 'file-needed', error: 'Select it again.' });

		const file = new File(['video'], 'film-0.mp4');
		act(() => result.current.selectFileAgain(0, file));

		expect(uploader.selectFileAgain).toHaveBeenCalledExactlyOnceWith(0, file);
		expect(uploadEvent).toHaveBeenCalledExactlyOnceWith('resume', 0);
		expect(row(0)).toMatchObject({ uploadStatus: 'uploading', error: null });
	});
});
