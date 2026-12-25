import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';

const fakePlayer = vi.hoisted(() => ({ current: null }));

vi.mock('../../../pages/MediaPage/store.js', () => {
	const values = {};
	return {
		default: {
			values,
			get: (key) => values[key] ?? null,
			set: (key, value) => {
				values[key] = value;
			},
			setViewingPass: vi.fn(),
			on() {},
			removeListener() {},
		},
	};
});

vi.mock('../../../pages/MediaPage/actions.js', () => ({ switchMedia: vi.fn() }));

vi.mock('./store.js', () => ({ default: { get: () => null, on() {}, removeListener() {} } }));

vi.mock('../../../pages/_PageStore.js', async () => {
	const { EventEmitter } = await import('events');
	const store = new EventEmitter();
	store.get = (key) => ('config-media-item' === key ? { displayViews: true } : null);
	return { default: store };
});

vi.mock('../../../contexts/SiteContext', () => ({
	default: { _currentValue: { id: 'site', url: 'http://localhost' } },
	SiteConsumer: ({ children }) => children({ id: 'site', url: 'http://localhost' }),
}));

vi.mock('../../-NEW-/VideoPlayer.js', async () => {
	const { useEffect, useRef } = await import('react');
	const { EventEmitter } = await import('events');
	return {
		VideoPlayerError: () => null,
		VideoPlayer: function VideoPlayer(props) {
			const wrapper = useRef(null);
			fakePlayer.props = props;
			useEffect(() => {
				const events = new EventEmitter();
				const el = document.createElement('div');
				el.appendChild(document.createElement('video'));
				wrapper.current.appendChild(el);
				fakePlayer.current = {
					el: () => el,
					one: (name, callback) => events.once(name, callback),
					on: (name, callback) => events.on(name, callback),
					off: (name, callback) => events.off(name, callback),
					trigger: (name) => events.emit(name),
					ready: (callback) => callback(),
					pause() {},
					play() {},
				};
				props.onPlayerInitCallback({ player: fakePlayer.current, isEnded: () => true }, el.firstChild);
			}, []);
			return <div ref={wrapper} />;
		},
	};
});

import MediaPageStore from '../../../pages/MediaPage/store.js';
import PageStore from '../../../pages/_PageStore.js';
import * as MediaPageActions from '../../../pages/MediaPage/actions.js';
import VideoViewer from './index.js';

const MEDIA = {
	friendly_token: 'a',
	title: 'A',
	encoding_status: 'success',
	encodings_info: {},
	hls_info: { master_file: '/media/hls/a/master.m3u8' },
	related_media: [],
	duration: 60,
};

