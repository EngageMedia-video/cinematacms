import Dispatcher from '../../classes_instances/dispatcher.js';

export function loadMediaData() {
	Dispatcher.dispatch({
		type: 'LOAD_MEDIA_DATA',
	});
}

// Plays another playlist item in this page; onFallback runs when it cannot.
export function switchMedia({ friendlyToken, url, onFallback }) {
	Dispatcher.dispatch({
		type: 'SWITCH_MEDIA',
		friendlyToken,
		url,
		onFallback,
	});
}

export function likeMedia() {
	Dispatcher.dispatch({
		type: 'LIKE_MEDIA',
	});
}

export function unlikeMedia() {
	Dispatcher.dispatch({
		type: 'UNLIKE_MEDIA',
	});
}

export function reportMedia(reportDescription) {
	Dispatcher.dispatch({
		type: 'REPORT_MEDIA',
		reportDescription: reportDescription ? reportDescription.trim() : '',
	});
}

export function retractMediaReport() {
	Dispatcher.dispatch({
		type: 'RETRACT_MEDIA_REPORT',
	});
}

export function copyShareLink(inputElem) {
	Dispatcher.dispatch({
		type: 'COPY_SHARE_LINK',
		inputElement: inputElem,
	});
}

export function copyEmbedMediaCode(inputElem) {
	Dispatcher.dispatch({
		type: 'COPY_EMBED_MEDIA_CODE',
		inputElement: inputElem,
	});
}

export function removeMedia() {
	Dispatcher.dispatch({
		type: 'REMOVE_MEDIA',
	});
}

export function submitCommunityImpact(communityImpactData) {
	Dispatcher.dispatch({
		type: 'SUBMIT_COMMUNITY_IMPACT',
		communityImpactData,
	});
}

export function updateCommunityImpact(uid, communityImpactData) {
	Dispatcher.dispatch({
		type: 'UPDATE_COMMUNITY_IMPACT',
		uid,
		communityImpactData,
	});
}

export function deleteCommunityImpact(uid) {
	Dispatcher.dispatch({
		type: 'DELETE_COMMUNITY_IMPACT',
		uid,
	});
}

export function thankCommunityImpact(uid) {
	Dispatcher.dispatch({
		type: 'THANK_COMMUNITY_IMPACT',
		uid,
	});
}

export function createPlaylist(playlist_data) {
	Dispatcher.dispatch({
		type: 'CREATE_PLAYLIST',
		playlist_data,
	});
}

export function addMediaToPlaylist(playlist_id, media_id) {
	Dispatcher.dispatch({
		type: 'ADD_MEDIA_TO_PLAYLIST',
		playlist_id,
		media_id,
	});
}

export function removeMediaFromPlaylist(playlist_id, media_id) {
	Dispatcher.dispatch({
		type: 'REMOVE_MEDIA_FROM_PLAYLIST',
		playlist_id,
		media_id,
	});
}

export function addNewPlaylist(playlist_data) {
	Dispatcher.dispatch({
		type: 'APPEND_NEW_PLAYLIST',
		playlist_data,
	});
}
