import { create } from 'zustand';

import { getAddMediaConfig } from '../utils/helpers';

export const UPLOAD_STATUS = {
	UPLOADING: 'uploading',
	PROCESSING: 'processing',
	PAUSED: 'paused',
	// The browser can no longer read the file; selecting it again continues the upload.
	FILE_NEEDED: 'file-needed',
	COMPLETE: 'complete',
	FAILED: 'failed',
};

export function createDefaultMetadata() {
	return {
		title: '',
		summary: '',
		description: '',
		year_produced: '',
		company: '',
		website: '',
		media_language: 'en',
		media_country: '',
		category: [],
		topics: [],
		content_sensitivity: [],
		new_tags: '',
		// Mirrors single-upload: a default license id is kept so unchecking
		// "All Rights Reserved" yields a valid license, while no_license defaults
		// on (the submitted custom_license becomes the "None" sentinel).
		custom_license: '1',
		no_license: true,
		enable_comments: true,
		allow_download: false,
		state: getAddMediaConfig().defaultMediaStatus || 'public',
		password: '',
		expireEnabled: false,
		startDate: '',
		endDate: '',
		// Stream Protection (HLS encryption) is off by default, matching single-upload.
		is_encrypted: false,
		// Admin-only field, shown only to admins.
		featured: false,
	};
}

const useBulkUploadStore = create((set) => ({
	files: [],
	currentStep: 1,
	subStep: 'basic',
	lastError: null,
	// Selected files the server already holds part of: { id, name, storedBytes, totalBytes }.
	resumeNotices: [],

	addFile: ({ id, name, sizeBytes }) =>
		set((state) => {
			if (state.files.some((file) => file.id === id)) {
				return state;
			}
			return {
				files: [
					...state.files,
					{
						id,
						name,
						sizeBytes,
						uploadStatus: UPLOAD_STATUS.UPLOADING,
						progress: 0,
						friendlyToken: null,
						thumbnailUrl: null,
						// Chosen thumbnail image File, sent as uploaded_poster on submit.
						posterFile: null,
						thumbnailTime: null,
						thumbnailFrame: null,
						error: null,
						metadata: createDefaultMetadata(),
					},
				],
			};
		}),

	updateFile: (id, patch) =>
		set((state) => ({
			files: state.files.map((file) => (file.id === id ? { ...file, ...patch } : file)),
		})),

	removeFile: (id) =>
		set((state) => ({
			files: state.files.filter((file) => file.id !== id),
		})),

	removeSubmittedFiles: (tokens) => {
		const submittedTokens = new Set(tokens.filter(Boolean));
		if (submittedTokens.size === 0) {
			return;
		}
		set((state) => ({
			files: state.files.filter((file) => !submittedTokens.has(file.friendlyToken)),
		}));
	},

	setMetadata: (id, patch) =>
		set((state) => ({
			files: state.files.map((file) =>
				file.id === id ? { ...file, metadata: { ...file.metadata, ...patch } } : file
			),
		})),

	setPosterFile: (id, posterFile) =>
		set((state) => ({
			files: state.files.map((file) =>
				file.id === id ? { ...file, posterFile, thumbnailTime: null, thumbnailFrame: null } : file
			),
		})),

	setThumbnailTime: (id, thumbnailTime, thumbnailFrame = null) =>
		set((state) => ({
			files: state.files.map((file) =>
				file.id === id ? { ...file, thumbnailTime, thumbnailFrame, posterFile: null } : file
			),
		})),

	setStep: (currentStep) => set({ currentStep }),
	setSubStep: (subStep) => set({ subStep }),
	setLastError: (lastError) => set({ lastError }),
	addResumeNotice: (notice) => set((state) => ({ resumeNotices: [...state.resumeNotices, notice] })),
	clearResumeNotices: () => set({ resumeNotices: [] }),
	reset: () => set({ files: [], currentStep: 1, subStep: 'basic', lastError: null, resumeNotices: [] }),
}));

export default useBulkUploadStore;
