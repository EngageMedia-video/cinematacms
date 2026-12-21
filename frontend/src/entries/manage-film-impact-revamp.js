import { renderPage } from '../static/js/_helpers.js';

import('../features/manage-film-impact').then(({ ManageFilmImpactPage }) => {
	renderPage('page-manage-film-impact', ManageFilmImpactPage);
});
