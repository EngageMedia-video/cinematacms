import React from 'react';
import EventEmitter from 'events';
import { exportStore, getRequest, postRequest, putRequest, deleteRequest, getCSRFToken } from '../../functions';
import axios from 'axios';

import { config as mediacmsConfig } from '../../mediacms/config.js';

/*import * as MediaCMSLib from '../../../../../lib/dist/mediacms-frontend-lib.js';

const MediaCMSModels = MediaCMSLib.core.entities;*/

import UrlParse from 'url-parse';
import { formatInnerLink } from '../../functions/formatInnerLink';

import PageStore from '../_PageStore.js';

function mediaTokenFromPlaylistItem(item) {
	if (!item) {
		return null;
	}

	if (item.friendly_token) {
		return item.friendly_token;
	}

	if ('string' !== typeof item.url) {
		return null;
	}

	try {
		const url = new URL(item.url, window.location.origin);
		return url.searchParams.get('m');
	} catch {
		const arr = item.url.split('m=');
		return 2 === arr.length ? arr[1].split('&')[0] : null;
	}
}

function extractPlaylistId() {
	let playlistId = null;

	const getParamsString = window.location.search;

	if ('' !== getParamsString) {
		let tmp = getParamsString.split('?');

		if (2 === tmp.length) {
			tmp = tmp[1].split('&');

			let x;

			let i = 0;
			while (i < tmp.length) {
				x = tmp[i].split('=');

				if ('pl' === x[0]) {
					if (2 === x.length) {
						playlistId = x[1];
					}

					break;
				}

				i += 1;
			}
		}
	}

	return playlistId;
}

// Category-specific fields accepted by CommunityImpactSerializer.
const COMMUNITY_IMPACT_DETAIL_FIELDS = [
	'year',
	'is_online',
	'city',
	'country',
	'organiser',
	'organiser_private',
	'creator',
	'term',
	'publication',
	'medium',
	'award_result',
];

function firstCommunityImpactErrorMessage(value) {
	if (Array.isArray(value)) {
		return value.length ? firstCommunityImpactErrorMessage(value[0]) : '';
	}

	if (value && 'object' === typeof value) {
		const firstKey = Object.keys(value)[0];
		return firstKey ? firstCommunityImpactErrorMessage(value[firstKey]) : '';
	}

	return 'string' === typeof value ? value : '';
}

function normalizeCommunityImpactSubmitError(error) {
	const data = error && error.response ? error.response.data : null;
	const fallback = 'Unable to submit film impact entry.';

	if (!data) {
		return { field: null, message: fallback };
	}

	if (data.url) {
		return { field: 'url', message: firstCommunityImpactErrorMessage(data.url) || fallback };
	}

	if (data.detail) {
		return { field: null, message: firstCommunityImpactErrorMessage(data.detail) || fallback };
	}

	const firstField = Object.keys(data)[0];
	if (firstField) {
		return { field: firstField, message: firstCommunityImpactErrorMessage(data[firstField]) || fallback };
	}

	return { field: null, message: fallback };
}

const MediaPageStoreData = {};

function initialMediaState() {
	return {
		likedMedia: false,
		dislikedMedia: false,
		// Track likes performed in this page session so the
		// getter can apply an optimistic +1 only for fresh actions
		// (not for prior actions already counted in data.likes).
		likedInSession: false,
		reportedByViewer: false,
		reportPending: false,
		while: {
			deleteMedia: false,
			submitCommunityImpact: false,
		},
	};
}

class MediaPageStore extends EventEmitter {
	constructor() {
		super();

		this.mediacms_config = mediacmsConfig(window.MediaCMS);

		this._MEDIA = null;

		this.pagePlaylistId = null;
		this.pagePlaylistData = null;

		MediaPageStoreData[
			Object.defineProperty(this, 'id', {
				value: 'MediaPageStoreData_' + Object.keys(MediaPageStoreData).length,
			}).id
		] = initialMediaState();

		this.removeMediaResponse = this.removeMediaResponse.bind(this);
		this.removeMediaFail = this.removeMediaFail.bind(this);

		this.submitCommunityImpactFail = this.submitCommunityImpactFail.bind(this);
		this.submitCommunityImpactResponse = this.submitCommunityImpactResponse.bind(this);
	}

	loadData() {
		if (!MediaPageStoreData[this.id].mediaId) {
			let urlParams = (function () {
				let ret = new UrlParse(window.location.href).query;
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
						MediaPageStoreData[this.id].mediaId = urlParams[i + 1];
					}
					i += 2;
				}
			}
		}

		if (!MediaPageStoreData[this.id].mediaId) {
			console.warn('Invalid media id:', MediaPageStoreData[this.id].mediaId);
			return false;
		}

		// access_token is set on media.html/embed.html Django template
		let token = null;
		if (MediaCMS.access_token) {
			token = MediaCMS.access_token;
		}

		if (MediaCMS.media_restricted && !token) {
			this.emit('media_needs_password');
			return;
		}

		this.mediaAPIUrl = this.mediacms_config.api.media + '/' + MediaPageStoreData[this.id].mediaId;
		this.communityImpactAPIUrl = this.mediaAPIUrl + '/community-impacts';
		if (token) {
			this.mediaAPIUrl += '?token=' + encodeURIComponent(token);
		}

