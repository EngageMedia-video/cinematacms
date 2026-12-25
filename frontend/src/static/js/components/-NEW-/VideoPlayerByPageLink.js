import React, { useState, useEffect, useContext, useRef } from 'react';

import ApiUrlContext from '../../contexts/ApiUrlContext';
import SiteContext from '../../contexts/SiteContext';

import PropTypes from 'prop-types';

import UrlParse from 'url-parse';

import PageStore from '../../pages/_PageStore.js';

import { getRequest, postRequest } from '../../functions';

import { formatInnerLink, formatMediaLink } from '../../functions/formatInnerLink';
import {
	applyViewingPassToHlsInfo,
	hasHlsInfo,
	requestViewingPass,
} from '../../../../features/shared/utils/viewingPass';

import {
	orderedSupportedVideoFormats,
	videoAvailableCodecsAndResolutions,
	extractDefaultVideoResolution,
} from '../MediaViewer/VideoViewer/functions';

import BrowserCache from '../../classes/BrowserCache.js';

import { VideoPlayer } from './VideoPlayer.js';

export function VideoPlayerByPageLink(props) {
	const apiUrl = useContext(ApiUrlContext);
	const site = useContext(SiteContext);

	const [errorType, setErrorType] = useState(null);
	const [errorMessage, setErrorMessage] = useState(null);
	const [videoPoster, setVideoPoster] = useState(null);
	const [videoSources, setVideoSources] = useState([]);
	const [videoResolutions, setVideoResolutions] = useState({});
	const [subtitlesInfo, setSubtitlesInfo] = useState([]);
	const [previewSprite, setPreviewSprite] = useState({});
	const [analyticsMedia, setAnalyticsMedia] = useState(null);
	const [loading, setLoading] = useState(false);
	const [passFailed, setPassFailed] = useState(false);
	const [retryCount, setRetryCount] = useState(0);
	const [viewingPassExpiresIn, setViewingPassExpiresIn] = useState(null);
	const mountedRef = useRef(true);
	const activeVideoIdRef = useRef(null);

	useEffect(() => {
		mountedRef.current = true;
		return () => {
			mountedRef.current = false;
		};
	}, []);

	// Keep cache data "fresh" for one day.
	const browserCache = new BrowserCache(site.id, 86400);

	const playerStates = {
		videoQuality: browserCache.get('video-quality'),
	};

	playerStates.videoQuality = null !== playerStates.videoQuality ? playerStates.videoQuality : 'Auto';

	let apiRequestUrl = null;

	let data = null;
	let videoId = null;
	let restrictedToken = null;

	let urlParams = (function () {
		let ret = new UrlParse(props.pageLink).query;
		if (!ret) {
			ret = [];
		} else {
			ret = ret.substring(1);
			ret.split('&');
			ret = ret.length ? ret.split('=') : [];
		}
		return ret;
	})();

	if (urlParams.length) {
		let i = 0;
		while (i < urlParams.length) {
			if ('m' === urlParams[i]) {
				// @note: "m" is paramater name for media's id/token.
				videoId = urlParams[i + 1];
			} else if ('token' === urlParams[i]) {
				// @note: "token" is the restricted-media access token.
				restrictedToken = urlParams[i + 1];
			}
			i += 2;
		}
	}

	if (null !== videoId) {
		apiRequestUrl = apiUrl.media + '/' + videoId;
		if (null !== restrictedToken) {
			apiRequestUrl += '?token=' + encodeURIComponent(restrictedToken);
		}
	}
	activeVideoIdRef.current = videoId;

	useEffect(() => {
		let cancelled = false;
		const fetchData = async () => {
			setPassFailed(false);
			const data = await fetch(apiRequestUrl)
				.then((response) => {
					if (!response.ok) {
						throw new Error(`Failed to load media metadata (${response.status})`);
					}
					return response.json();
				})
				.then(async (data) => {
					if (cancelled) return data;
					setLoading(true);

					let srcUrl, k;
					let hlsInfo = data.hls_info;
					let didPassFail = false;
					let nextPassExpiresIn = null;

					if (hasHlsInfo(hlsInfo) && videoId) {
						const passAccessToken =
							typeof MediaCMS !== 'undefined' && MediaCMS.access_token
								? MediaCMS.access_token
								: restrictedToken;
						try {
							const viewingPass = await requestViewingPass(videoId, { accessToken: passAccessToken });
							hlsInfo = applyViewingPassToHlsInfo(hlsInfo, viewingPass.pass);
							nextPassExpiresIn = viewingPass.expiresIn ?? null;
						} catch {
							// Drop unauthenticated HLS from both initial sources and quality options.
							hlsInfo = {};
							didPassFail = true;
						}
					}

					if (cancelled) return data;

					const videoSources = [];
					let videoPoster = null;
					let videoInfo = videoAvailableCodecsAndResolutions(data.encodings_info, hlsInfo);

					let errorType = null;
					let errorMessage = null;

					if ('string' === typeof data.poster_url) {
						videoPoster = formatInnerLink(data.poster_url, site.url);
					} else if ('string' === typeof data.thumbnail_url) {
						videoPoster = formatInnerLink(data.thumbnail_url, site.url);
					}

					const resolutionsKeys = Object.keys(videoInfo);

					if (!resolutionsKeys.length) {
						videoInfo = null;
					} else {
						const supportedFormats = orderedSupportedVideoFormats();

						let defaultResolution = playerStates.videoQuality;

						if (
							null === defaultResolution ||
							('Auto' === defaultResolution && void 0 === videoInfo['Auto'])
						) {
							defaultResolution = 720; // Default resolution.
						}

						let defaultVideoResolution = extractDefaultVideoResolution(defaultResolution, videoInfo);

						if ('Auto' === defaultResolution && void 0 !== videoInfo['Auto']) {
							const accessToken =
								typeof MediaCMS !== 'undefined' && MediaCMS.access_token
									? MediaCMS.access_token
									: restrictedToken;
							const srcUrl = formatMediaLink(videoInfo['Auto'].url[0], site.url, accessToken);
							videoSources.push({ src: srcUrl });
						}

						k = 0;
						while (k < videoInfo[defaultVideoResolution].format.length) {
							if ('hls' === videoInfo[defaultVideoResolution].format[k]) {
								const accessToken =
									typeof MediaCMS !== 'undefined' && MediaCMS.access_token
										? MediaCMS.access_token
										: restrictedToken;
								const srcUrl = formatMediaLink(
									videoInfo[defaultVideoResolution].url[k],
									site.url,
									accessToken
								);
								videoSources.push({ src: srcUrl });
								break;
							}
							k += 1;
						}

						for (k in data.encodings_info[defaultVideoResolution]) {
							if (data.encodings_info[defaultVideoResolution].hasOwnProperty(k)) {
								if (supportedFormats.support[k]) {
									srcUrl = data.encodings_info[defaultVideoResolution][k].url;

									if (!!srcUrl) {
										// @note: In some cases, url value is 'null'.

										// Get access token for restricted media if available
										const accessToken =
											typeof MediaCMS !== 'undefined' && MediaCMS.access_token
												? MediaCMS.access_token
												: restrictedToken;
										srcUrl = formatMediaLink(srcUrl, site.url, accessToken);

										videoSources.push({
											src: srcUrl,
											encodings_status: data.encodings_info[defaultVideoResolution][k].status,
										});
									}
								}
							}
						}
					}

					if (1 === videoSources.length && 'running' === videoSources[0].encodings_status) {
						errorType = 'encodingRunning';
						errorMessage = 'Media encoding is currently running. Try again in few minutes.';
					}

					if (null !== errorType) {
						switch (errorType) {
							case 'encodingRunning':
							case 'encodingPending':
							case 'encodingFailed':
								break;
							default:
								console.warn('VIDEO DEBUG:', "Video files don't exist");
						}
					}

					setErrorType(errorType);
					setErrorMessage(errorMessage);
					setPassFailed(didPassFail && 0 === videoSources.length);
					setViewingPassExpiresIn(nextPassExpiresIn);
					setVideoPoster(videoPoster);
					setVideoSources(videoSources);
					setVideoResolutions(videoInfo);
					setSubtitlesInfo(data.subtitles_info);
					setPreviewSprite(
						!!data.sprites_url
							? {
									url: formatInnerLink(data.sprites_url, site.url),
									// seconds-per-tile must match the interval the backend used to build
									// THIS sheet. Long videos use a widened interval (see files/sprites.py),
									// exposed as sprite_num_secs; fall back to 10 for legacy rows.
									frame: { width: 160, height: 90, seconds: data.sprite_num_secs || 10 },
								}
							: null
					);
					setAnalyticsMedia(
						data.uid
							? {
									id: data.uid,
									type: data.media_type,
									context: 'hero',
									revision: data.analytics_revision,
									measurement_token: data.hero_measurement_token,
									state: data.state,
									title: data.title,
								}
							: null
					);

					const featuredItemDescrContent = document.querySelector(
						'.feat-first-item .item .item-description > div'
					);

					if (featuredItemDescrContent) {
						featuredItemDescrContent.textContent = data.summary;
					}

					setLoading(false);
				})
				.catch(() => {
					if (cancelled) return;
					setLoading(false);
					setPassFailed(true);
				});
			return data;
		};

		fetchData();
		return () => {
			cancelled = true;
		};
	}, [retryCount]);

	if (loading) {
		return null;
	}

	return videoSources.length ? (
		<div className="video-player">
			<VideoPlayer
				siteId={site.id}
				siteUrl={site.url}
				info={videoResolutions}
				analyticsMedia={analyticsMedia}
				sources={videoSources}
				poster={videoPoster}
				previewSprite={previewSprite}
				subtitlesInfo={subtitlesInfo}
				enableAutoplay={false}
				inEmbed={false}
				hasTheaterMode={false}
				hasNextLink={false}
				hasPreviousLink={false}
				errorMessage={errorMessage}
				viewingPassExpiresIn={viewingPassExpiresIn}
				onRefreshViewingPass={
					videoId
						? async () => {
								const requestedVideoId = videoId;
								const accessToken =
									typeof MediaCMS !== 'undefined' && MediaCMS.access_token
										? MediaCMS.access_token
										: restrictedToken;
								const viewingPass = await requestViewingPass(requestedVideoId, { accessToken });
								if (!mountedRef.current || activeVideoIdRef.current !== requestedVideoId) {
									return null;
								}
								setViewingPassExpiresIn(viewingPass.expiresIn ?? null);
								return viewingPass.pass;
							}
						: undefined
				}
			/>
		</div>
	) : passFailed ? (
		<div className="video-player">
			<div className="error-container">
				<div className="error-container-inner">
					<span className="icon-wrap">
						<i className="material-icons">error_outline</i>
					</span>
					<span className="msg-wrap">Unable to start video playback.</span>
					<button type="button" onClick={() => setRetryCount((count) => count + 1)}>
						Retry
					</button>
				</div>
			</div>
		</div>
	) : null;
}

VideoPlayerByPageLink.propTypes = {
	pageLink: PropTypes.string.isRequired,
};
