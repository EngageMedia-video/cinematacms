import { afterEach, describe, expect, it, vi } from 'vitest';
import { appendViewingPass, applyViewingPassToHlsInfo, hasHlsInfo, requestViewingPass } from './viewingPass';

describe('viewingPass helpers', () => {
	afterEach(() => {
		vi.restoreAllMocks();
		document.cookie = 'csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
	});

	it('detects whether hls_info contains any playable playlist URL', () => {
		expect(hasHlsInfo(null)).toBe(false);
		expect(hasHlsInfo({})).toBe(false);
		expect(hasHlsInfo({ master_file: '' })).toBe(false);
		expect(hasHlsInfo({ master_file: '/media/hls/abc/master.m3u8' })).toBe(true);
		expect(hasHlsInfo({ '720_playlist': '/media/hls/abc/720.m3u8?v=1' })).toBe(true);
	});

	it('appends ?pass= or &pass= to relative and absolute HLS URLs only', () => {
		expect(appendViewingPass('/media/hls/abc/master.m3u8', 'vp1')).toBe('/media/hls/abc/master.m3u8?pass=vp1');
		expect(appendViewingPass('/media/hls/abc/master.m3u8?v=123', 'vp1')).toBe(
			'/media/hls/abc/master.m3u8?v=123&pass=vp1'
		);
		expect(appendViewingPass('https://cinemata.test/media/hls/abc/720.m3u8?v=2', 'vp1')).toBe(
			'https://cinemata.test/media/hls/abc/720.m3u8?v=2&pass=vp1'
		);
		expect(appendViewingPass('/media/encoded/video.mp4?v=1', 'vp1')).toBe('/media/encoded/video.mp4?v=1');
		expect(appendViewingPass('/media/hls/abc/master.m3u8', '')).toBe('/media/hls/abc/master.m3u8');
	});

	it('applies the viewing pass to every playlist entry in hls_info without mutating the input', () => {
		const original = {
			master_file: '/media/hls/uid/master.m3u8?v=1',
			'720_playlist': '/media/hls/uid/media-1/stream.m3u8?v=1',
			'480_playlist': '/media/hls/uid/media-2/stream.m3u8',
			empty_entry: '',
		};

		const result = applyViewingPassToHlsInfo(original, 'vp-xyz');

		expect(result).toEqual({
			master_file: '/media/hls/uid/master.m3u8?v=1&pass=vp-xyz',
			'720_playlist': '/media/hls/uid/media-1/stream.m3u8?v=1&pass=vp-xyz',
			'480_playlist': '/media/hls/uid/media-2/stream.m3u8?pass=vp-xyz',
			empty_entry: '',
		});
		expect(original.master_file).toBe('/media/hls/uid/master.m3u8?v=1');
	});

	it('posts to the viewing-pass endpoint with CSRF token and credentials, returning pass and viewingCode', async () => {
		document.cookie = 'csrftoken=csrf-abc; path=/';
		const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
			ok: true,
			json: async () => ({ pass: 'pass-tok', viewing_code: 'K7M3P9QX', expires_in: 900 }),
		});

		const result = await requestViewingPass('film-123', { accessToken: 'restricted-tok' });

		expect(fetchSpy).toHaveBeenCalledWith(
			'/api/v1/media/film-123/viewing-pass?token=restricted-tok',
			expect.objectContaining({
				method: 'POST',
				credentials: 'same-origin',
				headers: expect.objectContaining({
					'Content-Type': 'application/json',
					'X-CSRFToken': 'csrf-abc',
				}),
			})
		);
		expect(result).toEqual({
			pass: 'pass-tok',
			viewingCode: 'K7M3P9QX',
			expiresIn: 900,
		});
	});

	it('throws when the viewing-pass endpoint refuses the request', async () => {
		vi.spyOn(globalThis, 'fetch').mockResolvedValue({
			ok: false,
			status: 403,
			json: async () => ({ detail: 'Access denied.' }),
		});

		await expect(requestViewingPass('private-film')).rejects.toThrow('403');
	});
});
