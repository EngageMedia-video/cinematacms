import videojs from 'video.js';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@mediacms/vjs-plugin-font-icons/dist/css/mediacms-vjs-icons.css', () => ({}));
vi.stubGlobal('videojs', videojs);

const { MediaCmsVjsPlugin } = await import('../../../packages/vjs-plugin/src/MediaCmsVjsPlugin.js');

const settle = () => new Promise((resolve) => setTimeout(resolve));

function changingPlugin({ playing, play }) {
	const events = [];
	const handlers = {};
	const player = {
		trigger: (name) => events.push(name),
		one: (name, callback) => {
			handlers[name] = callback;
		},
		play: vi.fn(() => {
			events.push('play()');
			return play;
		}),
		pause: vi.fn(() => events.push('pause()')),
		paused: () => !playing,
		hasStarted: () => true,
		addClass: () => {},
		removeClass: () => {},
		currentTime: () => 30,
		duration: () => 100,
		src: () => {},
		techCall_: () => {},
		playbackRate: () => {},
		tech_: {},
	};
	const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
		player,
		state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
		videoResolutions: { 720: { src: ['/720.m3u8'] } },
		onBandwidthUpdate: null,
		onHlsRetryPlaylist: null,
		changeVideoSubtitle: () => {},
		player_: player,
	});
	plugin.changeVideoResolution();
	// video.js restores the saved position on `canplay`, which can come after the resume.
	const restorePosition = async () => {
		events.push('seeked');
		handlers.seeked();
		await settle();
	};
	return { plugin, events, handlers, restorePosition };
}

