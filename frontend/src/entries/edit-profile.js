import { renderPage } from '../static/js/_helpers.js';

import('../features/edit-profile').then(({ EditProfilePage }) => {
	renderPage('page-edit-profile', EditProfilePage);
});