		this.dataResponse = this.dataResponse.bind(this);
		this.dataErrorResponse = this.dataErrorResponse.bind(this);
		getRequest(this.mediaAPIUrl, !1, this.dataResponse, this.dataErrorResponse);
	}

	// Fetch first, so an item this page cannot play in place keeps the normal
	// navigation: private media is never measured by the media page.
	switchMedia(friendlyToken, url, onFallback) {
		const fallback = () => onFallback?.();

		getRequest(
			this.mediacms_config.api.media + '/' + friendlyToken,
			!1,
			(response) => {
				if (!response?.data || 'private' === response.data.state) {
					fallback();
					return;
				}

				this.applySwitchedMedia(friendlyToken, url, response.data);
			},
			fallback
		);
	}

	// Replaces what the server rendered for the previous item. The page then
	// remounts and runs the normal media load for the new item.
	applySwitchedMedia(friendlyToken, url, data) {
		const previousTitle = MediaPageStoreData[this.id].data?.title;
		const canManage = true === data.user_can_manage_media;

		// The API builds absolute links, possibly with another scheme behind a proxy.
		const target = new URL(url, window.location.href);
		window.history.pushState(null, '', target.pathname + target.search);
		this.reloadOnHistoryChange();

		window.MediaCMS.mediaId = friendlyToken;
		delete window.MediaCMS.access_token;
		delete window.MediaCMS.media_restricted;

		MediaPageStoreData[this.id] = initialMediaState();
		MediaPageStoreData[this.id].mediaId = friendlyToken;

		Object.assign(this.mediacms_config.member.can, {
			editMedia: canManage,
			deleteMedia: canManage,
			editSubtitle: canManage,
			deleteComment: canManage,
		});

		if (previousTitle && document.title.startsWith(previousTitle)) {
			document.title = data.title + document.title.slice(previousTitle.length);
		}

		window.CinemataAnalytics?.switchMedia({
			id: data.uid,
			title: data.title,
			type: data.media_type,
			state: data.state,
			revision: data.analytics_revision,
			measurement_token: data.page_measurement_token,
			audience_group: data.audience_group,
		});

		postRequest(
			this.mediacms_config.api.media + '/' + friendlyToken + '/actions',
			{ type: 'watch' },
			{ headers: { 'X-CSRFToken': getCSRFToken() } },
			false,
			() => {},
			() => {}
		);

		this.emit('switched_media');
	}

	// Back and Forward only change the URL after an in-place switch.
	reloadOnHistoryChange() {
		if (this.reloadsOnHistoryChange) {
			return;
		}

		this.reloadsOnHistoryChange = true;

		window.addEventListener('popstate', () => {
			if (new URLSearchParams(window.location.search).get('m') !== MediaPageStoreData[this.id].mediaId) {
				window.location.reload();
			}
		});
	}

	loadPlaylistData() {
		const playlistApiUrl = this.mediacms_config.api.playlists + '/' + this.pagePlaylistId;

		// console.log( 'PLAYLIST ID:', this.pagePlaylistId );
		// console.log( 'PLAYLIST API REQUEST:', playlistApiUrl );

		this.playlistDataResponse = this.playlistDataResponse.bind(this);
		this.playlistDataErrorResponse = this.playlistDataErrorResponse.bind(this);

		getRequest(playlistApiUrl, !1, this.playlistDataResponse, this.playlistDataErrorResponse);
	}

	playlistDataResponse(response) {
		if (response && response.data) {
			// console.log( 'PLAYLIST DATA:', response.data.playlist_media );
			// console.log( 'MEDIA DATA:', MediaPageStoreData[this.id].mediaId );

			let validPlaylistMedia = false;

			let i = 0;
			while (i < response.data.playlist_media.length) {
				// console.log( MediaPageStoreData[this.id].mediaId, response.data.playlist_media[i].friendly_token );

				if (MediaPageStoreData[this.id].mediaId === response.data.playlist_media[i].friendly_token) {
					validPlaylistMedia = true;
					break;
				}

				i += 1;
			}

			if (validPlaylistMedia) {
				this.pagePlaylistData = response.data;
			} else {
				this.pagePlaylistId = null;
			}

			this.emit('loaded_viewer_playlist_data');
		} else {
			// @todo: ......
			this.pagePlaylistId = null;
		}

		this.emit('loaded_page_playlist_data');
		// this.loadData();
	}

	playlistDataErrorResponse(response) {
		this.emit('loaded_viewer_playlist_error');
		this.emit('loaded_page_playlist_data');
		// this.loadData();
	}

	loadComments() {
		this.commentsAPIUrl = this.mediacms_config.api.media + '/' + MediaPageStoreData[this.id].mediaId + '/comments';
		this.commentsResponse = this.commentsResponse.bind(this);
		getRequest(this.commentsAPIUrl, !1, this.commentsResponse);
	}

	loadPlaylists() {
		if (!this.mediacms_config.member.can.saveMedia) {
			return;
		}

		this.playlistsAPIUrl = this.mediacms_config.api.user.playlists + this.mediacms_config.member.username;

		this.playlistsResponse = this.playlistsResponse.bind(this);

		getRequest(this.playlistsAPIUrl, !1, this.playlistsResponse);
	}

	dataResponse(response) {
		if (response && response.data) {
			//@ todo: Filter data values.
			MediaPageStoreData[this.id].data = response.data;
			MediaPageStoreData[this.id].communityImpacts = response.data.community_impacts || {};

			/* ################################################## */
			/* ################################################## */

			/*const dataKeys = Object.keys( response.data );
            const exlcudeKeys = ['duration', 'media_type', 'original_media_url', 'url', 'title', 'description', 'size', 'user', 'user_featured', 'author_name', 'author_profile', 'author_thumbnail', 'thumbnail_url', 'poster_url', 'preview_url', 'add_date', 'edit_date', 'related_media', 'enable_comments', 'allow_download', 'state', 'reported_times', 'is_reviewed', 'views', 'likes', 'dislikes', 'edit_url', 'add_subtitle_url', 'subtitles_info', 'video_height', 'sprites_url', 'thumbnail_time', 'encoding_status', 'encodings_info', 'hls_info', 'ratings_info', 'summary', 'website', 'company', 'license', 'license_info', 'tags_info', 'categories_info', 'topics_info', 'media_country_info', 'media_language_info' ];
            const pendingKeys = [];

            const taxonomyKeys = [];

            let i = 0;
            while( i < dataKeys.length ){

                if( -1 < taxonomyKeys.indexOf( dataKeys[i] ) ){
                    exlcudeKeys.push( dataKeys[i] );
                }

                if( -1 === exlcudeKeys.indexOf( dataKeys[i] ) ){
                    pendingKeys.push( dataKeys[i] );
                }

                i += 1;
            }

            i = 0;
            while( i < pendingKeys.length ){
                console.log( i + 1, pendingKeys[i], response.data[pendingKeys[i]] );
                i += 1;
            }

            const mediaArgs = [ MediaPageStoreData[this.id].mediaId, response.data.original_media_url, response.data.title, response.data.description, response.data.size ];

            switch( response.data.media_type ){
                case 'video':
                    this._MEDIA = new MediaCMSModels.VideoMedia( ...mediaArgs, response.data.duration, response.data.video_height );
                    this._MEDIA.setLinks({ page: response.data.url, editPage: response.data.edit_url, editSubtitlePage: response.data.add_subtitle_url });
                    this._MEDIA.setImages( new MediaCMSModels.VideoMediaImages( response.data.thumbnail_url, response.data.poster_url, response.data.preview_url ) );
                    this._MEDIA.setState({ visibility: response.data.state, reports: response.data.reported_times, reviewed: response.data.is_reviewed, encoding: response.data.encoding_status });
                    this._MEDIA.setSubtitles( response.data.subtitles_info.map( subtitle => new MediaCMSModels.Subtitle( subtitle.src, subtitle.srclang, subtitle.label ) ) );
                    this._MEDIA.setSprites( new MediaCMSModels.VideoMediaSprites( response.data.sprites_url, response.data.thumbnail_time ) );
                    this._MEDIA.setEncodings(
                        (() => {

                            let encondings = [];

                            for (const resolution in response.data.encodings_info) {

                                for (const compression in response.data.encodings_info[resolution] ) {

                                    encondings.push( new MediaCMSModels.Encoding(
                                        response.data.encodings_info[resolution][ compression ].encoding_id,
                                        response.data.encodings_info[resolution][ compression ].progress,
                                        response.data.encodings_info[resolution][ compression ].status,
                                        response.data.encodings_info[resolution][ compression ].url,
                                        response.data.encodings_info[resolution][ compression ].size,
                                        parseInt( resolution, 10 ),
                                        compression
                                    ));
                                }
                            }

                            return encondings;
                        })()
                    );
                    this._MEDIA.setHls( ...(() => {

                        let master;
                        let hlsSources = [];

                        let tmp = {};
                        let key;

                        for (key in response.data.hls_info) {

                            if( 'master_file' === key ){
                                master = response.data.hls_info[key];
                            }
                            else{
                                const t = key.split('_');
                                tmp[t[0]] = tmp[t[0]] || {};
                                tmp[t[0]][t[1]] = response.data.hls_info[key];
                            }
                        }

                        for (key in tmp) {
                            hlsSources.push( new MediaCMSModels.HlsSource( parseInt( key, 10 ), tmp[key].iframe, tmp[key].playlist ) );
                        }

                        return [ master, hlsSources ];
                    })() );
                    this._MEDIA.setRatings( response.data.ratings_info.map( rating => new MediaCMSModels.Rating( rating.category_id, rating.category_title, rating.score ) ) );
                    break;
                case 'audio':
                    this._MEDIA = new MediaCMSModels.AudioMedia( ...mediaArgs, response.data.duration );
                    this._MEDIA.setLinks({ page: response.data.url, editPage: response.data.edit_url });
                    this._MEDIA.setImages( new MediaCMSModels.MediaImages( response.data.thumbnail_url, response.data.poster_url ) );
                    this._MEDIA.setState({ visibility: response.data.state, reports: response.data.reported_times, reviewed: response.data.is_reviewed });
                    break;
                case 'image':
                    this._MEDIA = new MediaCMSModels.ImageMedia( ...mediaArgs );
                    this._MEDIA.setLinks({ page: response.data.url, editPage: response.data.edit_url });
                    this._MEDIA.setImages( new MediaCMSModels.MediaImages( response.data.thumbnail_url, response.data.poster_url ) );
                    this._MEDIA.setState({ visibility: response.data.state, reports: response.data.reported_times, reviewed: response.data.is_reviewed });
                    break;
                case 'pdf':
                    this._MEDIA = new MediaCMSModels.PdfMedia( ...mediaArgs );
                    this._MEDIA.setLinks({ page: response.data.url, editPage: response.data.edit_url });
                    this._MEDIA.setImages( new MediaCMSModels.MediaImages( response.data.thumbnail_url, response.data.poster_url ) );
                    this._MEDIA.setState({ visibility: response.data.state, reports: response.data.reported_times, reviewed: response.data.is_reviewed });
                    break;
            }

            const mediaMeta = {};

            if( void 0 !== response.data.summary && response.data.summary ){
                mediaMeta.summary = response.data.summary;
            }

            if( void 0 !== response.data.company && response.data.company ){
                mediaMeta.company = response.data.company;
            }

            if( void 0 !== response.data.website && response.data.website ){
                mediaMeta.website = response.data.website;
            }

            if( void 0 !== response.data.license_info && response.data.license_info && Object.keys( response.data.license_info ).length ){
                mediaMeta.license = new MediaCMSModels.License(
                    void 0 !== response.data.license_info.title ? response.data.license_info.title : void 0,
                    void 0 !== response.data.license_info.url ? response.data.license_info.url : void 0,
                    void 0 !== response.data.license_info.thumbnail ? response.data.license_info.thumbnail : void 0
                );
            }
            else if( void 0 !== response.data.license && response.data.license){
                mediaMeta.license = new MediaCMSModels.License( response.data.license );
            }

            if( Object.keys( mediaMeta ).length ){
                this._MEDIA.setMeta( mediaMeta );
            }

            const taxonomies = [];

            if( void 0 !== response.data.tags_info && response.data.tags_info && response.data.tags_info.length ){
                taxonomies.push( new MediaCMSModels.MediaTaxonomy( new MediaCMSModels.Taxonomy( 'tag' ), response.data.tags_info.map( item => new MediaCMSModels.TaxonomyItem( item.title, item.url ) ) ) );
            }

            if( void 0 !== response.data.categories_info && response.data.categories_info && response.data.categories_info.length ){
                taxonomies.push( new MediaCMSModels.MediaTaxonomy( new MediaCMSModels.Taxonomy( 'category' ), response.data.categories_info.map( item => new MediaCMSModels.TaxonomyItem( item.title, item.url ) ) ) );
            }

            if( void 0 !== response.data.topics_info && response.data.topics_info && response.data.topics_info.length ){
                taxonomies.push( new MediaCMSModels.MediaTaxonomy( new MediaCMSModels.Taxonomy( 'topic' ), response.data.topics_info.map( item => new MediaCMSModels.TaxonomyItem( item.title, item.url ) ) ) );
            }

            if( void 0 !== response.data.media_language_info && response.data.media_language_info && response.data.media_language_info.length ){
                taxonomies.push( new MediaCMSModels.MediaTaxonomy( new MediaCMSModels.Taxonomy( 'language' ), response.data.media_language_info.map( item => new MediaCMSModels.TaxonomyItem( item.title, item.url ) ) ) );
            }

            if( void 0 !== response.data.media_country_info && response.data.media_country_info && response.data.media_country_info.length ){
                taxonomies.push( new MediaCMSModels.MediaTaxonomy( new MediaCMSModels.Taxonomy( 'country' ), response.data.media_country_info.map( item => new MediaCMSModels.TaxonomyItem( item.title, item.url ) ) ) );
            }

            if( Object.keys( taxonomies ).length ){
                this._MEDIA.setTaxonomies( taxonomies );
            }

            this._MEDIA.setAuthor( new MediaCMSModels.MediaAuthor( response.data.user, response.data.user_featured, response.data.author_name, response.data.author_profile, response.data.author_thumbnail ) );
            this._MEDIA.setDates( new MediaCMSModels.MediaDates( response.data.add_date, response.data.edit_date ) );

            this._MEDIA.setRelated(
                response.data.related_media.map(
                    related => {

                        let ins;

                        switch( related.media_type ){
                            case 'video':
                                ins = new MediaCMSModels.RelatedVideo( related.friendly_token, related.url, related.title );
                                break;
                            case 'audio':
                                ins = new MediaCMSModels.RelatedAudio( related.friendly_token, related.url, related.title );
                                break;
                            case 'image':
                                ins = new MediaCMSModels.RelatedImage( related.friendly_token, related.url, related.title );
                                break;
                            case 'pdf':
                                ins = new MediaCMSModels.RelatedPdf( related.friendly_token, related.url, related.title );
                                break;
                        }

                        ins.setAuthor( new MediaCMSModels.RelatedAuthor( related.author_name, related.author_profile, related.author_thumbnail ) );

                        return ins;
                    }
                )
            );

            this._MEDIA.setAllowedActions( { download: response.data.allow_download, comment: response.data.enable_comments } );

            this._MEDIA.setStatistics({ views: response.data.views, likes: response.data.likes, dislikes: response.data.dislikes });

            // console.log( response.data );
            console.log( this._MEDIA );*/

			/* ################################################## */
			/* ################################################## */

			// data.reported_times counts every viewer's report, so it must not block this viewer.
			MediaPageStoreData[this.id].reportedByViewer = true === response.data.user_has_reported;
			MediaPageStoreData[this.id].reportPending = false;

			// Initialize like/dislike state from the API so that returning
			// visitors see the correct counter and cannot re-submit actions.
			if (response.data.user_has_liked) {
				MediaPageStoreData[this.id].likedMedia = true;
			} else {
				MediaPageStoreData[this.id].likedMedia = false;
			}
			if (response.data.user_has_disliked) {
				MediaPageStoreData[this.id].dislikedMedia = true;
			} else {
				MediaPageStoreData[this.id].dislikedMedia = false;
			}

			switch (this.get('media-type')) {
				case 'video':
				case 'audio':
				case 'image':
					this.emit('loaded_' + this.get('media-type') + '_data');
					break;
			}

			this.emit('loaded_media_data');
		} else {
			// @todo: ......
		}

		// this.loadPlaylistData();

		this.loadPlaylists();

		if (this.mediacms_config.member.can.readComment) {
			this.loadComments();
		}
	}

	dataErrorResponse(response) {
		if (void 0 !== response.type) {
			switch (response.type) {
				case 'network':
				case 'private':
				case 'unavailable':
					MediaPageStoreData[this.id].loadErrorType = response.type;
					MediaPageStoreData[this.id].loadErrorMessage =
						void 0 !== response.message
							? response.message
							: "Αn error occurred while loading the media's data";
					this.emit('loaded_media_error');
					break;
			}
		}
	}

	commentsResponse(response) {
		if (response && response.data) {
			MediaPageStoreData[this.id].comments = response.data.count ? response.data.results : [];
			this.emit('comments_load');
		} else {
			// @todo: ......
		}
	}

	playlistsResponse(response) {
		if (response && response.data) {
			let tmp_playlists = response.data.count ? response.data.results : [];
			let userPlaylists = tmp_playlists.filter(
				(playlist) => playlist.user === this.mediacms_config.member.username
			);

			MediaPageStoreData[this.id].playlists = [];

			let i = 0;
			let cntr = 0;

			if (!userPlaylists.length) {
				this.emit('playlists_load');
				return;
			}

			while (i < userPlaylists.length) {
				(function (pos) {
					let _this = this;
					let playlist = userPlaylists[pos];

					let playlistsIndex = MediaPageStoreData[_this.id].playlists.length;

					MediaPageStoreData[_this.id].playlists[playlistsIndex] = {
						playlist_id: (function (_url_) {
							let ret = _url_.split('/');
							return 1 < ret.length ? ret[ret.length - 1] : null;
						})(playlist.url),
						title: playlist.title,
						description: playlist.description,
						// url: playlist.url,
						// api_url: playlist.api_url,
						add_date: playlist.add_date,
						media_list: [],
						// media_count: playlist.media_count,
					};

					getRequest(formatInnerLink(playlist.api_url, this.mediacms_config.site.url), !1, function (resp) {
						if (!!resp && !!resp.data) {
							let f = 0;
							let mediaToken;

							while (f < resp.data.playlist_media.length) {
								mediaToken = mediaTokenFromPlaylistItem(resp.data.playlist_media[f]);
								if (mediaToken) {
									MediaPageStoreData[_this.id].playlists[playlistsIndex].media_list.push(mediaToken);
								}
								f += 1;
							}
						} else {
							// @todo: ......
						}

						cntr += 1;

						if (cntr === userPlaylists.length) {
							_this.emit('playlists_load');
						}
					});
				}).bind(this)(i);

				i += 1;
			}

			// console.log( MediaPageStoreData[this.id].playlists );
		} else {
			// @todo: ......
		}
	}

	requestMediaLike() {
		if (!MediaPageStoreData[this.id].mediaId) {
			console.warn('Invalid media id:', MediaPageStoreData[this.id].mediaId);
			return false;
		}

		const url = this.mediacms_config.api.media + '/' + MediaPageStoreData[this.id].mediaId + '/actions';

		this.likeActionResponse = this.likeActionResponse.bind(this);

		postRequest(
			url,
			{
				type: 'like',
				// `headers` are custom headers to be sent
			},
			{
				headers: {
					'X-CSRFToken': getCSRFToken(),
				},
			},
			false,
			this.likeActionResponse,
			function () {
				this.emit('liked_media_failed_request');
			}.bind(this)
		);
	}

	likeActionResponse(response) {
		if (response) {
			if (response instanceof Error) {
				// console.error( response );
			} else if (response.data) {
				MediaPageStoreData[this.id].likedMedia = true;

				// When the API returns the actual counts, update data directly
				// so the display is authoritative rather than optimistic.
				if (void 0 !== response.data.likes && MediaPageStoreData[this.id].data) {
					MediaPageStoreData[this.id].data.likes = response.data.likes;
				} else {
					// Fallback: optimistic +1 if API didn't return counts.
					MediaPageStoreData[this.id].likedInSession = true;
				}

				this.emit('liked_media');
			} else {
				// @todo: ......
			}
		} else {
			// @todo: ......
		}
	}

	requestMediaUnlike() {
		if (!MediaPageStoreData[this.id].mediaId) {
			console.warn('Invalid media id:', MediaPageStoreData[this.id].mediaId);
			return false;
		}

		const url = this.mediacms_config.api.media + '/' + MediaPageStoreData[this.id].mediaId + '/actions';

		this.unlikeActionResponse = this.unlikeActionResponse.bind(this);

		deleteRequest(
			url,
			{
				data: {
					type: 'like',
				},
				headers: {
					'X-CSRFToken': getCSRFToken(),
				},
			},
			false,
			this.unlikeActionResponse,
			function () {
				this.emit('liked_media_failed_request');
			}.bind(this)
		);
	}

	unlikeActionResponse(response) {
		if (response) {
			if (response instanceof Error) {
				// console.error( response );
			} else if (response.data) {
				MediaPageStoreData[this.id].likedMedia = false;
				MediaPageStoreData[this.id].likedInSession = false;

				if (void 0 !== response.data.likes && MediaPageStoreData[this.id].data) {
					MediaPageStoreData[this.id].data.likes = response.data.likes;
				}

				this.emit('unliked_media');
			} else {
				// @todo: ......
			}
		} else {
			// @todo: ......
		}
	}

	requestMediaReportRetraction() {
		const visit = MediaPageStoreData[this.id];
		const mediaId = visit.mediaId;

		if (!mediaId) {
			console.warn('Invalid media id:', mediaId);
			return false;
		}

		const url = this.mediacms_config.api.media + '/' + mediaId + '/actions';
		const onResponse = (response) => this.reportRetractionResponse(visit, mediaId, response);
		MediaPageStoreData[this.id].reportPending = true;
		deleteRequest(
			url,
			{
				data: {
					type: 'retract_report',
				},
				headers: {
					'X-CSRFToken': getCSRFToken(),
				},
			},
			false,
			onResponse,
			onResponse
		);
	}

	reportRetractionResponse(visit, mediaId, response) {
		// The page moved to another playlist item before the answer arrived. A
		// switch replaces the store entry, so this also catches a return to the
		// same media.
		if (visit !== MediaPageStoreData[this.id] || mediaId !== visit.mediaId) {
			return;
		}

		MediaPageStoreData[this.id].reportPending = false;

		if (response && !(response instanceof Error) && response.status >= 200 && response.status < 300) {
			MediaPageStoreData[this.id].reportedByViewer = false;
			this.emit('media_report_retracted');
		} else {
			this.emit('media_report_retract_failed');
		}
	}

	requestMediaReport(descr) {
		const visit = MediaPageStoreData[this.id];
		const mediaId = visit.mediaId;

		if (!mediaId) {
			console.warn('Invalid media id:', mediaId);
			return false;
		}

		const url = this.mediacms_config.api.media + '/' + mediaId + '/actions';
		const onResponse = (response) => this.reportActionResponse(visit, mediaId, response);
		MediaPageStoreData[this.id].reportPending = true;
		postRequest(
			url,
			{
				type: 'report',
				extra_info: descr,
			},
			{
				headers: {
					'X-CSRFToken': getCSRFToken(),
				},
			},
			false,
			onResponse,
			onResponse
		);
	}

	reportActionResponse(visit, mediaId, response) {
		// The page moved to another playlist item before the answer arrived. A
		// switch replaces the store entry, so this also catches a return to the
		// same media.
		if (visit !== MediaPageStoreData[this.id] || mediaId !== visit.mediaId) {
			return;
		}

		MediaPageStoreData[this.id].reportPending = false;

		if (
			response &&
			!(response instanceof Error) &&
			response.status >= 200 &&
			response.status < 300 &&
			response.data
		) {
			MediaPageStoreData[this.id].reportedByViewer = true;
			// Only 201 stores a new report. Any other success means the server
			// already held this viewer's report, so analytics must not count it.
			this.emit(201 === response.status ? 'reported_media' : 'media_report_already_stored');
		} else {
			this.emit('media_report_failed');
		}
	}

	set(type, value) {
		switch (type) {
			case 'media-load-error-type':
				MediaPageStoreData[this.id].loadErrorType = value;
				break;
			case 'media-load-error-message':
				MediaPageStoreData[this.id].loadErrorMessage = value;
				break;
		}
	}

	get(type) {
		let tmp,
			activeItem,
			browserCache,
			i,
			r = null;
		switch (type) {
			case 'playlists':
				r = MediaPageStoreData[this.id].playlists || [];
				break;
			case 'media-load-error-type':
				r =
					void 0 !== MediaPageStoreData[this.id].loadErrorType
						? MediaPageStoreData[this.id].loadErrorType
						: null;
				break;
			case 'media-load-error-message':
				r =
					void 0 !== MediaPageStoreData[this.id].loadErrorMessage
						? MediaPageStoreData[this.id].loadErrorMessage
						: null;
				break;
			case 'media-comments':
				r = MediaPageStoreData[this.id].comments || [];
				break;
			case 'community-impacts':
				r = MediaPageStoreData[this.id].communityImpacts || {};
				break;
			case 'media-data':
				r = MediaPageStoreData[this.id].data || null;
				break;
			case 'media-id':
				r = MediaPageStoreData[this.id].mediaId;
				break;
			case 'media-url':
				r =
					void 0 !== MediaPageStoreData[this.id].data && void 0 !== MediaPageStoreData[this.id].data.url
						? MediaPageStoreData[this.id].data.url
						: 'N/A';
				break;
			case 'media-edit-subtitle-url':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					'string' === typeof MediaPageStoreData[this.id].data.add_subtitle_url
						? MediaPageStoreData[this.id].data.add_subtitle_url
						: null;
				break;
			case 'media-likes':
				// Only add optimistic +1 for likes done in this page session;
				// prior likes are already included in data.likes from the API.
				tmp = MediaPageStoreData[this.id].likedInSession ? 1 : 0;
				if (tmp) {
					r =
						void 0 !== MediaPageStoreData[this.id].data && void 0 !== MediaPageStoreData[this.id].data.likes
							? MediaPageStoreData[this.id].data.likes + tmp
							: tmp;
				} else {
					r =
						void 0 !== MediaPageStoreData[this.id].data && void 0 !== MediaPageStoreData[this.id].data.likes
							? MediaPageStoreData[this.id].data.likes
							: 'N/A';
				}
				break;
			case 'media-summary':
				r =
					void 0 !== MediaPageStoreData[this.id].data && void 0 !== MediaPageStoreData[this.id].data.summary
						? MediaPageStoreData[this.id].data.summary
						: null;
				break;
			case 'media-production-company':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.company &&
					null !== MediaPageStoreData[this.id].data.company
						? MediaPageStoreData[this.id].data.company.trim()
						: null;
				break;
			case 'media-website':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.website &&
					null !== MediaPageStoreData[this.id].data.website
						? MediaPageStoreData[this.id].data.website.trim()
						: null;
				break;
			case 'display-media-license-info':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.license_info;
				break;
			case 'media-license-info':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.license_info &&
					Object.keys(MediaPageStoreData[this.id].data.license_info).length
						? MediaPageStoreData[this.id].data.license_info
						: null;
				break;
			case 'media-countries':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.media_country_info
						? MediaPageStoreData[this.id].data.media_country_info
						: [];
				break;
			case 'media-languages':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.media_language_info
						? MediaPageStoreData[this.id].data.media_language_info
						: [];
				break;
			case 'media-categories':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.categories_info
						? MediaPageStoreData[this.id].data.categories_info
						: [];
				break;
			case 'media-topics':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.topics_info
						? MediaPageStoreData[this.id].data.topics_info
						: [];
				break;
			case 'media-content-sensitivity':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.content_sensitivity_info
						? MediaPageStoreData[this.id].data.content_sensitivity_info
						: [];
				break;
			case 'media-tags':
				r =
					void 0 !== MediaPageStoreData[this.id].data && void 0 !== MediaPageStoreData[this.id].data.tags_info
						? MediaPageStoreData[this.id].data.tags_info
						: [];
				break;
			case 'media-type':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.media_type
						? MediaPageStoreData[this.id].data.media_type
						: null;
				break;
			case 'media-original-url':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.original_media_url
						? MediaPageStoreData[this.id].data.original_media_url
						: null;
				break;
			case 'media-thumbnail-url':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.thumbnail_url
						? MediaPageStoreData[this.id].data.thumbnail_url
						: null;
				break;
			case 'user-liked-media':
				r = MediaPageStoreData[this.id].likedMedia;
				break;
			case 'user-reported-media':
				r = MediaPageStoreData[this.id].reportedByViewer;
				break;
			case 'user-disliked-media':
				r = MediaPageStoreData[this.id].dislikedMedia;
				break;
			case 'media-author-thumbnail-url':
				r =
					void 0 !== MediaPageStoreData[this.id].data &&
					void 0 !== MediaPageStoreData[this.id].data.author_thumbnail
						? formatInnerLink(
								MediaPageStoreData[this.id].data.author_thumbnail,
								this.mediacms_config.site.url
							)
						: null;
				break;
			case 'playlist-data':
				r = this.pagePlaylistData;
				break;
			case 'playlist-id':
				r = this.pagePlaylistId;
				break;
			case 'playlist-next-media':
				if (!this.pagePlaylistData) break;

				activeItem = 0;
				for (let i = 0; i < this.pagePlaylistData.playlist_media.length; i++) {
					if (
						MediaPageStoreData[this.id].mediaId === this.pagePlaylistData.playlist_media[i].friendly_token
					) {
						activeItem = i + 1;
						break;
					}
				}

				if (activeItem === this.pagePlaylistData.playlist_media.length) {
					const browserCache = PageStore.get('browser-cache');
					if (true === browserCache.get(`loopPlaylist[${this.pagePlaylistId}]`)) {
						activeItem = 0;
					}
				}

				if (this.pagePlaylistData.playlist_media[activeItem] !== undefined) {
					r = this.pagePlaylistData.playlist_media[activeItem];
				}
				break;

			case 'playlist-previous-media':
				if (!this.pagePlaylistData) break;

				activeItem = 0;
				for (let i = 0; i < this.pagePlaylistData.playlist_media.length; i++) {
					if (
						MediaPageStoreData[this.id].mediaId === this.pagePlaylistData.playlist_media[i].friendly_token
					) {
						activeItem = i;
						break;
					}
				}

				if (activeItem === 0) {
					activeItem = this.pagePlaylistData.playlist_media.length;
					const browserCache = PageStore.get('browser-cache');
					if (true === browserCache.get(`loopPlaylist[${this.pagePlaylistId}]`)) {
						activeItem -= 1;
					}
				} else {
					activeItem -= 1;
				}

				if (this.pagePlaylistData.playlist_media[activeItem] !== undefined) {
					r = this.pagePlaylistData.playlist_media[activeItem];
				}
				break;
		}
		return r;
	}

	isVideo() {
		return 'video' === this.get('media-type');
	}

	onPlaylistCreationCompleted(response) {
		if (response && response.data) {
			this.emit('playlist_creation_completed', response.data);
		} else {
			// @todo
		}
	}

	onPlaylistCreationFailed() {
		this.emit('playlist_creation_failed');
	}

	onPlaylistMediaAdditionCompleted(playlist_id, response) {
		if (response) {
			let i = 0;
			while (i < MediaPageStoreData[this.id].playlists.length) {
				if (playlist_id === MediaPageStoreData[this.id].playlists[i].playlist_id) {
					MediaPageStoreData[this.id].playlists[i].media_list.push(MediaPageStoreData[this.id].mediaId);
					break;
				}
				i += 1;
			}
			this.syncCommunityImpactPlaylist(playlist_id, true);
			this.emit('media_playlist_addition_completed', playlist_id);
		} else {
			// @todo
		}
	}

	onPlaylistMediaAdditionFailed(playlist_id, response) {
		this.emit('media_playlist_addition_failed');
	}

	onPlaylistMediaRemovalCompleted(playlist_id, response) {
		if (response) {
			let j, new_playlist_media;
			let i = 0;
			while (i < MediaPageStoreData[this.id].playlists.length) {
				if (playlist_id === MediaPageStoreData[this.id].playlists[i].playlist_id) {
					new_playlist_media = [];
					j = 0;
					while (j < MediaPageStoreData[this.id].playlists[i].media_list.length) {
						if (
							MediaPageStoreData[this.id].mediaId !==
							MediaPageStoreData[this.id].playlists[i].media_list[j]
						) {
							new_playlist_media.push(MediaPageStoreData[this.id].playlists[i].media_list[j]);
						}
						j += 1;
					}
					MediaPageStoreData[this.id].playlists[i].media_list = new_playlist_media;

					break;
				}
				i += 1;
			}
			this.syncCommunityImpactPlaylist(playlist_id, false);
			this.emit('media_playlist_removal_completed', playlist_id);
		} else {
			// @todo
		}
	}

	onPlaylistMediaRemovalFailed(playlist_id, response) {
		this.emit('media_playlist_removal_failed');
	}

	actions_handler(action) {
		switch (action.type) {
			case 'LOAD_MEDIA_DATA':
				MediaPageStoreData[this.id].mediaId = window.MediaCMS.mediaId || MediaPageStoreData[this.id].mediaId;

				this.pagePlaylistId = extractPlaylistId();

				if (this.pagePlaylistId) {
					this.loadPlaylistData();
					this.loadData();
				} else {
					this.emit('loaded_page_playlist_data');
					this.loadData();
				}

				break;
			case 'SWITCH_MEDIA':
				this.switchMedia(action.friendlyToken, action.url, action.onFallback);
				break;
			case 'UNLIKE_MEDIA':
				if (MediaPageStoreData[this.id].likedMedia) {
					this.requestMediaUnlike();
				}
				break;
			case 'LIKE_MEDIA':
				if (!MediaPageStoreData[this.id].likedMedia && !MediaPageStoreData[this.id].dislikedMedia) {
					this.requestMediaLike();
					/*MediaPageStoreData[this.id].likedMedia = true;
                    MediaPageStoreData[this.id].dislikedMedia = false;
                    this.emit("liked_media");*/
				}
				break;
			case 'REPORT_MEDIA':
				if (
					!MediaPageStoreData[this.id].reportedByViewer &&
					!MediaPageStoreData[this.id].reportPending &&
					'' !== action.reportDescription
				) {
					this.requestMediaReport(action.reportDescription);
				}
				break;
			case 'RETRACT_MEDIA_REPORT':
				if (MediaPageStoreData[this.id].reportedByViewer && !MediaPageStoreData[this.id].reportPending) {
					this.requestMediaReportRetraction();
				}
				break;
			case 'COPY_SHARE_LINK':
				if (action.inputElement instanceof HTMLElement) {
					action.inputElement.select();
					if (document.execCommand('copy')) this.emit('copied_media_link');
				}
				break;
			case 'COPY_EMBED_MEDIA_CODE':
				if (action.inputElement instanceof HTMLElement) {
					action.inputElement.select();
					if (document.execCommand('copy')) this.emit('copied_embed_media_code');
				}
				break;
			case 'REMOVE_MEDIA':
				if (MediaPageStoreData[this.id].while.deleteMedia) {
					return;
				}
				MediaPageStoreData[this.id].while.deleteMedia = true;
				deleteRequest(
					this.mediaAPIUrl,
					{ headers: { 'X-CSRFToken': getCSRFToken() } },
					false,
					this.removeMediaResponse,
					this.removeMediaFail
				);
				break;
			case 'SUBMIT_COMMUNITY_IMPACT':
				if (MediaPageStoreData[this.id].while.submitCommunityImpact) {
					return;
				}

				MediaPageStoreData[this.id].while.submitCommunityImpact = true;

				this.submitCommunityImpact(action.communityImpactData);
				break;
			case 'UPDATE_COMMUNITY_IMPACT':
				this.updateCommunityImpact(action.uid, action.communityImpactData);
				break;
			case 'DELETE_COMMUNITY_IMPACT':
				this.deleteCommunityImpact(action.uid);
				break;
			case 'THANK_COMMUNITY_IMPACT':
				this.thankCommunityImpact(action.uid);
				break;
			case 'CREATE_PLAYLIST':
				postRequest(
					this.mediacms_config.api.playlists,
					{
						title: action.playlist_data.title,
						description: action.playlist_data.description,
					},
					{
						headers: {
							'X-CSRFToken': getCSRFToken(),
						},
					},
					false,
					this.onPlaylistCreationCompleted.bind(this),
					this.onPlaylistCreationFailed.bind(this)
				);
				break;
			case 'ADD_MEDIA_TO_PLAYLIST':
				putRequest(
					this.mediacms_config.api.playlists + '/' + action.playlist_id,
					{
						type: 'add',
						media_friendly_token: action.media_id,
					},
					{
						headers: {
							'X-CSRFToken': getCSRFToken(),
						},
					},
					false,
					this.onPlaylistMediaAdditionCompleted.bind(this, action.playlist_id),
					this.onPlaylistMediaAdditionFailed.bind(this, action.playlist_id)
				);
				break;
			case 'REMOVE_MEDIA_FROM_PLAYLIST':
				putRequest(
					this.mediacms_config.api.playlists + '/' + action.playlist_id,
					{
						type: 'remove',
						media_friendly_token: action.media_id,
					},
					{
						headers: {
							'X-CSRFToken': getCSRFToken(),
						},
					},
					false,
					this.onPlaylistMediaRemovalCompleted.bind(this, action.playlist_id),
					this.onPlaylistMediaRemovalFailed.bind(this, action.playlist_id)
				);
				break;
			case 'APPEND_NEW_PLAYLIST':
				MediaPageStoreData[this.id].playlists.push(action.playlist_data);
				this.emit('playlists_load');
				break;
		}
	}

	removeMediaResponse(response) {
		if (response && 204 === response.status) {
			this.emit('media_delete', MediaPageStoreData[this.id].mediaId);
		}
	}

	removeMediaFail() {
		this.emit('media_delete_fail', MediaPageStoreData[this.id].mediaId);
		setTimeout(
			function (ins) {
				MediaPageStoreData[ins.id].while.deleteMedia = null;
			},
			100,
			this
		);
	}

	buildCommunityImpactPayload(communityImpactData) {
		const payload = {
			category: communityImpactData.category,
			details: communityImpactData.details || '',
			title: communityImpactData.title || communityImpactData.location,
			url: communityImpactData.url || communityImpactData.link || '',
		};
		if (communityImpactData.event_date) {
			payload.event_date = communityImpactData.event_date;
		}
		COMMUNITY_IMPACT_DETAIL_FIELDS.forEach((field) => {
			if (void 0 !== communityImpactData[field]) {
				payload[field] = communityImpactData[field];
			}
		});

		return payload;
	}

	submitCommunityImpact(communityImpactData) {
		postRequest(
			this.communityImpactAPIUrl,
			this.buildCommunityImpactPayload(communityImpactData),
			{ headers: { 'X-CSRFToken': getCSRFToken() } },
			false,
			this.submitCommunityImpactResponse,
			this.submitCommunityImpactFail
		);
	}

	submitCommunityImpactFail(error) {
		this.emit('community_impact_submit_fail', normalizeCommunityImpactSubmitError(error));
		setTimeout(
			function (ins) {
				MediaPageStoreData[ins.id].while.submitCommunityImpact = false;
			},
			100,
			this
		);
	}

	submitCommunityImpactResponse(response) {
		if (response && 201 === response.status && response.data && Object.keys(response.data)) {
			// The new entry carries the viewer's permissions, so it shows in the section
			// (with its status) without reloading the media.
			this.appendCommunityImpact(response.data);
			this.emit('community_impact_submit', response.data.uid, response.data.status);
		}
		setTimeout(
			function (ins) {
				MediaPageStoreData[ins.id].while.submitCommunityImpact = false;
			},
			100,
			this
		);
	}

	updateCommunityImpact(uid, communityImpactData) {
		axios
			.patch(this.communityImpactAPIUrl + '/' + uid, this.buildCommunityImpactPayload(communityImpactData), {
				headers: { 'X-CSRFToken': getCSRFToken() },
			})
			.then((response) => {
				this.appendCommunityImpact(response.data, { keepPosition: true });
				this.emit('community_impact_update', uid, response.data.status);
			})
			.catch((error) => {
				this.emit('community_impact_update_fail', normalizeCommunityImpactSubmitError(error));
			});
	}

	deleteCommunityImpact(uid) {
		axios
			.delete(this.communityImpactAPIUrl + '/' + uid, { headers: { 'X-CSRFToken': getCSRFToken() } })
			.then(() => {
				this.removeCommunityImpact(uid);
				this.emit('community_impact_delete', uid);
			})
			.catch(() => {
				this.emit('community_impact_delete_fail', uid);
			});
	}

	thankCommunityImpact(uid) {
		axios
			.post(this.communityImpactAPIUrl + '/' + uid + '/thanks', null, {
				headers: { 'X-CSRFToken': getCSRFToken() },
			})
			.then((response) => {
				this.appendCommunityImpact(response.data, { keepPosition: true });
				this.emit('community_impact_thank', uid, response.data.author_name || response.data.author_username);
			})
			.catch(() => {
				this.emit('community_impact_thank_fail', uid);
			});
	}

	// Keeps the Community Impact PLAYLISTS card in step with the viewer's own saves, which
	// the server lists only on the next page load.
	syncCommunityImpactPlaylist(playlistId, added) {
		const currentImpacts = MediaPageStoreData[this.id].communityImpacts;

		if (!currentImpacts) {
			return;
		}

		const saves = currentImpacts.saves || {};
		const listed = Array.isArray(saves.playlists) ? saves.playlists : [];
		const others = listed.filter((playlist) => playlist.friendly_token !== playlistId);
		const playlist = (MediaPageStoreData[this.id].playlists || []).find((item) => item.playlist_id === playlistId);
		const member = this.mediacms_config.member;
		const nextPlaylists =
			added && playlist
				? [
						{
							friendly_token: playlistId,
							title: playlist.title,
							url: '/playlists/' + playlistId,
							add_date: playlist.add_date,
							curator_name: member.name || member.username,
							curator_url: member.username ? '/user/' + encodeURIComponent(member.username) + '/' : '',
						},
					].concat(others)
				: others;
		const total = Number(saves.totalCount?.playlists) || listed.length;

		this.setCommunityImpacts({
			...currentImpacts,
			saves: {
				...saves,
				playlists: nextPlaylists,
				totalCount: {
					...(saves.totalCount || {}),
					playlists: Math.max(0, total + nextPlaylists.length - listed.length),
				},
			},
		});
	}

	setCommunityImpacts(nextImpacts) {
		MediaPageStoreData[this.id].communityImpacts = nextImpacts;

		if (MediaPageStoreData[this.id].data) {
			MediaPageStoreData[this.id].data.community_impacts = nextImpacts;
		}
	}

	removeCommunityImpact(uid) {
		const currentImpacts = MediaPageStoreData[this.id].communityImpacts || {};
		const nextImpacts = {};

		Object.entries(currentImpacts).forEach(([category, value]) => {
			nextImpacts[category] = Array.isArray(value) ? value.filter((entry) => entry.uid !== uid) : value;
		});

		this.setCommunityImpacts(nextImpacts);
	}

	appendCommunityImpact(impact, { keepPosition = false } = {}) {
		if (!impact || !impact.category) {
			return;
		}

		const currentImpacts = MediaPageStoreData[this.id].communityImpacts || {};
		const currentCategory = currentImpacts[impact.category];
		const currentEntries = Array.isArray(currentCategory)
			? currentCategory
			: Array.isArray(currentCategory?.entries)
				? currentCategory.entries
				: [];
		const existingIndex = currentEntries.findIndex((entry) => entry.uid === impact.uid);
		const nextEntries =
			keepPosition && existingIndex >= 0
				? currentEntries.map((entry) => (entry.uid === impact.uid ? impact : entry))
				: [impact].concat(currentEntries.filter((entry) => entry.uid !== impact.uid));

		this.setCommunityImpacts({
			...currentImpacts,
			[impact.category]: Array.isArray(currentCategory)
				? nextEntries
				: {
						...(currentCategory || {}),
						entries: nextEntries,
						totalCount: Math.max(Number(currentCategory?.totalCount) || 0, nextEntries.length),
					},
		});
	}
}

