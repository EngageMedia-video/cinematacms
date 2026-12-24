import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

const network = vi.hoisted(() => ({ get: [] }));

vi.mock('../../functions', async (importOriginal) => ({
	...(await importOriginal()),
	getRequest: (url, sync, onSuccess, onError) => network.get.push({ url, onSuccess, onError }),
	postRequest: () => {},
	deleteRequest: () => {},
}));

describe('MediaPageStore viewing pass integration', () => {
	let MediaPageStore;
	let MediaPageActions;

	beforeAll(async () => {
		const { ensureSidebarStoryMediaCMS } = await import(
			'../../../../features/layout/Sidebar/storybook/sidebarStoryHelpers.jsx'
		);
		ensureSidebarStoryMediaCMS('light');
		window.MediaCMS.mediaId = 'film1';
		window.history.replaceState(null, '', '/view?m=film1');

		MediaPageStore = (await import('./store.js')).default;
		MediaPageActions = await import('./actions.js');
	});

	afterEach(() => {
		vi.restoreAllMocks();
		delete window.MediaCMS.access_token;
	});

	it('requests a viewing pass for HLS media, stores the viewing code, and appends ?pass= to every playlist URL', async () => {
		const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
			ok: true,
			json: async () => ({ pass: 'vp-tok-1', viewing_code: 'K7M3P9QX', expires_in: 900 }),
		});

		const loaded = new Promise((resolve) => MediaPageStore.once('loaded_media_data', resolve));
		MediaPageActions.loadMediaData();
		network.get
			.findLast(({ url }) => url.includes('media/film1'))
			.onSuccess({
				data: {
					friendly_token: 'film1',
					uid: '00000000-0000-4000-8000-000000000001',
					title: 'HLS Film',
					media_type: 'video',
					state: 'public',
					author_thumbnail: '',
					related_media: [],
					encodings_info: {
						720: { h264: { url: '/media/encoded/film1-720.mp4', status: 'success', progress: 100 } },
					},
					hls_info: {
						master_file: '/media/hls/uid/v1/master.m3u8?v=v1',
						'720_playlist': '/media/hls/uid/v1/media-1/stream.m3u8?v=v1',
						'480_playlist': '/media/hls/uid/v1/media-2/stream.m3u8?v=v1',
					},
				},
			});

		await loaded;

		expect(fetchSpy).toHaveBeenCalledWith(
			'/api/v1/media/film1/viewing-pass',
			expect.objectContaining({ method: 'POST', credentials: 'same-origin' })
		);
		expect(MediaPageStore.get('viewing-code')).toBe('K7M3P9QX');
		expect(MediaPageStore.get('viewing-pass')).toEqual({
			pass: 'vp-tok-1',
			viewingCode: 'K7M3P9QX',
			expiresIn: 900,
		});
		expect(MediaPageStore.get('media-data').hls_info).toEqual({
			master_file: '/media/hls/uid/v1/master.m3u8?v=v1&pass=vp-tok-1',
			'720_playlist': '/media/hls/uid/v1/media-1/stream.m3u8?v=v1&pass=vp-tok-1',
			'480_playlist': '/media/hls/uid/v1/media-2/stream.m3u8?v=v1&pass=vp-tok-1',
		});
		// Encoded MP4 URL is untouched
		expect(MediaPageStore.get('media-data').encodings_info[720].h264.url).toBe('/media/encoded/film1-720.mp4');
	});

	it('forwards MediaCMS.access_token when requesting a viewing pass for restricted media', async () => {
		window.MediaCMS.access_token = 'restricted-tok-9';
		const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
			ok: true,
			json: async () => ({ pass: 'vp-rest-1', viewing_code: 'ABCD2345', expires_in: 900 }),
		});

		const loaded = new Promise((resolve) => MediaPageStore.once('loaded_media_data', resolve));
		MediaPageActions.loadMediaData();
		network.get
			.findLast(({ url }) => url.includes('media/film1'))
			.onSuccess({
				data: {
					friendly_token: 'film1',
					uid: '00000000-0000-4000-8000-000000000002',
					title: 'Restricted Film',
					media_type: 'video',
					state: 'restricted',
					author_thumbnail: '',
					related_media: [],
					encodings_info: {},
					hls_info: {
						master_file: '/media/hls/uid/v1/master.m3u8',
					},
				},
			});

		await loaded;

		expect(fetchSpy).toHaveBeenCalledWith(
			'/api/v1/media/film1/viewing-pass?token=restricted-tok-9',
			expect.objectContaining({ method: 'POST', credentials: 'same-origin' })
		);
		expect(MediaPageStore.get('viewing-code')).toBe('ABCD2345');
	});

	it('strips unauthenticated HLS URLs on viewing-pass failure and keeps available MP4 encodings', async () => {
		vi.spyOn(globalThis, 'fetch').mockResolvedValue({
			ok: false,
			status: 503,
			json: async () => ({ detail: 'Unavailable' }),
		});

		const loaded = new Promise((resolve) => MediaPageStore.once('loaded_media_data', resolve));
		MediaPageActions.loadMediaData();
		network.get
			.findLast(({ url }) => url.includes('media/film1'))
			.onSuccess({
				data: {
					friendly_token: 'film1',
					uid: '00000000-0000-4000-8000-000000000003',
					title: 'MP4 Fallback Film',
					media_type: 'video',
					state: 'public',
					author_thumbnail: '',
					related_media: [],
					encodings_info: {
						720: { h264: { url: '/media/encoded/film1-720.mp4', status: 'success', progress: 100 } },
					},
					hls_info: {
						master_file: '/media/hls/uid/v1/master.m3u8',
					},
				},
			});

		await loaded;

		expect(MediaPageStore.get('viewing-pass')).toBeNull();
		expect(MediaPageStore.get('media-data').hls_info).toEqual({});
		expect(MediaPageStore.get('media-data').encodings_info[720].h264.url).toBe('/media/encoded/film1-720.mp4');
		expect(MediaPageStore.get('media-load-error-type')).toBeNull();
	});

	it('strips HLS URLs and sets a load error when viewing-pass fails and no non-HLS encoding exists', async () => {
		vi.spyOn(globalThis, 'fetch').mockResolvedValue({
			ok: false,
			status: 503,
			json: async () => ({ detail: 'Unavailable' }),
		});

		const loaded = new Promise((resolve) => MediaPageStore.once('loaded_media_data', resolve));
		MediaPageActions.loadMediaData();
		network.get
			.findLast(({ url }) => url.includes('media/film1'))
			.onSuccess({
				data: {
					friendly_token: 'film1',
					uid: '00000000-0000-4000-8000-000000000004',
					title: 'HLS Only Film',
					media_type: 'video',
					state: 'public',
					author_thumbnail: '',
					related_media: [],
					encodings_info: {},
					hls_info: {
						master_file: '/media/hls/uid/v1/master.m3u8',
					},
				},
			});

		await loaded;

		expect(MediaPageStore.get('media-data').hls_info).toEqual({});
		expect(MediaPageStore.get('media-load-error-type')).toBe('viewingPassFailed');
	});

	it('propagates a refreshed viewing pass into stored media hls_info URLs', async () => {
		vi.spyOn(globalThis, 'fetch').mockResolvedValue({
			ok: true,
			json: async () => ({ pass: 'vp-initial', viewing_code: 'INIT1234', expires_in: 900 }),
		});

		const loaded = new Promise((resolve) => MediaPageStore.once('loaded_media_data', resolve));
		MediaPageActions.loadMediaData();
		network.get
			.findLast(({ url }) => url.includes('media/film1'))
			.onSuccess({
				data: {
					friendly_token: 'film1',
					uid: '00000000-0000-4000-8000-000000000005',
					title: 'Refresh Film',
					media_type: 'video',
					state: 'public',
					author_thumbnail: '',
					related_media: [],
					encodings_info: {},
					hls_info: {
						master_file: '/media/hls/uid/v1/master.m3u8?v=1',
						'720_playlist': '/media/hls/uid/v1/media-1/stream.m3u8?v=1',
					},
				},
			});
		await loaded;

		MediaPageStore.setViewingPass({ pass: 'vp-fresh', viewingCode: 'FRSH5678', expiresIn: 900 });

		expect(MediaPageStore.get('viewing-code')).toBe('FRSH5678');
		expect(MediaPageStore.get('media-data').hls_info).toEqual({
			master_file: '/media/hls/uid/v1/master.m3u8?v=1&pass=vp-fresh',
			'720_playlist': '/media/hls/uid/v1/media-1/stream.m3u8?v=1&pass=vp-fresh',
		});
	});
});
