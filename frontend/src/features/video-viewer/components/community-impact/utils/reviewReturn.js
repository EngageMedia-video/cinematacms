// The film page's REVIEW link marks where it came from, so the review page can send the
// reviewer back to the film's COMMUNITY IMPACT tab after they approve or save.
const FROM_PARAM = 'from';
const FROM_FILM = 'film';
// The film page opens on its COMMUNITY IMPACT tab with ?tab=impact.
const TAB_PARAM = 'tab';
const IMPACT_TAB = 'impact';

export function reviewUrlFromFilm(reviewUrl) {
	if (!reviewUrl) {
		return '';
	}

	const url = new URL(reviewUrl, window.location.origin);
	url.searchParams.set(FROM_PARAM, FROM_FILM);
	return `${url.pathname}${url.search}${url.hash}`;
}

export function isReviewFromFilm(search) {
	return new URLSearchParams(search).get(FROM_PARAM) === FROM_FILM;
}

export function filmImpactTabUrl(filmUrl) {
	const url = new URL(filmUrl, window.location.origin);
	url.searchParams.set(TAB_PARAM, IMPACT_TAB);
	return url.href;
}
