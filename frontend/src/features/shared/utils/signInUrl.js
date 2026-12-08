/** The sign-in page named by the page config (`templates/config/core/url.html`). */
export function signInUrl() {
	return globalThis.MediaCMS?.url?.signin || '/accounts/login/';
}
