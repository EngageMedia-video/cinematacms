import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const videoPlayerSpy = vi.hoisted(() => ({ props: null }));

vi.mock('../../pages/_PageStore.js', () => ({
	default: { get: () => null, on() {}, removeListener() {} },
}));

vi.mock('./VideoPlayer.js', () => ({
	VideoPlayer: function VideoPlayerMock(props) {
		videoPlayerSpy.props = props;
		return <div data-testid="video-player-mock" />;
	},
}));

vi.mock('../../contexts/SiteContext', async () => {
	const React = await import('react');
	const SiteContext = React.createContext({ id: 'site', url: 'https://cinemata.test' });
	SiteContext._currentValue = { id: 'site', url: 'https://cinemata.test' };
	return { default: SiteContext };
});

vi.mock('../../contexts/ApiUrlContext', async () => {
	const React = await import('react');
	return { default: React.createContext({ media: '/api/v1/media' }) };
});

import { VideoPlayerByPageLink } from './VideoPlayerByPageLink.js';

describe('VideoPlayerByPageLink viewing pass fallback and retry', () => {
	afterEach(() => {
		videoPlayerSpy.props = null;
		vi.restoreAllMocks();
	});

	it('drops HLS from sources and quality options when the viewing-pass request fails, keeping usable MP4 encodings', async () => {
		const originalCreateElement = document.createElement.bind(document);
		vi.spyOn(document, 'createElement').mockImplementation((tagName, options) => {
			const el = originalCreateElement(tagName, options);
			if ('video' === tagName) {
				el.canPlayType = () => 'probably';
			}
			return el;
		});

		vi.spyOn(globalThis, 'fetch')
			.mockResolvedValueOnce({
				ok: true,
				json: async () => ({
					uid: 'u1',
					title: 'Fallback Film',
					media_type: 'video',
					state: 'public',
					hls_info: {
						master_file: '/media/hls/u1/v1/master.m3u8?v=1',
						'720_playlist': '/media/hls/u1/v1/media-1/stream.m3u8?v=1',
					},
					encodings_info: {
						720: {
							h264: { url: '/media/encoded/u1-720.mp4', status: 'success', progress: 100 },
						},
					},
					subtitles_info: [],
				}),
			})
			.mockResolvedValueOnce({
				ok: false,
				status: 503,
				json: async () => ({ detail: 'Unavailable' }),
			});

		render(<VideoPlayerByPageLink pageLink="/view?m=film-mp4" />);

		await screen.findByTestId('video-player-mock');
		expect(videoPlayerSpy.props.sources).toEqual([
			{ src: 'https://cinemata.test/media/encoded/u1-720.mp4', encodings_status: 'success' },
		]);
		expect(videoPlayerSpy.props.info.Auto).toBeUndefined();
		expect(videoPlayerSpy.props.info['720']).toEqual({
			format: ['h264'],
			url: ['https://cinemata.test/media/encoded/u1-720.mp4'],
		});
	});

	it('renders a Retry action when the viewing-pass request fails and no usable MP4 encoding remains', async () => {
		const mediaPayload = {
			uid: 'u2',
			title: 'HLS Only Film',
			media_type: 'video',
			state: 'public',
			hls_info: {
				master_file: '/media/hls/u2/v1/master.m3u8?v=1',
				'720_playlist': '/media/hls/u2/v1/media-1/stream.m3u8?v=1',
			},
			encodings_info: {},
			subtitles_info: [],
		};

		vi.spyOn(globalThis, 'fetch')
			.mockResolvedValueOnce({ ok: true, json: async () => mediaPayload })
			.mockResolvedValueOnce({ ok: false, status: 503, json: async () => ({ detail: 'Unavailable' }) })
			.mockResolvedValueOnce({ ok: true, json: async () => mediaPayload })
			.mockResolvedValueOnce({
				ok: true,
				json: async () => ({ pass: 'vp-retry-ok', viewing_code: 'R3TRY888', expires_in: 900 }),
			});

		render(<VideoPlayerByPageLink pageLink="/view?m=film-hls" />);

		const retryButton = await screen.findByRole('button', { name: 'Retry' });
		expect(screen.queryByTestId('video-player-mock')).toBeNull();

		fireEvent.click(retryButton);

		await waitFor(() => {
			expect(screen.getByTestId('video-player-mock')).toBeInTheDocument();
		});
		expect(videoPlayerSpy.props.sources[0]).toEqual({
			src: 'https://cinemata.test/media/hls/u2/v1/master.m3u8?v=1&pass=vp-retry-ok',
		});
		expect(videoPlayerSpy.props.sources.every((s) => s.src.includes('pass=vp-retry-ok'))).toBe(true);
		expect(videoPlayerSpy.props.info['720'].url).toEqual([
			'https://cinemata.test/media/hls/u2/v1/media-1/stream.m3u8?v=1&pass=vp-retry-ok',
		]);
	});

	it('shows the Retry action when the metadata request rejects or fails and recovers on retry', async () => {
		const mediaPayload = {
			uid: 'u3',
			title: 'Recovered Film',
			media_type: 'video',
			state: 'public',
			hls_info: {
				master_file: '/media/hls/u3/v1/master.m3u8?v=1',
			},
			encodings_info: {},
			subtitles_info: [],
		};

		vi.spyOn(globalThis, 'fetch')
			.mockRejectedValueOnce(new Error('network error'))
			.mockResolvedValueOnce({ ok: false, status: 503, json: async () => ({ detail: 'Unavailable' }) })
			.mockResolvedValueOnce({ ok: true, json: async () => mediaPayload })
			.mockResolvedValueOnce({
				ok: true,
				json: async () => ({ pass: 'vp-meta-ok', viewing_code: 'META1234', expires_in: 900 }),
			});

		render(<VideoPlayerByPageLink pageLink="/view?m=film-meta" />);

		const firstRetry = await screen.findByRole('button', { name: 'Retry' });
		fireEvent.click(firstRetry);

		const secondRetry = await screen.findByRole('button', { name: 'Retry' });
		fireEvent.click(secondRetry);

		await waitFor(() => {
			expect(screen.getByTestId('video-player-mock')).toBeInTheDocument();
		});
		expect(videoPlayerSpy.props.sources[0]).toEqual({
			src: 'https://cinemata.test/media/hls/u3/v1/master.m3u8?v=1&pass=vp-meta-ok',
		});
		expect(videoPlayerSpy.props.sources.every((s) => s.src.includes('pass=vp-meta-ok'))).toBe(true);
	});
});
