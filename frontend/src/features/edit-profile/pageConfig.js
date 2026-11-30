export function readEditProfileConfig() {
	const element = document.getElementById('edit-profile-page-config');
	if (!element) {
		throw new Error(
			'Edit Profile bootstrap failed: no element with id "edit-profile-page-config" found in the DOM.'
		);
	}
	return JSON.parse(element.textContent);
}