describe('VideoViewer at the end of a playlist item', () => {
	let navigations;
	let fullscreenElement;

	beforeEach(() => {
		vi.useFakeTimers();
		navigations = [];
		fullscreenElement = null;
		Object.defineProperty(document, 'fullscreenElement', { configurable: true, get: () => fullscreenElement });
		vi.stubGlobal('location', {
			...window.location,
			pathname: '/view',
			search: '?m=a&pl=pl1',
			get href() {
				return 'http://localhost/view?m=a&pl=pl1';
			},
			set href(value) {
				navigations.push(value);
			},
		});
		Object.assign(MediaPageStore.values, {
			'playlist-id': 'pl1',
			'playlist-next-media': { friendly_token: 'b', url: '/view?m=b', title: 'B', duration: 60 },
		});
	});

	afterEach(() => {
		delete document.fullscreenElement;
		vi.unstubAllGlobals();
		vi.useRealTimers();
		vi.clearAllMocks();
	});

	function renderViewer(fullscreenContainerRef) {
		return render(
			<VideoViewer
				data={MEDIA}
				siteUrl="http://localhost"
				inEmbed={false}
				fullscreenContainerRef={fullscreenContainerRef}
			/>,
			{ container: fullscreenContainerRef.current }
		);
	}

	it('plays the next item in this page while the page container is fullscreen', () => {
		const containerRef = { current: document.body.appendChild(document.createElement('div')) };
		fullscreenElement = containerRef.current;
		renderViewer(containerRef);

		act(() => fakePlayer.current.trigger('ended'));
		act(() => vi.advanceTimersByTime(3000));

		expect(navigations).toEqual([]);
		expect(MediaPageActions.switchMedia).toHaveBeenCalledWith({
			friendlyToken: 'b',
			url: '/view?m=b&pl=pl1',
			onFallback: expect.any(Function),
		});

		// An item that cannot play in place keeps the fullscreen restore prompt.
		MediaPageActions.switchMedia.mock.calls[0][0].onFallback();
		expect(navigations).toEqual(['/view?m=b&pl=pl1&fs=1']);
	});

	// The viewer is replaced for every playlist item played in place.
	it('stops listening for the autoplay switch once it is replaced', () => {
		const before = PageStore.listenerCount('switched_media_auto_play');
		const containerRef = { current: document.body.appendChild(document.createElement('div')) };
		const { unmount } = renderViewer(containerRef);
		expect(PageStore.listenerCount('switched_media_auto_play')).toBe(before + 1);

		unmount();

		expect(PageStore.listenerCount('switched_media_auto_play')).toBe(before);
	});

	it('does not move on after the viewer is gone', () => {
		const containerRef = { current: document.body.appendChild(document.createElement('div')) };
		fullscreenElement = containerRef.current;
		const { unmount } = renderViewer(containerRef);

		act(() => fakePlayer.current.trigger('ended'));
		unmount();
		act(() => vi.advanceTimersByTime(3000));

		expect(MediaPageActions.switchMedia).not.toHaveBeenCalled();
		expect(navigations).toEqual([]);
	});

	it('still opens the next item page when not fullscreen', () => {
		const containerRef = { current: document.body.appendChild(document.createElement('div')) };
		renderViewer(containerRef);

		act(() => fakePlayer.current.trigger('ended'));
		act(() => vi.advanceTimersByTime(3000));

		expect(MediaPageActions.switchMedia).not.toHaveBeenCalled();
		expect(navigations).toEqual(['/view?m=b&pl=pl1']);
	});

	it('offers the previous and next playlist items in the player controls', () => {
		MediaPageStore.values['playlist-previous-media'] = { friendly_token: 'z', url: '/view?m=z' };
		const containerRef = { current: document.body.appendChild(document.createElement('div')) };
		renderViewer(containerRef);

		expect(fakePlayer.props.hasPreviousLink).toBe(true);
		expect(fakePlayer.props.hasNextLink).toBe(true);

		fakePlayer.props.onClickPreviousCallback();
		fakePlayer.props.onClickNextCallback();

		expect(navigations).toEqual(['/view?m=z&pl=pl1', '/view?m=b&pl=pl1']);
		delete MediaPageStore.values['playlist-previous-media'];
	});
});

describe('VideoViewer seek preview', () => {
	afterEach(() => {
		vi.clearAllMocks();
	});

	// The site config template emits the site URL with a trailing slash, and the
	// server answers "https://host//media/..." with a 404, which left the seek
	// preview as an empty box.
	it('loads the sprite sheet from a single-slash URL when the site URL ends in a slash', () => {
		const container = document.body.appendChild(document.createElement('div'));
		render(
			<VideoViewer
				data={{
					...MEDIA,
					sprites_url: '/media/original/thumbnails/user/jay/a.mp4sprites.jpg?v=1',
					sprite_num_secs: 10,
				}}
				siteUrl="https://cinemata.test/"
				inEmbed={false}
				fullscreenContainerRef={{ current: container }}
			/>,
			{ container }
		);

		expect(fakePlayer.props.previewSprite.url).toBe(
			'https://cinemata.test/media/original/thumbnails/user/jay/a.mp4sprites.jpg?v=1'
		);
	});
});