describe('quality change source reload', () => {
	it('ends the source switch only after a playing video has resumed at its restored position', async () => {
		let resume;
		const { plugin, events, restorePosition } = changingPlugin({
			playing: true,
			play: new Promise((resolve) => (resume = resolve)),
		});
		plugin.onVideoDataLoad();
		resume();
		await settle();
		expect(events).toEqual(['sourceswitchstart', 'play()']);
		await restorePosition();
		expect(events).toEqual(['sourceswitchstart', 'play()', 'seeked', 'sourceswitchend']);
	});

	it('ends the source switch after a paused video has reloaded at its restored position', async () => {
		const { plugin, events, restorePosition } = changingPlugin({ playing: false });
		plugin.onVideoDataLoad();
		await settle();
		expect(events).toEqual(['sourceswitchstart', 'pause()']);
		await restorePosition();
		expect(events).toEqual(['sourceswitchstart', 'pause()', 'seeked', 'sourceswitchend']);
	});

	it('ends the source switch on playing when the player returns no play promise', async () => {
		const { plugin, events, handlers, restorePosition } = changingPlugin({ playing: true, play: undefined });
		plugin.onVideoDataLoad();
		await restorePosition();
		expect(events).not.toContain('sourceswitchend');
		handlers.playing();
		await settle();
		expect(events.at(-1)).toBe('sourceswitchend');
	});

	it('requests a fresh viewing pass and updates all HLS resolution URLs on switch', async () => {
		const src = vi.fn();
		const player = {
			trigger: vi.fn(),
			one: vi.fn(),
			play: vi.fn(),
			pause: vi.fn(),
			paused: () => true,
			hasStarted: () => true,
			addClass: () => {},
			removeClass: () => {},
			currentTime: () => 30,
			duration: () => 100,
			src,
			techCall_: vi.fn(),
			playbackRate: () => {},
			isDisposed: () => false,
			tech_: {},
		};
		const onRefreshViewingPass = vi.fn().mockResolvedValue('vp-new');
		const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
			player,
			state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
			videoResolutions: {
				Auto: { src: ['/media/hls/a/v1/master.m3u8?v=1&pass=vp-old'] },
				720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?v=1&pass=vp-old'] },
				480: { src: ['/media/hls/a/v1/media-2/stream.m3u8?v=1&pass=vp-old'] },
			},
			onRefreshViewingPass,
			resolutionChangeSeq: 0,
			player_: player,
		});

		plugin.changeVideoResolution();
		expect(onRefreshViewingPass).not.toHaveBeenCalled();
		await settle();

		expect(onRefreshViewingPass).toHaveBeenCalledTimes(1);
		expect(plugin.videoResolutions.Auto.src).toEqual(['/media/hls/a/v1/master.m3u8?v=1&pass=vp-new']);
		expect(plugin.videoResolutions['720'].src).toEqual(['/media/hls/a/v1/media-1/stream.m3u8?v=1&pass=vp-new']);
		expect(plugin.videoResolutions['480'].src).toEqual(['/media/hls/a/v1/media-2/stream.m3u8?v=1&pass=vp-new']);
		expect(src).toHaveBeenCalledWith([{ src: '/media/hls/a/v1/media-1/stream.m3u8?v=1&pass=vp-new' }]);
	});

	it('ignores a superseded async viewing pass refresh and skips refresh for MP4 sources', async () => {
		let resolveFirst;
		const src = vi.fn();
		const player = {
			trigger: vi.fn(),
			one: vi.fn(),
			paused: () => true,
			hasStarted: () => true,
			addClass: () => {},
			currentTime: () => 12,
			duration: () => 100,
			src,
			techCall_: vi.fn(),
			playbackRate: () => {},
			isDisposed: () => false,
		};
		const onRefreshViewingPass = vi
			.fn()
			.mockImplementationOnce(() => new Promise((resolve) => (resolveFirst = resolve)))
			.mockResolvedValueOnce('vp-second');
		const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
			player,
			state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
			videoResolutions: {
				720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old'] },
				480: { src: ['/media/hls/a/v1/media-2/stream.m3u8?pass=vp-old'] },
				mp4: { src: ['/media/encoded/a-720.mp4'] },
			},
			onRefreshViewingPass,
			resolutionChangeSeq: 0,
			player_: player,
		});

		plugin.changeVideoResolution();
		plugin.state.theSelectedQuality = '480';
		plugin.changeVideoResolution();
		await settle();
		resolveFirst('vp-stale');
		await settle();

		expect(src).toHaveBeenCalledTimes(1);
		expect(src).toHaveBeenCalledWith([{ src: '/media/hls/a/v1/media-2/stream.m3u8?pass=vp-second' }]);

		src.mockClear();
		onRefreshViewingPass.mockClear();
		plugin.state.theSelectedQuality = 'mp4';
		plugin.changeVideoResolution();

		expect(onRefreshViewingPass).not.toHaveBeenCalled();
		expect(src).toHaveBeenCalledWith([{ src: '/media/encoded/a-720.mp4' }]);
	});

	it('falls back to existing sources when viewing pass refresh fails', async () => {
		const src = vi.fn();
		const player = {
			trigger: vi.fn(),
			one: vi.fn(),
			paused: () => true,
			hasStarted: () => true,
			addClass: () => {},
			currentTime: () => 5,
			duration: () => 100,
			src,
			techCall_: vi.fn(),
			playbackRate: () => {},
			isDisposed: () => false,
		};
		const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
			player,
			state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
			videoResolutions: {
				720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old'] },
			},
			onRefreshViewingPass: vi.fn().mockRejectedValue(new Error('network error')),
			resolutionChangeSeq: 0,
			player_: player,
		});

		plugin.changeVideoResolution();
		await settle();

		expect(src).toHaveBeenCalledWith([{ src: '/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old' }]);
	});

	it('refreshes an expired viewing pass when playback resumes and updates all HLS URLs', async () => {
		const src = vi.fn();
		const player = {
			trigger: vi.fn(),
			one: vi.fn(),
			paused: () => false,
			hasStarted: () => true,
			addClass: () => {},
			currentSrc: () => '/media/hls/a/v1/master.m3u8?v=1&pass=vp-expired',
			currentTime: () => 42,
			duration: () => 120,
			src,
			techCall_: vi.fn(),
			playbackRate: () => {},
			isDisposed: () => false,
		};
		const onRefreshViewingPass = vi.fn().mockResolvedValue('vp-resumed');
		const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
			player,
			state: { theSelectedQuality: 'Auto', theSelectedPlaybackSpeed: 1 },
			videoResolutions: {
				Auto: { src: ['/media/hls/a/v1/master.m3u8?v=1&pass=vp-expired'] },
				720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?v=1&pass=vp-expired'] },
			},
			onRefreshViewingPass,
			viewingPassExpiresIn: 60,
			lastHlsActivityAt: Date.now() - 65_000,
			isChangingResolution: false,
			isRecoveringViewingPass: false,
			lastPassRecoveryAt: 0,
			resolutionChangeSeq: 0,
			player_: player,
		});

		plugin.onPlayAttempt();
		await settle();

		expect(onRefreshViewingPass).toHaveBeenCalledTimes(1);
		expect(plugin.videoResolutions.Auto.src).toEqual(['/media/hls/a/v1/master.m3u8?v=1&pass=vp-resumed']);
		expect(plugin.videoResolutions['720'].src).toEqual(['/media/hls/a/v1/media-1/stream.m3u8?v=1&pass=vp-resumed']);
		expect(src).toHaveBeenCalledWith([{ src: '/media/hls/a/v1/master.m3u8?v=1&pass=vp-resumed' }]);
	});

	it('recovers from an HLS playback error with a fresh viewing pass and respects cooldown', async () => {
		const src = vi.fn();
		const error = vi.fn();
		const pause = vi.fn();
		const techCall_ = vi.fn();
		const player = {
			trigger: vi.fn(),
			one: vi.fn(),
			error,
			pause,
			paused: () => false,
			hasStarted: () => true,
			addClass: () => {},
			currentSrc: () => '/media/hls/a/v1/master.m3u8?pass=vp-expired',
			currentTime: () => 55,
			duration: () => 120,
			src,
			techCall_,
			playbackRate: () => {},
			isDisposed: () => false,
		};
		const onRefreshViewingPass = vi.fn().mockResolvedValue('vp-recovered');
		const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
			player,
			state: { theSelectedQuality: 'Auto', theSelectedPlaybackSpeed: 1 },
			videoResolutions: {
				Auto: { src: ['/media/hls/a/v1/master.m3u8?pass=vp-expired'] },
				720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-expired'] },
			},
			onRefreshViewingPass,
			viewingPassExpiresIn: 900,
			lastHlsActivityAt: Date.now(),
			isChangingResolution: false,
			isRecoveringViewingPass: false,
			lastPassRecoveryAt: 0,
			resolutionChangeSeq: 0,
			player_: player,
		});

		plugin.onError();
		await settle();

		expect(onRefreshViewingPass).toHaveBeenCalledTimes(1);
		expect(error).toHaveBeenCalledWith(null);
		expect(plugin.videoResolutions['720'].src).toEqual(['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-recovered']);
		expect(src).toHaveBeenCalledWith([{ src: '/media/hls/a/v1/master.m3u8?pass=vp-recovered' }]);

		// Immediate second error within cooldown falls back to normal error handling instead of looping.
		plugin.onError();
		expect(onRefreshViewingPass).toHaveBeenCalledTimes(1);
		expect(pause).toHaveBeenCalledTimes(1);
	});
});