const mediaPageStore = exportStore(new MediaPageStore(), 'actions_handler');

// Literal event names keep each one visible to the analytics coverage contract.
mediaPageStore.on('liked_media', () => window.CinemataAnalytics?.track('like'));
mediaPageStore.on('unliked_media', () => window.CinemataAnalytics?.track('unlike'));
mediaPageStore.on('media_playlist_addition_completed', () => window.CinemataAnalytics?.track('playlist_add'));
mediaPageStore.on('media_playlist_removal_completed', () => window.CinemataAnalytics?.track('playlist_remove'));
mediaPageStore.on('copied_media_link', () => window.CinemataAnalytics?.track('link_copy'));
mediaPageStore.on('copied_embed_media_code', () => window.CinemataAnalytics?.track('embed_copy'));
mediaPageStore.on('community_impact_submit', () => window.CinemataAnalytics?.track('community_impact_submit'));
mediaPageStore.on('media_delete', () => window.CinemataAnalytics?.track('media_delete'));
mediaPageStore.on('playlist_creation_completed', () => window.CinemataAnalytics?.track('playlist_create'));
mediaPageStore.on('reported_media', () => window.CinemataAnalytics?.track('media_report_success'));
mediaPageStore.on('media_report_retracted', () => window.CinemataAnalytics?.track('media_report_retract'));

export default mediaPageStore;