describe('VideoViewer viewing pass across quality switches', () => {
	afterEach(() => {
		vi.clearAllMocks();
	});

	it('preserves the viewing pass query parameter on initial sources and every resolution option', () => {
		const container = document.body.appendChild(document.createElement('div'));
		render(
			<VideoViewer
				data={{
					...MEDIA,
					hls_info: {
						master_file: '/media/hls/a/v1/master.m3u8?v=v1&pass=vp-99',
						'720_playlist': '/media/hls/a/v1/media-1/stream.m3u8?v=v1&pass=vp-99',
						'480_playlist': '/media/hls/a/v1/media-2/stream.m3u8?v=v1&pass=vp-99',
					},
				}}
				siteUrl="https://cinemata.test/"
				inEmbed={false}
				fullscreenContainerRef={{ current: container }}
			/>,
			{ container }
		);

		expect(fakePlayer.props.sources).toEqual([
			{ src: 'http://localhost/media/hls/a/v1/master.m3u8?v=v1&pass=vp-99' },
		]);
		expect(fakePlayer.props.info.Auto.url).toEqual(['http://localhost/media/hls/a/v1/master.m3u8?v=v1&pass=vp-99']);
		expect(fakePlayer.props.info['720'].url).toEqual([
			'http://localhost/media/hls/a/v1/media-1/stream.m3u8?v=v1&pass=vp-99',
		]);
		expect(fakePlayer.props.info['480'].url).toEqual([
			'http://localhost/media/hls/a/v1/media-2/stream.m3u8?v=v1&pass=vp-99',
		]);
		expect(typeof fakePlayer.props.onRefreshViewingPass).toBe('function');
	});

	it('requests a fresh viewing pass when the player reloads a resolution', async () => {
		const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
			ok: true,
			json: async () => ({ pass: 'vp-refreshed', viewing_code: 'REF12345', expires_in: 900 }),
		});
		const container = document.body.appendChild(document.createElement('div'));
		render(
			<VideoViewer
				data={{
					...MEDIA,
					hls_info: {
						master_file: '/media/hls/a/v1/master.m3u8?v=v1&pass=vp-99',
						'720_playlist': '/media/hls/a/v1/media-1/stream.m3u8?v=v1&pass=vp-99',
					},
				}}
				siteUrl="https://cinemata.test/"
				inEmbed={false}
				fullscreenContainerRef={{ current: container }}
			/>,
			{ container }
		);

		const nextPass = await fakePlayer.props.onRefreshViewingPass();

		expect(fetchSpy).toHaveBeenCalledWith(
			'/api/v1/media/a/viewing-pass',
			expect.objectContaining({ method: 'POST', credentials: 'same-origin' })
		);
		expect(nextPass).toBe('vp-refreshed');
		expect(MediaPageStore.setViewingPass).toHaveBeenCalledWith(
			expect.objectContaining({ pass: 'vp-refreshed', viewingCode: 'REF12345', expiresIn: 900 })
		);
		fetchSpy.mockRestore();
	});

	it('discards a refreshed viewing pass when unmounted or when the current media changes while pending', async () => {
		let resolveUnmountFetch;
		const fetchSpy = vi
			.spyOn(globalThis, 'fetch')
			.mockImplementationOnce(
				() =>
					new Promise((resolve) => {
						resolveUnmountFetch = () =>
							resolve({
								ok: true,
								json: async () => ({
									pass: 'vp-stale-unmount',
									viewing_code: 'OLD12345',
									expires_in: 900,
								}),
							});
					})
			)
			.mockImplementationOnce(() =>
				Promise.resolve({
					ok: true,
					json: async () => ({ pass: 'vp-stale-media', viewing_code: 'OLD67890', expires_in: 900 }),
				})
			);

		MediaPageStore.setViewingPass.mockClear();
		MediaPageStore.set('media-id', 'a');

		// 1. Unmount while refresh is pending
		const container1 = document.body.appendChild(document.createElement('div'));
		const { unmount } = render(
			<VideoViewer
				data={{
					...MEDIA,
					hls_info: { master_file: '/media/hls/a/v1/master.m3u8?pass=vp-99' },
				}}
				siteUrl="https://cinemata.test/"
				inEmbed={false}
				fullscreenContainerRef={{ current: container1 }}
			/>,
			{ container: container1 }
		);
		const pendingAfterUnmount = fakePlayer.props.onRefreshViewingPass();
		unmount();
		resolveUnmountFetch();
		expect(await pendingAfterUnmount).toBeNull();
		expect(MediaPageStore.setViewingPass).not.toHaveBeenCalled();

		// 2. Store switches to another media while refresh is pending
		const container2 = document.body.appendChild(document.createElement('div'));
		render(
			<VideoViewer
				data={{
					...MEDIA,
					hls_info: { master_file: '/media/hls/a/v1/master.m3u8?pass=vp-99' },
				}}
				siteUrl="https://cinemata.test/"
				inEmbed={false}
				fullscreenContainerRef={{ current: container2 }}
			/>,
			{ container: container2 }
		);
		const pendingAfterSwitch = fakePlayer.props.onRefreshViewingPass();
		MediaPageStore.set('media-id', 'b');
		expect(await pendingAfterSwitch).toBeNull();
		expect(MediaPageStore.setViewingPass).not.toHaveBeenCalled();

		fetchSpy.mockRestore();
	});
});
