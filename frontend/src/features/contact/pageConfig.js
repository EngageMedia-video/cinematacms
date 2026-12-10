export function readContactConfig() {
	const element = document.getElementById('contact-page-config');
	if (!element) {
		throw new Error('Contact bootstrap failed: no element with id "contact-page-config" found in the DOM.');
	}
	return JSON.parse(element.textContent);
}
