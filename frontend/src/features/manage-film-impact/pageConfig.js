export function readManageFilmImpactConfig() {
	const element = document.getElementById('manage-film-impact-page-config');
	if (!element) {
		throw new Error(
			'Manage Film Impact bootstrap failed: no element with id "manage-film-impact-page-config" found in the DOM.'
		);
	}
	return JSON.parse(element.textContent);
}
