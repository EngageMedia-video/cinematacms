// Loads another page. Its own module, so tests can follow where the review page goes.
export function navigateTo(url) {
	window.location.assign(url);
}
