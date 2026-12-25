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

	it('reads the latest playback position right before applying sources across quality-change branches and recovery', async () => {
		const makeEmitterPlayer = (initialTime) => {
			let nowTime = initialTime;
			const setTimeCalls = [];
			const listeners = new Map();
			const player = {
				trigger: vi.fn((name) => {
					(listeners.get(name) || []).forEach((fn) => fn());
				}),
				on: vi.fn((name, fn) => {
					const list = listeners.get(name) || [];
					list.push(fn);
					listeners.set(name, list);
				}),
				off: vi.fn((name, fn) => {
					listeners.set(
						name,
						(listeners.get(name) || []).filter((item) => item !== fn)
					);
				}),
				one: vi.fn(),
				play: vi.fn(),
				pause: vi.fn(),
				error: vi.fn(),
				paused: () => false,
				hasStarted: () => true,
				addClass: () => {},
				removeClass: () => {},
				currentSrc: () => '/media/hls/a/v1/master.m3u8?pass=vp-old',
				currentTime: vi.fn((value) => {
					if (undefined !== value) {
						setTimeCalls.push(value);
						nowTime = value;
						return value;
					}
					return nowTime;
				}),
				duration: () => 200,
				src: vi.fn(),
				techCall_: vi.fn(),
				playbackRate: () => {},
				isDisposed: () => false,
				tech_: {},
			};
			return { player, setNowTime: (t) => (nowTime = t), setTimeCalls };
		};

		// 1. Quality change success branch
		{
			let resolvePass;
			const pendingPass = new Promise((resolve) => (resolvePass = resolve));
			const { player, setNowTime, setTimeCalls } = makeEmitterPlayer(10);
			const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
				player,
				state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
				videoResolutions: { 720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old'] } },
				onRefreshViewingPass: vi.fn(() => pendingPass),
				resolutionChangeSeq: 0,
				player_: player,
			});
			plugin.changeVideoResolution();
			setNowTime(18.5);
			resolvePass('vp-fresh');
			await settle();
			expect(setTimeCalls).toEqual([18.5]);
		}

		// 2. Quality change empty-result branch
		{
			let resolvePass;
			const pendingPass = new Promise((resolve) => (resolvePass = resolve));
			const { player, setNowTime, setTimeCalls } = makeEmitterPlayer(20);
			const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
				player,
				state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
				videoResolutions: { 720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old'] } },
				onRefreshViewingPass: vi.fn(() => pendingPass),
				resolutionChangeSeq: 0,
				player_: player,
			});
			plugin.changeVideoResolution();
			setNowTime(27);
			resolvePass('');
			await settle();
			expect(setTimeCalls).toEqual([27]);
		}

		// 3. Quality change rejection branch
		{
			let rejectPass;
			const pendingPass = new Promise((_, reject) => (rejectPass = reject));
			const { player, setNowTime, setTimeCalls } = makeEmitterPlayer(30);
			const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
				player,
				state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
				videoResolutions: { 720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old'] } },
				onRefreshViewingPass: vi.fn(() => pendingPass),
				resolutionChangeSeq: 0,
				player_: player,
			});
			plugin.changeVideoResolution();
			setNowTime(35.25);
			rejectPass(new Error('timeout'));
			await settle();
			expect(setTimeCalls).toEqual([35.25]);
		}

		// 4. Recovery flow
		{
			let resolvePass;
			const pendingPass = new Promise((resolve) => (resolvePass = resolve));
			const { player, setNowTime, setTimeCalls } = makeEmitterPlayer(40);
			const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
				player,
				state: { theSelectedQuality: 'Auto', theSelectedPlaybackSpeed: 1 },
				videoResolutions: { Auto: { src: ['/media/hls/a/v1/master.m3u8?pass=vp-old'] } },
				onRefreshViewingPass: vi.fn(() => pendingPass),
				viewingPassExpiresIn: 60,
				lastHlsActivityAt: Date.now() - 65_000,
				isChangingResolution: false,
				isRecoveringViewingPass: false,
				lastPassRecoveryAt: 0,
				resolutionChangeSeq: 0,
				player_: player,
			});
			plugin.onPlayAttempt();
			setNowTime(48);
			resolvePass('vp-recovered');
			await settle();
			expect(setTimeCalls).toEqual([48]);
		}
	});

	it('ignores a stale recovery rejection after a newer quality change supersedes it', async () => {
		let rejectRecovery;
		const pause = vi.fn();
		const techCall_ = vi.fn();
		const src = vi.fn();
		const player = {
			trigger: vi.fn(),
			on: vi.fn(),
			off: vi.fn(),
			one: vi.fn(),
			error: vi.fn(),
			pause,
			paused: () => false,
			hasStarted: () => true,
			addClass: () => {},
			currentSrc: () => '/media/hls/a/v1/master.m3u8?pass=vp-old',
			currentTime: () => 50,
			duration: () => 120,
			src,
			techCall_,
			playbackRate: () => {},
			isDisposed: () => false,
		};
		const onRefreshViewingPass = vi
			.fn()
			.mockImplementationOnce(() => new Promise((_, reject) => (rejectRecovery = reject)))
			.mockResolvedValueOnce('vp-quality');
		const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
			player,
			state: { theSelectedQuality: 'Auto', theSelectedPlaybackSpeed: 1 },
			videoResolutions: {
				Auto: { src: ['/media/hls/a/v1/master.m3u8?pass=vp-old'] },
				720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old'] },
			},
			onRefreshViewingPass,
			isChangingResolution: false,
			isRecoveringViewingPass: false,
			lastPassRecoveryAt: 0,
			resolutionChangeSeq: 0,
			player_: player,
		});

		plugin.onError();
		plugin.state.theSelectedQuality = '720';
		plugin.changeVideoResolution();
		await settle();

		pause.mockClear();
		techCall_.mockClear();
		rejectRecovery(new Error('stale recovery failed'));
		await settle();

		expect(pause).not.toHaveBeenCalled();
		expect(techCall_).not.toHaveBeenCalled();
		expect(src).toHaveBeenCalledWith([{ src: '/media/hls/a/v1/media-1/stream.m3u8?pass=vp-quality' }]);
	});

	it('preserves user pause intent during pending quality-change and recovery requests', async () => {
		const createInteractivePlayer = (initiallyPaused) => {
			let isPaused = initiallyPaused;
			const listeners = new Map();
			const player = {
				trigger: vi.fn((name) => {
					if ('pause' === name) isPaused = true;
					if ('play' === name) isPaused = false;
					(listeners.get(name) || []).forEach((fn) => fn());
				}),
				on: vi.fn((name, fn) => {
					const list = listeners.get(name) || [];
					list.push(fn);
					listeners.set(name, list);
				}),
				off: vi.fn((name, fn) => {
					listeners.set(
						name,
						(listeners.get(name) || []).filter((item) => item !== fn)
					);
				}),
				one: vi.fn(),
				play: vi.fn(() => Promise.resolve()),
				pause: vi.fn(),
				error: vi.fn(),
				paused: () => isPaused,
				hasStarted: () => true,
				addClass: () => {},
				removeClass: () => {},
				currentSrc: () => '/media/hls/a/v1/master.m3u8?pass=vp-old',
				currentTime: () => 25,
				duration: () => 120,
				src: vi.fn(),
				techCall_: vi.fn(),
				playbackRate: () => {},
				isDisposed: () => false,
				tech_: {},
			};
			return player;
		};

		// Quality change started while playing, user pauses while refresh is pending -> onVideoDataLoad pauses.
		{
			let resolvePass;
			const pendingPass = new Promise((resolve) => (resolvePass = resolve));
			const player = createInteractivePlayer(false);
			const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
				player,
				state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
				videoResolutions: { 720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old'] } },
				onRefreshViewingPass: vi.fn(() => pendingPass),
				onBandwidthUpdate: null,
				onHlsRetryPlaylist: null,
				changeVideoSubtitle: () => {},
				updateVideoElementPosition: () => {},
				resolutionChangeSeq: 0,
				player_: player,
			});

			plugin.changeVideoResolution();
			player.trigger('pause');
			resolvePass('vp-fresh');
			await settle();
			plugin.onVideoDataLoad();

			expect(player.play).not.toHaveBeenCalled();
			expect(player.pause).toHaveBeenCalledTimes(1);
		}

		// Recovery started on resume, user pauses while refresh is pending -> onVideoDataLoad does not play.
		{
			let resolvePass;
			const pendingPass = new Promise((resolve) => (resolvePass = resolve));
			const player = createInteractivePlayer(false);
			const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
				player,
				state: { theSelectedQuality: 'Auto', theSelectedPlaybackSpeed: 1 },
				videoResolutions: { Auto: { src: ['/media/hls/a/v1/master.m3u8?pass=vp-old'] } },
				onRefreshViewingPass: vi.fn(() => pendingPass),
				viewingPassExpiresIn: 60,
				lastHlsActivityAt: Date.now() - 65_000,
				isChangingResolution: false,
				isRecoveringViewingPass: false,
				lastPassRecoveryAt: 0,
				onBandwidthUpdate: null,
				onHlsRetryPlaylist: null,
				changeVideoSubtitle: () => {},
				updateVideoElementPosition: () => {},
				resolutionChangeSeq: 0,
				player_: player,
			});

			plugin.onPlayAttempt();
			player.trigger('pause');
			resolvePass('vp-recovered');
			await settle();
			plugin.onVideoDataLoad();

			expect(player.play).not.toHaveBeenCalled();
			expect(player.pause).toHaveBeenCalledTimes(1);
		}
	});

	it('does not let the previous source loadeddata consume restoration while a quality pass refresh is pending', async () => {
		let resolvePass;
		const pendingPass = new Promise((resolve) => (resolvePass = resolve));
		const events = [];
		const handlers = {};
		const player = {
			trigger: vi.fn((name) => events.push(name)),
			on: vi.fn(),
			off: vi.fn(),
			one: vi.fn((name, callback) => {
				handlers[name] = callback;
			}),
			play: vi.fn(() => {
				events.push('play()');
				return Promise.resolve();
			}),
			pause: vi.fn(() => events.push('pause()')),
			paused: () => false,
			hasStarted: () => true,
			addClass: vi.fn(),
			removeClass: vi.fn(),
			currentTime: () => 45,
			duration: () => 120,
			src: vi.fn(() => events.push('src()')),
			techCall_: vi.fn(),
			playbackRate: () => {},
			isDisposed: () => false,
			tech_: {},
		};
		const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
			player,
			state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
			videoResolutions: { 720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old'] } },
			onRefreshViewingPass: vi.fn(() => pendingPass),
			onBandwidthUpdate: null,
			onHlsRetryPlaylist: null,
			changeVideoSubtitle: vi.fn(),
			updateVideoElementPosition: () => {},
			isChangingResolution: false,
			pendingQualityChange: null,
			resolutionChangeSeq: 0,
			player_: player,
		});

		plugin.changeVideoResolution();
		// Before pass resolves, source switch is not armed yet and previous loadeddata must not consume it.
		expect(events).toEqual([]);
		plugin.onVideoDataLoad();
		expect(events).toEqual([]);
		expect(plugin.changeVideoSubtitle).not.toHaveBeenCalled();

		// Once pass resolves, sourceswitchstart fires right before src(), and the new loadeddata restores playback.
		resolvePass('vp-fresh');
		await settle();
		expect(events).toEqual(['sourceswitchstart', 'src()']);

		plugin.onVideoDataLoad();
		handlers.seeked();
		await settle();
		expect(events).toEqual(['sourceswitchstart', 'src()', 'play()', 'sourceswitchend']);
		expect(plugin.changeVideoSubtitle).toHaveBeenCalledTimes(1);
	});

	it('loads the pending requested quality when error recovery supersedes a pending quality change', async () => {
		let resolveQualityPass;
		const pendingQualityPass = new Promise((resolve) => (resolveQualityPass = resolve));
		let resolveRecoveryPass;
		const pendingRecoveryPass = new Promise((resolve) => (resolveRecoveryPass = resolve));
		const src = vi.fn();
		const error = vi.fn();
		const player = {
			trigger: vi.fn(),
			on: vi.fn(),
			off: vi.fn(),
			one: vi.fn(),
			error,
			play: vi.fn(() => Promise.resolve()),
			pause: vi.fn(),
			paused: () => false,
			hasStarted: () => true,
			addClass: vi.fn(),
			removeClass: vi.fn(),
			currentSrc: () => '/media/hls/a/v1/master.m3u8?pass=vp-old',
			currentTime: () => 60,
			duration: () => 180,
			src,
			techCall_: vi.fn(),
			playbackRate: () => {},
			isDisposed: () => false,
			tech_: {},
		};
		const onRefreshViewingPass = vi
			.fn()
			.mockImplementationOnce(() => pendingQualityPass)
			.mockImplementationOnce(() => pendingRecoveryPass);
		const plugin = Object.assign(Object.create(MediaCmsVjsPlugin.prototype), {
			player,
			state: { theSelectedQuality: '720', theSelectedPlaybackSpeed: 1 },
			videoResolutions: {
				Auto: { src: ['/media/hls/a/v1/master.m3u8?pass=vp-old'] },
				720: { src: ['/media/hls/a/v1/media-1/stream.m3u8?pass=vp-old'] },
			},
			onRefreshViewingPass,
			isChangingResolution: false,
			pendingQualityChange: null,
			isRecoveringViewingPass: false,
			activeRecoverySeq: 0,
			lastPassRecoveryAt: 0,
			resolutionChangeSeq: 0,
			player_: player,
		});

		// Start switching to 720p, then old source errors before quality pass resolves.
		plugin.changeVideoResolution();
		plugin.onError();
		resolveRecoveryPass('vp-recovered');
		await settle();

		expect(error).toHaveBeenCalledWith(null);
		expect(src).toHaveBeenCalledTimes(1);
		expect(src).toHaveBeenCalledWith([{ src: '/media/hls/a/v1/media-1/stream.m3u8?pass=vp-recovered' }]);

		// Late settlement of the superseded quality-change request does nothing.
		resolveQualityPass('vp-stale-quality');
		await settle();
		expect(src).toHaveBeenCalledTimes(1);
	});
});
