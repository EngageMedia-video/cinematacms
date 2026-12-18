// The media page builds the author's profile picture URL from the site URL,
// which the site config template always emits with a trailing slash.
import { beforeAll, describe, expect, it, vi } from 'vitest';

const network = vi.hoisted(() => ({ get: [] }));

vi.mock('../../functions', async (importOriginal) => ({
	...(await importOriginal()),
	getRequest: (url, sync, onSuccess, onError) => network.get.push({ url, onSuccess, onError }),
	postRequest: () => {},
	deleteRequest: () => {},
}));

describe('MediaPageStore media-author-thumbnail-url', () => {
	let MediaPageStore;
	let MediaPageActions;

	function loadMedia(authorThumbnail) {
		MediaPageActions.loadMediaData();
		network.get
			.findLast(({ url }) => url.includes('media/a'))
			.onSuccess({
				data: {
					friendly_token: 'a',
					uid: '00000000-0000-4000-8000-000000000001',
					title: 'A title',
					media_type: 'video',
					state: 'public',
					author_thumbnail: authorThumbnail,
					related_media: [],
					encodings_info: {},
					hls_info: {},
					reported_times: 0,
				},
			});
	}

	beforeAll(async () => {
		const { ensureSidebarStoryMediaCMS } = await import(
			'../../../../features/layout/Sidebar/storybook/sidebarStoryHelpers.jsx'
		);
		ensureSidebarStoryMediaCMS('light');
		// templates/config/installation/site.html emits `url: '{{FRONTEND_HOST}}/'`.
		window.MediaCMS.site.url = 'https://cinemata.test/';
		window.MediaCMS.mediaId = 'a';
		window.history.replaceState(null, '', '/view?m=a');

		MediaPageStore = (await import('./store.js')).default;
		MediaPageActions = await import('./actions.js');
	});

	it('joins a root-relative picture path with one slash after the origin', () => {
		loadMedia('/media/userlogos/2025/07/25/unnamed.jpg');

		expect(MediaPageStore.get('media-author-thumbnail-url')).toBe(
			'https://cinemata.test/media/userlogos/2025/07/25/unnamed.jpg'
		);
	});

	it('keeps an absolute picture URL as it is', () => {
		loadMedia('https://cdn.example.org/media/userlogos/a.jpg');

		expect(MediaPageStore.get('media-author-thumbnail-url')).toBe('https://cdn.example.org/media/userlogos/a.jpg');
	});
});
